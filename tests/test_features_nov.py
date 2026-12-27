"""Сравнение с прошлой сводкой, «На что обратить внимание», фильтры /analyses, CSV, бюджет ИИ,
сброс пароля, ссылка из поиска на переписку. API ИИ не вызывается."""
import csv
import json
import io
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.db import (create_user, ensure_operator, get_conn, get_user_by_username, save_chat, save_analysis,
                    save_llm_qualitative, save_group_summary, add_llm_usage, set_setting, get_setting)
from app.main import app
from app.security import verify_password
from app.services import attention, budget, compare, export_csv, analyses_filter
from tests.conftest import extract_csrf, login_client


# ── Общие помощники ──────────────────────────────────────────────────────────

def _uniq(p: str) -> str:
    return f"{p}_{time.time_ns()}"


def _main_admin() -> TestClient:
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    return login_client(TestClient(app), "admin", "admin-test-password-ok")


def _user(role: str = "operator", operator_id: int = None) -> dict:
    name = _uniq(f"u_{role}")
    uid = create_user(name, "user-pass-12345", role=role, operator_id=operator_id)
    return {"id": uid, "name": name, "client": login_client(TestClient(app), name, "user-pass-12345")}


def _chat(op_id: int, uploader: int, client: str, stage: int = 2, data: dict = None,
          metrics: dict = None, created_at: str = None, batch: str = None) -> int:
    """Переписка; batch не задан — отдельная загрузка (свой отчёт), общий batch — одна загрузка."""
    chat_id = save_chat(op_id, client, f"{client}.pdf", 4, 2, {"transcript": f"[10:00] {client}: привет\n[10:01] Я: привет"})
    full = {"results": [{"chat": {"client_name": client}, "metrics": {"median_response_seconds": 60, "min_response_seconds": 10,
                                                                   "max_response_seconds": 90, "n_response": 3,
                                                                   "chars_operator": 150, "chars_client": 100,
                                                                   "ratio_operator_over_client": 1.5},
                         "qualitative": {}, "original_filename": f"{client}.pdf"}]}
    aid = save_analysis(chat_id, op_id, 4, 4, metrics or {"median": 60, "n": 3, "chars_op": 150, "chars_cl": 100},
                        {}, {}, full_analysis=full, stage=stage, uploaded_by=uploader, batch_id=batch)
    if data is not None:
        save_llm_qualitative(aid, "## Разбор", "test-model", data)
    if created_at:
        conn = get_conn()
        conn.execute("UPDATE analyses SET created_at = ? WHERE id = ?", (created_at, aid))
        conn.commit()
        conn.close()
    return aid


def _bad_data(chance=2, overall=7.0, failed="f2") -> dict:
    ph = {k: {"status": "achieved", "summary": f"{k} ок", "wins": [], "fails": []} for k in ("f2", "f3", "f4")}
    if failed:
        ph[failed] = {"status": "failed", "summary": "Потребность не выяснена.", "wins": [],
                      "fails": ["Не спросил про деньги"]}
    return {"phases": {"overall": "итог", "reached": 4, **ph}, "continuation_chance": chance, "overall": overall,
            "verdict": "Собеседник отказался.", "overall_note": "Слабый диалог."}


def _good_data() -> dict:
    return _bad_data(chance=7, overall=8.0, failed=None)


# ── 1. Сравнение с прошлой сводкой ───────────────────────────────────────────

def _summary_md(level: float, f2: int, f3: int, f4: int, n: int, chances: list) -> str:
    rows = "\n".join(f"| {i + 1} | Кл{i} | Тип | 7.0 | Ф4 | ✅ | ✅ | ◐ | Итог. Шанс {c}/10 |" for i, c in enumerate(chances))
    return (f"## Сводка по группе ({n} диалогов)\n\n**Общий уровень группы: {level} / 10**\n\n"
            "### Таблица оценок\n\n| № | Собеседник | Тип собеседника | Оценка | Дошли до фазы | Ф2 | Ф3 | Ф4 | Коротко |\n"
            "|---|---|---|---|---|---|---|---|---|\n" + rows + "\n\n### Фазы продажника\n\n"
            f"**Ф2 · доверие и цели** — дошли {n} из {n}, достигнута в {f2}.\n"
            f"**Ф3 · возражения** — дошли {n} из {n}, достигнута в {f3}.\n"
            f"**Ф4 · желание купить** — дошли {n} из {n}, достигнута в {f4}.\n\n"
            "### Общий вердикт по группе\nРабочая группа.\n")


def test_compare_with_previous_rows_and_trends():
    prev = {"content_md": _summary_md(7.0, 2, 1, 0, 4, [3, 4, 5, 4]), "n": 4, "created_at": "2026-11-01T10:00:00"}
    same_n = {"content_md": _summary_md(9.9, 4, 4, 4, 6, [9] * 6), "n": 6, "created_at": "2026-11-02T10:00:00"}
    cur = {"content_md": _summary_md(7.5, 5, 2, 0, 6, [5, 5, 5, 5, 5, 5]), "n": 6, "created_at": "2026-11-03T10:00:00"}
    res = compare.compare_with_previous([cur, same_n, prev], cur, 2)
    assert res["prev_n"] == 4 and res["cur_n"] == 6  # пересоздание по тем же 6 диалогам пропущено
    rows = {r["key"]: r for r in res["rows"]}
    assert rows["level"]["was"] == "7.0" and rows["level"]["now"] == "7.5" and rows["level"]["trend"] == "up"
    assert rows["f2"]["was"] == "2 из 4" and rows["f2"]["now"] == "5 из 6" and rows["f2"]["trend"] == "up"
    # 1/4 = 25% → 2/6 = 33%: доля выросла
    assert rows["f3"]["trend"] == "up"
    assert rows["f4"]["trend"] == "same"
    assert rows["chance"]["was"] == "4.0" and rows["chance"]["now"] == "5.0" and rows["chance"]["trend"] == "up"


def test_compare_none_without_previous_and_stage1_level_only():
    cur = {"content_md": _summary_md(7.5, 1, 1, 1, 3, [5, 5, 5]), "n": 3, "created_at": "2026-11-03T10:00:00"}
    assert compare.compare_with_previous([cur], cur, 2) is None
    assert compare.compare_with_previous([], None, 2) is None
    prev = {"content_md": "**Общий уровень группы: 8.0 / 10**\n", "n": 2, "created_at": "2026-11-01T10:00:00"}
    res = compare.compare_with_previous([prev], cur, 1)
    assert [r["key"] for r in res["rows"]] == ["level"] and res["rows"][0]["trend"] == "down"


def test_prev_upload_footnote_links_previous_upload():
    from app.groups import scope_of
    from app.db import get_analysis_by_id, set_batch_title
    op = ensure_operator(_uniq("cmp_op"))
    u = _user("operator", op)
    b1, b2 = _uniq("b1"), _uniq("b2")
    old = [_chat(op, u["id"], _uniq(f"Ст{i}"), data=_good_data(), created_at="2026-10-01T10:00:00", batch=b1) for i in range(2)]
    new = [_chat(op, u["id"], _uniq(f"Нов{i}"), data=_good_data(), created_at="2026-11-08T10:00:00", batch=b2) for i in range(3)]
    s_old, s_new = scope_of(get_analysis_by_id(old[0])), scope_of(get_analysis_by_id(new[0]))
    assert s_old != s_new
    save_group_summary(op, 2, s_new, _summary_md(7.0, 3, 1, 0, 3, [5, 5, 5]), "m", 3)
    set_batch_title(b1, "Неделя 1")
    # Сноска — про прошлую загрузку, есть у неё сводка или нет; таблицы «было → стало» на странице нет
    page = u["client"].get(f"/analysis/{new[1]}").text
    assert 'class="rp-prev"' in page and "Прошлая загрузка: «Неделя 1», 01.10.2026 10:00, 2 переписки" in page
    assert f'<a href="/analysis/{old[0]}">открыть</a>' in page
    assert "С прошлой загрузки" not in page and "rp-cmp" not in page and "rp-delta" not in page
    # У первой загрузки прошлой нет
    save_group_summary(op, 2, s_old, _summary_md(6.5, 1, 0, 0, 2, [3, 3]), "m", 2)
    assert 'class="rp-prev"' not in u["client"].get(f"/analysis/{old[0]}").text
    # Чужая загрузка того же оператора прошлой не считается
    other = _user("operator", op)
    mine = [_chat(op, other["id"], _uniq(f"Чуж{i}"), data=_good_data(), created_at="2026-11-20T10:00:00", batch=_uniq("b3")) for i in range(2)]
    save_group_summary(op, 2, scope_of(get_analysis_by_id(mine[0])), _summary_md(7.0, 2, 1, 0, 2, [5, 5]), "m", 2)
    assert 'class="rp-prev"' not in other["client"].get(f"/analysis/{mine[0]}").text


def test_compare_summaries_same_n():
    # То же число диалогов в двух загрузках — тоже сравниваем (это разные переписки)
    a = {"content_md": _summary_md(6.0, 1, 0, 0, 3, [3, 3, 3]), "n": 3}
    b = {"content_md": _summary_md(7.0, 2, 0, 0, 3, [4, 4, 4]), "n": 3}
    assert compare.compare_summaries(a, b, 2)["rows"][0]["trend"] == "up"
    assert compare.compare_summaries(None, b, 2) is None


# ── 2. «На что обратить внимание» ────────────────────────────────────────────

def test_attention_issues_and_order():
    iss = attention.issues_for(_bad_data(chance=2, overall=6.0, failed="f2"), 2)
    kinds = [i["kind"] for i in iss]
    assert kinds == ["phase", "chance", "overall"]
    assert iss[0]["reason"] == "Не спросил про деньги"
    assert attention.issues_for(_good_data(), 2) == []
    # Старый разбор продажника без фаз: низкий шанс был «на продолжение» — не считаем
    assert attention.issues_for({"continuation_chance": 1, "overall": 8}, 2) == []
    assert [i["kind"] for i in attention.issues_for({"continuation_chance": 1, "overall": 8}, 1)] == ["chance"]
    rows = [
        {"id": 1, "operator_id": 1, "stage": 2, "created_at": "2026-11-01", "llm_qualitative_json":
            '{"md": "x", "data": {"continuation_chance": 3, "overall": 8, "phases": {"f2": {"status": "achieved"}}}}'},
        {"id": 2, "operator_id": 1, "stage": 2, "created_at": "2026-11-02", "llm_qualitative_json":
            '{"md": "x", "data": {"continuation_chance": 1, "overall": 6, "phases": {"f3": {"status": "failed"}}}}'},
        {"id": 3, "operator_id": 2, "stage": 2, "created_at": "2026-11-03", "llm_qualitative_json": '{"status": "running"}'},
    ]
    items = attention.attention_items(rows)
    assert [i["analysis_id"] for i in items] == [2, 1]
    assert attention.attention_items(rows, op_id=2) == []
    assert attention.attention_items(rows, stage=1) == []


def test_attention_page_visibility_and_filters():
    op1, op2 = ensure_operator(_uniq("att_a")), ensure_operator(_uniq("att_b"))
    u1, u2 = _user("operator", op1), _user("operator", op2)
    c1 = _uniq("ПлохойСвой")
    c2 = _uniq("ПлохойЧужой")
    a1 = _chat(op1, u1["id"], c1, data=_bad_data())
    _chat(op1, u1["id"], _uniq("Хороший"), data=_good_data())
    _chat(op2, u2["id"], c2, data=_bad_data(), stage=1)

    page = u1["client"].get("/attention").text
    assert c1 in page and c2 not in page  # чужие загрузки не видны
    assert f'href="/analysis/{a1}#a{a1}"' in page and "Провал: Ф2" in page
    # Фильтр по чужому оператору игнорируется — видимость не расширяется
    page = u1["client"].get(f"/attention?op={op2}").text
    assert c2 not in page
    adm = _main_admin()
    page = adm.get("/attention").text
    assert c1 in page and c2 in page
    page = adm.get(f"/attention?op={op1}&stage=2").text
    assert c1 in page and c2 not in page
    assert c2 not in adm.get("/attention?stage=2").text
    # CSV: то же, что на странице
    r = u1["client"].get("/attention.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")
    assert c1 in text and c2 not in text and text.startswith("Оператор;Клиент;Этап")


def test_attention_requires_login_and_empty_state():
    r = TestClient(app).get("/attention", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"
    assert TestClient(app).get("/attention.csv", follow_redirects=False).status_code == 302
    u = _user("operator", ensure_operator(_uniq("att_empty")))
    assert "Пока нет разборов ИИ" in u["client"].get("/attention").text


# ── 3. Фильтры /analyses ─────────────────────────────────────────────────────

def test_analyses_filter_functions():
    rows = [{"operator_id": 1, "stage": 1, "created_at": "2026-10-01T10:00"},
            {"operator_id": 1, "stage": 2, "created_at": "2026-11-01T10:00"},
            {"operator_id": 2, "stage": 2, "created_at": "2026-11-03T10:00"}]
    ops = [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]
    f = analyses_filter.parse_params("1", "2", "", "", "zzz", ops)
    assert f["op"] == 1 and f["stage"] == 2 and f["sort"] == "date" and f["active"]
    assert len(analyses_filter.filter_rows(rows, f)) == 1
    f = analyses_filter.parse_params("99", "", "2026-11-02", "2026-11-05", "ai", ops)
    assert f["op"] is None  # недоступный оператор — без фильтра
    assert [r["operator_id"] for r in analyses_filter.filter_rows(rows, f)] == [2]
    f = analyses_filter.parse_params("", "", "2026-11-05", "2026-10-01", "", ops)  # перепутанные даты
    assert (f["date_from"], f["date_to"]) == ("2026-10-01", "2026-11-05")
    assert analyses_filter.parse_params("", "", "1' OR 1", "x", "", ops)["date_from"] == ""
    g = [{"operator_id": 1, "ai_avg": None, "n": 5, "created_at": "1"},
         {"operator_id": 2, "ai_avg": 6.5, "n": 1, "created_at": "3"},
         {"operator_id": 3, "ai_avg": 8.0, "n": 2, "created_at": "2"}]
    assert [x["operator_id"] for x in analyses_filter.sort_groups(g, "ai")] == [3, 2, 1]
    assert [x["operator_id"] for x in analyses_filter.sort_groups(g, "count")] == [1, 3, 2]
    assert [x["operator_id"] for x in analyses_filter.sort_groups(g, "date")] == [2, 3, 1]


def test_analyses_page_filters_and_visibility():
    op1, op2 = ensure_operator(_uniq("an_a")), ensure_operator(_uniq("an_b"))
    adm_bound = _user("admin", op1)  # обычный админ (привязан к оператору) — только свои загрузки
    other = _user("operator", op2)
    _chat(op1, adm_bound["id"], _uniq("СтарыйКл"), stage=1, created_at="2026-01-10T10:00:00")
    _chat(op1, adm_bound["id"], _uniq("НовыйКл"), stage=2, data=_good_data(), created_at="2026-11-04T10:00:00")
    _chat(op2, other["id"], _uniq("ЧужойКл"), stage=2)
    c = adm_bound["client"]
    page = c.get("/analyses").text
    assert f'value="{op2}"' not in page  # чужой оператор не в списке фильтра
    page = c.get(f"/analyses?op={op2}").text  # подставленный чужой id не открывает чужое
    assert "ЧужойКл" not in page
    page = c.get("/analyses?stage=2&from=2026-11-01&to=2026-11-30&sort=ai").text
    assert "Набивщик" in page  # опция этапа
    assert ">8.0<" in page  # средний балл ИИ
    page = c.get("/analyses?from=2025-01-01&to=2025-01-02").text
    assert "По этим фильтрам ничего нет" in page
    assert _main_admin().get(f"/analyses?op={op2}").status_code == 200


# ── 4. CSV ───────────────────────────────────────────────────────────────────

def test_csv_cells_injection_and_format():
    assert export_csv.cell("=SUM(A1)") == "'=SUM(A1)"
    for s in ("+1", "-2+3", "@cmd", "\tx"):
        assert export_csv.cell(s).startswith("'")
    assert export_csv.cell(1.5) == "1,5" and export_csv.cell(2.0) == "2" and export_csv.cell(-3) == "-3"
    assert export_csv.cell(None) == "" and export_csv.cell("Иван") == "Иван"
    data = export_csv.build_csv(["Имя", "Число"], [["=HYPERLINK(\"x\")", 1.25], ["a;b", 3]])
    assert data.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter=";"))
    assert rows == [["Имя", "Число"], ["'=HYPERLINK(\"x\")", "1,25"], ["a;b", "3"]]


def test_statistics_csv_rights_and_filter():
    op1, op2 = ensure_operator(_uniq("st_a")), ensure_operator(_uniq("st_b"))
    bound = _user("admin", op1)
    oper = _user("operator", op2)
    mine = _uniq("=Формула")
    theirs = _uniq("ЧужаяСтат")
    _chat(op1, bound["id"], mine, metrics={"median": 90.5, "n": 4, "chars_op": 300, "chars_cl": 200})
    _chat(op2, oper["id"], theirs)
    text = bound["client"].get("/statistics.csv").content.decode("utf-8-sig")
    assert "'" + mine in text and theirs not in text
    assert "90,5" in text and "1,5" in text  # десятичная запятая, коэффициент 300/200
    assert text.splitlines()[0].startswith("Клиент;Оператор;Этап")
    # Оператор — как на странице: редирект в кабинет
    r = oper["client"].get("/statistics.csv", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/my"
    adm = _main_admin()
    text = adm.get(f"/statistics.csv?op={op2}").content.decode("utf-8-sig")
    assert theirs in text and mine not in text
    assert 'href="/statistics.csv"' in adm.get("/statistics").text
    assert TestClient(app).get("/statistics.csv", follow_redirects=False).status_code == 302


# ── 5. Бюджет ИИ ─────────────────────────────────────────────────────────────

@pytest.fixture
def clean_budget():
    conn = get_conn()
    conn.execute("DELETE FROM llm_usage")
    conn.commit()
    conn.close()
    set_setting(budget.SETTING_KEY, None)
    yield
    set_setting(budget.SETTING_KEY, None)


def test_budget_parse_and_status(clean_budget):
    assert budget.parse_amount("12,5") == 12.5 and budget.parse_amount("$1 000") == 1000
    assert budget.parse_amount("") is None
    for bad in ("abc", "0", "-5", "nan", "1e12"):
        with pytest.raises(ValueError):
            budget.parse_amount(bad)
    assert budget.status() is None and budget.confirm_note(True) == ""
    budget.set_budget(10)
    add_llm_usage("claude-sonnet-5-5", "analysis", input_tokens=4_000_000)  # $8
    st = budget.status()
    assert st["spent"] == pytest.approx(8.0) and st["level"] == "warn" and st["pct"] == 80
    add_llm_usage("claude-sonnet-5-5", "analysis", input_tokens=1_000_000)  # +$2
    st = budget.status()
    assert st["level"] == "over"
    assert budget.confirm_note(True) == "Бюджет месяца превышен: $10.00 из $10.00."
    assert budget.confirm_note(False) == "Бюджет месяца на ИИ превышен."


def test_budget_form_banner_and_rights(clean_budget):
    adm = _main_admin()
    token = extract_csrf(adm.get("/admin/usage").text)
    r = adm.post("/admin/usage/budget", data={"csrf_token": token, "budget": "5"}, follow_redirects=False)
    assert r.status_code == 303 and "budget=saved" in r.headers["location"]
    assert get_setting(budget.SETTING_KEY) == "5.00"
    assert "budget=error" in adm.post("/admin/usage/budget", data={"csrf_token": token, "budget": "abc"},
                                      follow_redirects=False).headers["location"]
    page = adm.get("/admin/usage").text
    assert "Потрачено" in page and "$5.00" in page and "превышен" not in page
    add_llm_usage("claude-sonnet-5-5", "analysis", input_tokens=2_000_000)  # $4 = 80%
    assert "почти исчерпан" in adm.get("/admin").text
    add_llm_usage("claude-sonnet-5-5", "analysis", input_tokens=1_000_000)  # $6 > $5
    assert "Бюджет ИИ на месяц превышен" in adm.get("/admin/usage").text
    assert json.dumps("Бюджет месяца превышен: $6.00 из $5.00.") in adm.get("/admin/regen").text
    # Обычный админ: формы нет, плашки с суммами нет
    op = ensure_operator(_uniq("bud_op"))
    bound = _user("admin", op)
    tok2 = extract_csrf(bound["client"].get("/upload").text)
    assert bound["client"].post("/admin/usage/budget", data={"csrf_token": tok2, "budget": "1000"},
                                follow_redirects=False).status_code == 403
    assert get_setting(budget.SETTING_KEY) == "5.00"
    assert "Бюджет ИИ на месяц" not in bound["client"].get("/admin").text
    # В отчёте: предупреждение о бюджете — только главному админу и без сумм; остальным — ничего
    aid = _chat(op, bound["id"], _uniq("БюджКл"))
    page = bound["client"].get(f"/analysis/{aid}").text
    assert 'data-budget=""' in page and "Бюджет месяца" not in page
    page = adm.get(f"/analysis/{aid}").text
    assert 'data-budget="Бюджет месяца на ИИ превышен."' in page and "$6.00" not in page


def test_chance_tooltip_explains_number():
    """Подсказка у «шанса»: откуда число — фазы, упущенные сигналы, совет ИИ.
    Для набивщика (этап 1) — «шанс продолжения», для продажника — «готовность купить»."""
    op = ensure_operator(_uniq("ch_op"))
    u = _user("operator", op)
    data = {"continuation_chance": 7, "overall": 8.0, "phases": {
        "overall": "итог", "reached": 3,
        "f2": {"status": "achieved"}, "f3": {"status": "partial"}, "f4": {"status": "not_reached"}},
        "missed_signals": [{"quote": "дорого", "suggested": "разобрать причину"}],
        "recommendations": [{"kind": "rewrite", "original": "ну ок", "suggested": "давайте посчитаем выгоду"}]}
    aid = _chat(op, u["id"], _uniq("ШансКл"), data=data, stage=2)
    page = u["client"].get(f"/analysis/{aid}").text
    assert "Оценка ИИ: готовность клиента купить" in page
    assert "Ф2 · доверие и цели — пройдена" in page
    assert "Ф3 · возражения — частично" in page
    assert "Ф4 · желание купить — не дошли" in page
    assert "упущено сигналов клиента: 1" in page
    assert "Как написать лучше: давайте посчитаем выгоду" in page
    # Набивщик: без фаз — «шанс продолжения», фазы в подсказку не попадают
    aid1 = _chat(op, u["id"], _uniq("ШансКл1"), data={"continuation_chance": 4, "overall": 6}, stage=1)
    page1 = u["client"].get(f"/analysis/{aid1}").text
    assert "Оценка ИИ: шанс продолжения общения" in page1
    assert "Ф2 · доверие и цели" not in page1


# ── 6. Сброс пароля ──────────────────────────────────────────────────────────

def test_admin_password_reset():
    op = ensure_operator(_uniq("pw_op"))
    target = _user("operator", op)
    adm = _main_admin()
    page = adm.get("/admin/operators").text
    assert ">Пользователи</h2>" in page and f'/admin/users/{target["id"]}/password' in page
    token = extract_csrf(page)
    url = f"/admin/users/{target['id']}/password"
    r = adm.post(url, data={"csrf_token": token, "password": "short", "password2": "short"}, follow_redirects=False)
    assert "pw=short" in r.headers["location"]
    r = adm.post(url, data={"csrf_token": token, "password": "new-pass-123456", "password2": "other-pass-12345"},
                 follow_redirects=False)
    assert "pw=mismatch" in r.headers["location"]
    r = adm.post(url, data={"csrf_token": token, "password": "new-pass-123456", "password2": "new-pass-123456"},
                 follow_redirects=False)
    assert r.status_code == 303 and "pw=ok" in r.headers["location"]
    assert verify_password("new-pass-123456", get_user_by_username(target["name"])["hashed_password"])
    assert "/my" in login_client(TestClient(app), target["name"], "new-pass-123456").get("/").url.path
    # Не главный админ и оператор — запрещено, форма не показывается
    bound = _user("admin", op)
    assert ">Пользователи</h2>" not in bound["client"].get("/admin/operators").text
    for c in (bound["client"], target["client"]):
        tok = extract_csrf(c.get("/settings").text)
        r = c.post(f"/admin/users/{adm_id()}/password",
                   data={"csrf_token": tok, "password": "hacked-pass-1234", "password2": "hacked-pass-1234"},
                   follow_redirects=False)
        assert r.status_code in (302, 403)
    assert verify_password("admin-test-password-ok", get_user_by_username("admin")["hashed_password"])


def adm_id() -> int:
    return get_user_by_username("admin")["id"]


# ── 7. Ссылка из поиска на переписку ─────────────────────────────────────────

def test_search_links_to_chat_anchor():
    op = ensure_operator(_uniq("sr_op"))
    u = _user("operator", op)
    aid = _chat(op, u["id"], _uniq("ПоискКл"))
    _chat(op, u["id"], _uniq("ПоискКл2"))
    page = u["client"].get("/search?q=привет").text
    assert f'href="/analysis/{aid}#a{aid}"' in page
    rep = u["client"].get(f"/analysis/{aid}").text
    assert f'id="ai-panel-{aid}"' in rep and "rp-flash" in rep


# ── Правки по ревью ──────────────────────────────────────────────────────────

def test_superscript_digits_do_not_500():
    op = ensure_operator(_uniq("sup_op"))
    u = _user("operator", op)
    _chat(op, u["id"], _uniq("СупКл"), data=_bad_data())  # список операторов не пуст
    adm = _main_admin()
    for url in ("/attention?op=²", "/attention.csv?op=²", "/analyses?op=²", "/admin/operators?pw=ok&pw_user=²"):
        assert adm.get(url).status_code == 200, url
    assert u["client"].get("/attention?op=²").status_code == 200
    ops = [{"id": 2, "name": "A"}]
    assert analyses_filter.parse_params("²", "", "２０２６-01-01", "", "", ops)["op"] is None
    assert analyses_filter.parse_params("", "", "２０２６-01-01", "", "", ops)["date_from"] == ""


def test_attention_csv_uses_public_url(monkeypatch):
    from app.routers import browse
    monkeypatch.setattr(browse, "PUBLIC_URL", "http://example.test:8082")
    op = ensure_operator(_uniq("url_op"))
    u = _user("operator", op)
    aid = _chat(op, u["id"], _uniq("УрлКл"), data=_bad_data())
    text = u["client"].get("/attention.csv").content.decode("utf-8-sig")
    assert f"http://example.test:8082/analysis/{aid}#a{aid}" in text and "testserver" not in text


def test_budget_tiny_amount_rejected():
    for bad in ("0.001", "0,004"):
        with pytest.raises(ValueError):
            budget.parse_amount(bad)
    assert budget.parse_amount("0.01") == 0.01


def test_attention_counts_only_real_analyses_after_filters():
    op1, op2 = ensure_operator(_uniq("cnt_a")), ensure_operator(_uniq("cnt_b"))
    u = _user("admin", op1)
    _chat(op1, u["id"], _uniq("Хор1"), data=_good_data())
    running = _chat(op1, u["id"], _uniq("Идёт"))
    conn = get_conn()
    conn.execute("UPDATE analyses SET llm_qualitative_json = ? WHERE id = ?", ('{"status": "running"}', running))
    conn.commit()
    conn.close()
    _chat(op2, u["id"], _uniq("Хор2"), data=_good_data(), stage=1)
    page = u["client"].get("/attention").text
    assert "Тревожных переписок нет" in page
    page = u["client"].get(f"/attention?op={op1}&stage=1").text
    assert "По этим фильтрам нет переписок с разбором ИИ" in page
    from app.routers.browse import _attention_ctx
    assert _attention_ctx(get_user_by_username(u["name"]), str(op1), "")["n_with_ai"] == 1


def test_each_upload_is_its_own_report_with_own_summary():
    from app.db import get_analysis_by_id, get_group_summary, set_batch_title
    from app.groups import scope_of
    op = ensure_operator(_uniq("sep_op"))
    u = _user("admin", op)
    b1, b2 = _uniq("b1"), _uniq("b2")
    n1, n2, n3 = _uniq("Первый"), _uniq("Второй"), _uniq("Третий")
    a1 = _chat(op, u["id"], n1, created_at="2026-10-01T10:00:00", batch=b1)
    a2 = _chat(op, u["id"], n2, created_at="2026-11-08T09:30:00", batch=b2)
    a3 = _chat(op, u["id"], n3, created_at="2026-11-08T09:30:01", batch=b2)
    set_batch_title(b2, "Неделя 2")
    save_group_summary(op, 2, scope_of(get_analysis_by_id(a2)), "### Общий вердикт по группе\nИтог второй загрузки.", "m", 2)
    page = u["client"].get(f"/analysis/{a3}").text
    # В отчёте — только переписки этой загрузки, её название, дата и её итог
    assert n2 in page and n3 in page and n1 not in page
    assert "Неделя 2</b>" in page and "загрузка от 08.11.2026 09:30" in page
    assert "Итог второй загрузки." in page and "Другие анализы оператора (1)" in page
    assert f'href="/upload?add_to={a3}"' in page
    page = u["client"].get(f"/analysis/{a1}").text
    assert n1 in page and n2 not in page and "Итог второй загрузки." not in page
    assert "загрузка от 01.10.2026 10:00" in page
    # Выгрузка — тоже по своей загрузке
    md = u["client"].get(f"/analysis/{a2}/export").text
    assert n2 in md and n3 in md and n1 not in md
    # Удалили загрузку — ушли и её итог, и название; первая загрузка цела
    token = extract_csrf(u["client"].get("/analyses").text)
    scope2 = scope_of(get_analysis_by_id(a2))
    assert u["client"].post(f"/analysis/{a2}/delete", data={"csrf_token": token}, follow_redirects=False).status_code == 303
    assert get_group_summary(op, 2, scope2) is None and get_analysis_by_id(a3) is None
    assert get_analysis_by_id(a1) is not None


def test_old_summaries_move_to_single_upload_and_stay_archived_otherwise():
    """Разовый перенос: сводка была одна на (оператор, этап, кто загрузил)."""
    from app.db import _migrate_group_scopes, add_group_qa, get_group_summary, list_group_qa
    one, many = ensure_operator(_uniq("mig_one")), ensure_operator(_uniq("mig_many"))
    u = _user("admin", one)
    b = _uniq("b")
    _chat(one, u["id"], _uniq("М1"), batch=b)
    _chat(one, u["id"], _uniq("М2"), batch=b)
    _chat(many, u["id"], _uniq("М3"), batch=_uniq("x"))
    _chat(many, u["id"], _uniq("М4"), batch=_uniq("y"))
    legacy = f"u{u['id']}"
    for op in (one, many):
        save_group_summary(op, 2, legacy, "### Общий вердикт по группе\nСтарая общая.", "m", 2)
        add_group_qa(op, 2, legacy, "Вопрос?", u["id"])
    conn = get_conn()
    conn.execute("DELETE FROM app_settings WHERE key = 'group_scope_per_upload'")
    _migrate_group_scopes(conn.cursor())
    conn.commit()
    conn.close()
    # Одна загрузка — сводка и вопросы переехали на неё
    assert get_group_summary(one, 2, legacy) is None
    assert get_group_summary(one, 2, f"{legacy}.{b}")["content_md"].endswith("Старая общая.")
    assert len(list_group_qa(one, 2, f"{legacy}.{b}")) == 1
    # Несколько загрузок — общая сводка остаётся архивом под старым ключом
    assert get_group_summary(many, 2, legacy) is not None and len(list_group_qa(many, 2, legacy)) == 1
    # Повторный запуск ничего не трогает (флаг в app_settings)
    conn = get_conn()
    _migrate_group_scopes(conn.cursor())
    conn.commit()
    conn.close()
    assert get_group_summary(many, 2, legacy) is not None


def test_upload_title_is_escaped_and_hints_are_own_only():
    from app.db import get_analysis_by_id, get_recent_batch_titles, set_batch_title
    op = ensure_operator(_uniq("xss_op"))
    u, other = _user("admin", op), _user("admin", op)
    a1 = _chat(op, u["id"], _uniq("Х1"), stage=2)
    a2 = _chat(op, u["id"], _uniq("Х2"), stage=2)
    evil = '"><script>alert(1)</script>'
    set_batch_title(get_analysis_by_id(a1)["batch_id"], evil)
    set_batch_title(get_analysis_by_id(a2)["batch_id"], "Моя неделя")
    for url in ("/analyses", f"/analysis/{a1}", "/upload", f"/admin/operator/{op}"):
        page = u["client"].get(url).text
        assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page, url
    # Чужие названия не видны ни в списке, ни в подсказке формы загрузки
    assert set(get_recent_batch_titles(u["id"])) == {evil, "Моя неделя"}
    assert get_recent_batch_titles(other["id"]) == []
    assert "Моя неделя" not in other["client"].get("/upload").text
    assert "Моя неделя" not in other["client"].get("/analyses").text
    # Несуществующий огромный id — не ошибка сервера
    token = extract_csrf(u["client"].get("/analyses").text)
    r = u["client"].post("/analysis/" + "9" * 30 + "/title", data={"csrf_token": token, "title": "x"},
                         follow_redirects=False)
    assert r.status_code == 303


def test_analyses_each_upload_is_a_row_under_its_month():
    op = ensure_operator(_uniq("del_op"))
    u = _user("admin", op)
    _chat(op, u["id"], _uniq("Д1"), stage=1, created_at="2026-10-01T10:00:00")
    _chat(op, u["id"], _uniq("Д2"), stage=2, created_at="2026-11-01T10:00:00")
    page = u["client"].get("/analyses").text
    # Две загрузки одного оператора — две строки в своих месяцах, у каждой своя дата и своё удаление
    assert page.index("Ноябрь 2026") < page.index("Октябрь 2026")
    assert "01.11.2026 10:00" in page and "01.10.2026 10:00" in page
    assert page.count("Остальные загрузки оператора останутся.") == 4   # текст подтверждения + подсказка, 2 строки
    assert "Удалить последнюю загрузку" not in page
    page = u["client"].get("/analyses?from=2026-10-15").text
    assert "Ноябрь 2026" in page and "Октябрь 2026" not in page
