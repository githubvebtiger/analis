"""Промежуточные переписки (ещё не доведены до финала) и правки разбора продажника:
словарь возражений Ф3, запрет «что не устраивает в работе» в Ф2. API ИИ не вызывается."""
import time

from fastapi.testclient import TestClient

from app.db import (create_user, ensure_operator, get_analysis_by_id, get_attention_rows, get_group_summary,
                    get_operator_overall_stats, get_upload_rows, save_analysis, save_chat, save_llm_qualitative, set_interim,
                    claim_group_running)
from app.main import app
from app.services import ai_jobs, analyses_filter
from app.services import llm_analysis as L
from app.services import qual_prompts as Q
from tests.conftest import tbatch, tscope, extract_csrf, login_client


def _uniq(p: str) -> str:
    return f"{p}_{time.time_ns()}"


def _user(operator_id: int) -> dict:
    name = _uniq("u_int")
    uid = create_user(name, "user-pass-12345", role="operator", operator_id=operator_id)
    return {"id": uid, "client": login_client(TestClient(app), name, "user-pass-12345")}


TRANSCRIPT = "Переписка: Оператор ↔ {c}\n\n[01.10 10:00] {c}: привет, как дела\n[01.10 10:01] Оператор: норм, ты как"


def _chat(op_id: int, uploader: int, client: str, overall: float, chance: int, interim: bool = False) -> int:
    chat_id = save_chat(op_id, client, f"{client}.pdf", 2, 2, {"transcript": TRANSCRIPT.format(c=client)})
    full = {"results": [{"chat": {"client_name": client}, "metrics": {"median_response_seconds": 60, "min_response_seconds": 10,
                                                                   "max_response_seconds": 90, "n_response": 1,
                                                                   "chars_operator": 100, "chars_client": 100,
                                                                   "ratio_operator_over_client": 1.0},
                         "qualitative": {}, "original_filename": f"{client}.pdf"}]}
    aid = save_analysis(chat_id, op_id, 2, 2, {"median": 60, "n": 1, "chars_op": 100, "chars_cl": 100}, {}, {},
                        full_analysis=full, stage=2, uploaded_by=uploader, interim=interim,
                        batch_id=tbatch(op_id, uploader))
    ph = {k: {"status": "failed", "summary": "", "wins": [], "fails": ["Не спросил про деньги"]} for k in ("f2", "f3", "f4")}
    save_llm_qualitative(aid, "## Разбор", "m", {"phases": {"overall": "", "reached": 4, **ph}, "overall": overall,
                                                "continuation_chance": chance, "verdict": "Слабо."})
    return aid


def test_interim_counts_in_operator_stats_attention_and_list_avg():
    """Промежуточная переписка идёт в средние баллы, список и «Внимание» наравне с остальными."""
    op = ensure_operator(_uniq("int_op"))
    u = _user(op)
    good = _chat(op, u["id"], _uniq("Готовый"), 8.0, 7)
    bad = _chat(op, u["id"], _uniq("Незаконченный"), 2.0, 1, interim=True)
    st = get_operator_overall_stats(op, uploaded_by=u["id"])
    assert st["avg_ai_score"] == 5.0 and st["n_ai_scores"] == 2 and st["n_interim"] == 1 and st["reports"] == 2
    ids = {r["id"] for r in get_attention_rows(uploaded_by=u["id"])}
    assert bad in ids and good in ids
    # Список анализов: балл загрузки — по всем перепискам (и по строкам БД, и по лёгкой выборке списка)
    rows = [dict(get_analysis_by_id(good), batch_id="one"), dict(get_analysis_by_id(bad), batch_id="one")]
    g = analyses_filter.group_uploads(rows)
    assert len(g) == 1 and g[0]["ai_avg"] == 5.0 and g[0]["ai_n"] == 2
    light = [dict(r, batch_id="one") for r in get_upload_rows(u["id"])]
    g = analyses_filter.group_uploads(light)
    assert len(g) == 1 and g[0]["n"] == 2 and g[0]["ai_avg"] == 5.0 and g[0]["ai_n"] == 2
    # Отметка на средний балл не влияет
    set_interim(bad, False)
    assert get_operator_overall_stats(op, uploaded_by=u["id"])["avg_ai_score"] == 5.0


def test_interim_toggle_route_badge_and_itog_counts(monkeypatch):
    op = ensure_operator(_uniq("int_web"))
    u = _user(op)
    a1 = _chat(op, u["id"], _uniq("Анна"), 8.0, 8)
    _chat(op, u["id"], _uniq("Борис"), 6.0, 6)
    a3 = _chat(op, u["id"], _uniq("Вера"), 1.0, 1)
    c = u["client"]
    page = c.get(f"/analysis/{a3}").text
    assert "Отметить как промежуточную" in page and ">промежуточная<" not in page
    csrf = extract_csrf(page)
    r = c.post(f"/analysis/{a3}/interim", data={"value": "1", "csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/analysis/{a3}"
    assert get_analysis_by_id(a3)["interim"] == 1
    page = c.get(f"/analysis/{a3}").text
    assert ">промежуточная<" in page and "Снять отметку" in page
    assert "Разбор сделан до отметки «промежуточная»" in page
    # Чужой пользователь отметку не меняет
    other = _user(ensure_operator(_uniq("int_other")))
    ocsrf = extract_csrf(other["client"].get("/upload").text)
    r = other["client"].post(f"/analysis/{a1}/interim", data={"value": "1", "csrf_token": ocsrf}, follow_redirects=False)
    assert r.status_code == 404 and get_analysis_by_id(a1)["interim"] == 0
    # «Итог» считает и промежуточные: баллы, шанс, воронка фаз
    from app.services.report_view import _group_ctx
    results = [{"ai_state": "done", "ai_data": {"phases": {"f2": {}}, "overall": 8.0, "continuation_chance": 8}},
               {"ai_state": "done", "ai_data": {"phases": {"f2": {}}, "overall": 2.0, "continuation_chance": 2},
                "interim": True}]
    gv = _group_ctx(results, 2, "")
    assert gv["avg_overall"] == 5.0 and gv["avg_chance"] == 5.0 and gv["n_interim"] == 1 and gv["n_ai"] == 2


def test_summary_includes_interim_chats_marked(monkeypatch):
    op = ensure_operator(_uniq("int_sum"))
    u = _user(op)
    _chat(op, u["id"], _uniq("Аа"), 7.0, 7)
    interim = _chat(op, u["id"], _uniq("Вв"), 2.0, 2, interim=True)
    scope = tscope(op, u["id"])
    got = {}
    monkeypatch.setattr(ai_jobs, "summarize_group", lambda items, stage: got.setdefault("items", items) and "сводка")
    monkeypatch.setattr(ai_jobs, "drop_unverified_examples", lambda md, tr: (md, 0))
    rows = ai_jobs._scope_rows(op, 2, scope)
    assert claim_group_running(op, 2, scope)
    ai_jobs._gen_group_worker(op, rows, "m", 2, scope)
    # Промежуточная — в сводке (с пометкой), а не выкинута
    assert [it["interim"] for it in got["items"]] == [False, True] and get_group_summary(op, 2, scope)["n"] == 2
    # Пометка доходит до ИИ, правило — в обоих промптах сводки
    sent = {}
    monkeypatch.setattr(L, "_call_claude", lambda system, user, **kw: sent.setdefault("user", user) or "")
    L.summarize_group(got["items"], 2)
    assert sent["user"].count("ПРОМЕЖУТОЧНАЯ") == 1
    assert "ПРОМЕЖУТОЧНАЯ" in Q.SYSTEM_GROUP and "ПРОМЕЖУТОЧНАЯ" in Q.SYSTEM_GROUP_STAGE2


def test_interim_hint_in_prompt_and_flag_saved(monkeypatch):
    sent = {}

    def fake_call(system, user, tool, max_tokens):
        sent["user"] = user
        return {"scores": {k: 7 for k in ("emotion", "human", "reactions", "balance", "finale")}}

    monkeypatch.setattr(L, "_call_claude_structured", fake_call)
    tr = TRANSCRIPT.format(c="Иван")
    _md, data = L.analyze_single(tr, "Иван", 2, interim=True)
    assert "НЕ завершена" in sent["user"] and data.get("interim") is True
    _md, data = L.analyze_single(tr, "Иван", 2)
    assert "НЕ завершена" not in sent["user"] and "interim" not in data
    L.analyze_single(tr, "Иван", 1, interim=True)
    assert "финального предложения" in sent["user"]


def test_upload_form_marks_interim_per_file():
    """Отметка «ещё идёт» ставится по каждому файлу: в форме — список файлов, на сервер идут их номера."""
    from pathlib import Path
    from app.db import get_analyses_for_batch
    op_name = _uniq("int_up")
    op = ensure_operator(op_name)
    u = _user(op)
    c = u["client"]
    page = c.get("/upload").text
    assert 'id="file-list"' in page and "interim_idx" in page and 'name="interim"' not in page
    fx = sorted(Path(__file__).parent.glob("fixtures/vk_web/*.pdf"))[:2]
    tag = str(time.time_ns()).encode()

    def upload(extra: dict, salt: bytes, dup_first: bool = False):
        files = [("files", (f"c{i}.pdf", p.read_bytes() + tag + salt, "application/pdf")) for i, p in enumerate(fx)]
        if dup_first:   # тот же файл, что уже загружен: его пропустят, номера отметок сдвигать нельзя
            files.insert(0, ("files", ("dup.pdf", fx[0].read_bytes() + tag + b"a", "application/pdf")))
        r = c.post("/analyze", files=files, follow_redirects=False,
                   data={"csrf_token": extract_csrf(page), "operator_name": op_name, "stage": "2", **extra})
        aid = int(r.headers["location"].split("/analysis/")[1].split("?")[0])
        rows = sorted(get_analyses_for_batch(get_analysis_by_id(aid)["batch_id"]), key=lambda a: a["id"])
        return [int(a.get("interim") or 0) for a in rows]

    assert upload({"interim_idx": ["1", "мусор"]}, b"a") == [0, 1]   # отмечен только второй файл
    assert upload({}, b"b") == [0, 0]
    assert upload({"interim": "1"}, b"c") == [1, 1]                  # прежняя отметка «все разом»
    # Первый файл — дубликат и пропущен; отметка стояла на третьем (номер 2) — она и осталась
    assert upload({"interim_idx": "2"}, b"d", dup_first=True) == [0, 1]
    # Число из тысяч цифр — не ошибка сервера, а мусор
    assert upload({"interim_idx": ["9" * 5000, "0"]}, b"e") == [1, 0]
    # Два одинаковых файла в одной загрузке, отмечен второй: остаётся первый — с отметкой
    same = fx[0].read_bytes() + tag + b"f"
    r = c.post("/analyze", follow_redirects=False,
               files=[("files", ("a.pdf", same, "application/pdf")), ("files", ("a_copy.pdf", same, "application/pdf"))],
               data={"csrf_token": extract_csrf(page), "operator_name": op_name, "stage": "2", "interim_idx": "1"})
    assert get_analysis_by_id(int(r.headers["location"].split("/analysis/")[1].split("?")[0]))["interim"] == 1


def test_interim_partial_last_phase_is_in_progress_not_stuck():
    """Переписка ещё идёт: частично пройденная последняя фаза — «в процессе»; провал остаётся застреванием."""
    f = lambda st: {"status": st, "summary": "", "wins": [], "fails": []}
    ph = {"reached": 2, "stuck": 2, "in_progress": False, "overall": "",
          "f2": f("partial"), "f3": f("not_reached"), "f4": f("not_reached")}
    L._interim_phases(ph)
    assert ph["stuck"] is None and ph["in_progress"] is True
    assert "Ф2 в процессе" in L._phases_md(ph) and "застрял" not in L._phases_md(ph)
    failed = {"reached": 3, "stuck": 3, "in_progress": False, "f3": {"status": "failed"}}
    L._interim_phases(failed)
    assert failed["stuck"] == 3 and failed["in_progress"] is False
    L._interim_phases(None)   # разбор без фаз (набивщик)


def test_objection_dictionary_marks_checklist():
    from src.reply_check import OBJECTION, reply_candidates, checklist_block
    for w in ("просто угадал", "скам монета", "монета неликвидная", "не успеешь выйти", "фотки сделаны ИИ",
              "инсайдов не бывает", "закроются об тебя", "плечи это риски", "маркетмейкеры обманывают",
              "монеты растут за битком", "найти дропов", "не лезу если не разбираюсь", "крипта мыльный пузырь",
              "для маркет мейкеров это копейки", "пусть даст пробник", "почему все так не зарабатывают",
              "доверял бы только близким", "знать бы лично", "создал две группы", "на пампах закрываются об людей"):
        assert OBJECTION.search(w), w
    for w in ("как дела", "мне нравится моя работа", "копейками торговать", "скрины пришли", "люблю читать"):
        assert not OBJECTION.search(w), w
    tr = ("Переписка: Оператор ↔ Иван\n\n"
          "[01.10 10:00] Иван: да это скам монета\n"
          "[01.10 10:01] Оператор: ну хз\n"
          "[01.10 10:02] Иван: а ты где работаешь?")
    items = reply_candidates(tr)
    assert [i["objection"] for i in items] == [True, False]
    block = checklist_block(items)
    assert "[возражение] да это скам монета" in block and "fails Ф3" in block
    assert "[возражение]" not in checklist_block([i for i in items if not i["objection"]])
    # Переполнение списка: возражение в конце не вытесняется тяжёлыми темами из начала
    long = "Переписка: Оператор ↔ Иван\n\n" + "\n".join(f"[01.10 10:{i:02d}] Иван: мне тяжело {i} раз" for i in range(40))
    long += "\n[01.10 11:00] Иван: да это развод"
    items = reply_candidates(long)
    assert len(items) == 30 and items[-1]["text"] == "да это развод" and items[-1]["objection"]
    for w in ("звучит заманчиво", "сидел на скамейке", "памперсы кончились", "ты угадал, я из Питера",
              "дочка нарисовала кота", "я рискну, давай", "плечи болят", "выходных не бывает", "мороз в минус",
              "мне 115 лет", "в 115 школе учился", "дом 115"):
        assert not OBJECTION.search(w), w
    for w in ("115 ФЗ", "по 115-ФЗ заблочат все счета", "115-й ФЗ никто не отменял", "по 115 заблокируют",
              "нужно много вложить чтоб окупиться"):
        assert OBJECTION.search(w), w


def test_legend_slips_without_normal_doubt_phrases():
    from src.qualitative import LEGEND_SLIP_PATTERNS
    import re
    for phrase in ("я тоже не уверен", "сам сомневаюсь"):
        assert not any(re.search(p, phrase, re.I) for p, _ in LEGEND_SLIP_PATTERNS), phrase


def test_f2_prompt_and_forbidden_fails():
    p = Q.system_single(2)
    assert "Ты сам для чего стараешься то?" in p and "порекомендуешь книги" in p
    assert "только на Ф1" in p and "«не интересно» про тему — возражение" in p
    assert "«скам монета»" in p and "Ф2 · доверие и цели" in Q.SYSTEM_GROUP_STAGE2
    assert "115-ФЗ, заблокируют счета" in p and "вложить, чтобы окупиться" in p
    # Спор от 24.11.2026: ответ про декларацию на «115-ФЗ, заблокируют счета» — довод по сути, а не уход в сторону
    assert "прибыль можно вписать в декларацию" in p and "довод был, сомнение осталось" in p
    assert "прибыль можно вписать в декларацию" not in Q.system_single(1)
    data = {"phases": {"reached": 2, "items": [{"phase": "f2", "status": "partial", "summary": "", "wins": [], "fails": [
        "Так и не узнали, зачем ему деньги и что не устраивает в работе",
        "Так и не выяснено, чем он недоволен на работе",
        "Что не устраивает в работе, так и не прозвучало",
        "Собеседник сам написал, что его не устраивает зарплата, — оператор не подхватил тему",
        "Оператор ни разу не спросил о целях"]}]}}
    L._norm_phases(data)
    assert data["phases"]["f2"]["fails"] == [
        "Собеседник сам написал, что его не устраивает зарплата, — оператор не подхватил тему",
        "Оператор ни разу не спросил о целях"]


def test_summary_numbers_count_interim_rows_and_toggle_marks_stale():
    from app.services import dynamics
    from app.services.compare import compare_with_previous
    from app.services.group_view import summary_staleness
    md = ("## Сводка по группе (3 диалогов)\n\n**Общий уровень группы: 6.0 / 10**\n\n### Таблица оценок\n"
          "| № | Собеседник | Тип | Оценка | Дошли до фазы | Ф2 | Ф3 | Ф4 | Коротко |\n|---|---|---|---|---|---|---|---|---|\n"
          "| 1 | Анна | открытый | 7 | Ф4 | ✅ | ✅ | ✅ | Шанс 8/10 |\n"
          "| 2 | Борис | закрытый | 5 | Ф4 | ✅ | ◐ | ❌ | Шанс 4/10 |\n"
          "| 3 | Вера | открытый | 6 | Ф2 | ◐ | — | — | Шанс 2/10 (ещё идёт) |\n")
    m = dynamics.summary_metrics(md, 2)
    # Средний шанс — по всем трём строкам; до Ф4 промежуточный диалог пока не дошёл
    assert m["chance"] == round((8 + 4 + 2) / 3, 1) and "n_interim" not in m and dynamics._phase_from_table(md, 4) == (2, 1)
    # «было → стало»: доля фазы — из всех диалогов сводки, промежуточный тоже в счёте
    prev_md = md.replace("| ✅ | ✅ | ✅ |", "| ✅ | ✅ | ❌ |").split("| 3 | Вера")[0]
    prev = {"content_md": prev_md, "n": 2, "created_at": "2026-11-01T10:00"}
    cur = {"content_md": md, "n": 3, "created_at": "2026-11-02T10:00"}
    rows = {r["key"]: r for r in compare_with_previous([prev, cur], cur, 2)["rows"]}
    assert rows["f4"]["now"] == "1 из 3" and rows["f4"]["was"] == "0 из 2"
    # Сводка, собранная по старым правилам (фазы только по завершённым, а их нет): долю из «0 из 0» не выдумываем
    old = md + ("\n### Фазы продажника\n**Ф2 · доверие и цели** — дошли 0 из 0, достигнута в 0 (завершённых диалогов нет).\n"
                "**Ф3 · возражения** — дошли 0 из 0, достигнута в 0.\n**Ф4 · желание купить** — дошли 0 из 0, достигнута в 0.\n")
    assert dynamics.summary_metrics(old, 2)["phases"]["f2"]["total"] == 0
    cmp_old = compare_with_previous([prev, dict(cur, content_md=old)], dict(cur, content_md=old), 2)
    assert not {"f2", "f3", "f4"} & {r["key"] for r in (cmp_old or {}).get("rows", [])}
    # В строке фазы «из M» — доля от него
    new = md + "\n### Фазы продажника\n**Ф4 · желание купить** — дошли 2 из 3, достигнута в 1.\n"
    rows = {r["key"]: r for r in compare_with_previous([prev, dict(cur, content_md=new)], dict(cur, content_md=new), 2)["rows"]}
    assert rows["f4"]["now"] == "1 из 3"
    # «из M» после «достигнута» — не число диалогов группы: берём все диалоги сводки
    odd = md + "\n### Фазы продажника\n**Ф4 · желание купить** — дошли двое, достигнута в 1 из 2.\n"
    assert dynamics.summary_metrics(odd, 2)["phases"]["f4"]["total"] is None
    # Отметку сменили после сводки — плашка «устарела»
    summ = {"content_md": md, "status": "done", "created_at": "2026-11-02T10:00", "n": 2}
    res = [{"analysis_id": 1, "ai_state": "done", "ai_meta": {"created_at": "2026-11-01T09:00"}},
           {"analysis_id": 2, "ai_state": "done", "ai_meta": {"created_at": "2026-11-01T09:00"},
            "interim_at": "2026-11-03T10:00"}]
    assert summary_staleness(summ, res)["marked"] == 1
    res[1]["interim_at"] = "2026-11-01T08:00"
    assert summary_staleness(summ, res) is None


def test_toggle_sets_interim_at():
    op = ensure_operator(_uniq("int_at"))
    u = _user(op)
    aid = _chat(op, u["id"], _uniq("Гг"), 5.0, 5)
    assert not get_analysis_by_id(aid).get("interim_at")
    set_interim(aid, True)
    assert get_analysis_by_id(aid)["interim_at"]


def test_single_regen_rebuilds_existing_summary(monkeypatch):
    from app.db import claim_llm_running, release_llm_running, save_group_summary
    op = ensure_operator(_uniq("auto_sum"))
    u = _user(op)
    a1 = _chat(op, u["id"], _uniq("Аа"), 7.0, 7)
    a2 = _chat(op, u["id"], _uniq("Бб"), 6.0, 6)
    scope = tscope(op, u["id"])
    calls = []
    monkeypatch.setattr(ai_jobs, "summarize_group", lambda items, stage: calls.append(len(items)) or "новая сводка")
    monkeypatch.setattr(ai_jobs, "drop_unverified_examples", lambda md, tr: (md, 0))
    # Сводки ещё нет — сами не собираем (первую собирает загрузка или кнопка)
    assert not ai_jobs._auto_refresh_summary(a1, op, 2, scope, "m")
    save_group_summary(op, 2, scope, "старая сводка", "m", 2)
    # Соседняя переписка ещё пересоздаётся — ждём её, сводку соберёт она
    assert claim_llm_running(a2)
    assert not ai_jobs._auto_refresh_summary(a1, op, 2, scope, "m")
    release_llm_running(a2)
    # Сводка новее всех разборов — пересобирать нечего
    assert not ai_jobs._auto_refresh_summary(a1, op, 2, scope, "m")
    save_llm_qualitative(a1, "## Разбор", "m", {"phases": {"reached": 2, "f2": {"status": "achieved"}}, "overall": 7.0})
    # Соседняя переписка без готового разбора — сама не разбирается (платно), сводка из готовых
    a3 = _chat(op, u["id"], _uniq("Вв"), 5.0, 5)
    save_llm_qualitative(a3, "## Старый разбор", "m", {"overall": 5.0})   # без фаз — в сводку не годится
    monkeypatch.setattr(ai_jobs, "analyze_single", lambda *a, **k: (_ for _ in ()).throw(AssertionError("платный разбор")))
    assert ai_jobs._auto_refresh_summary(a1, op, 2, scope, "m")
    assert calls == [2] and get_group_summary(op, 2, scope)["content_md"] == "новая сводка"
