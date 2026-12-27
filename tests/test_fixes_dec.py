"""Исправления декабря: удаление оператора — только главный админ; id не переиспользуются;
смена отметки «ещё идёт» сбрасывает исход и разметку; медиана ответа в отчёте — по всем ответам, не среднее. API ИИ не вызывается."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.db import (INTERIM_CHANGED_SRC, create_user, delete_operator, ensure_operator, get_analysis_by_id,
                    get_conn, get_outcome_rows, get_user_by_id, get_user_by_username, save_analysis, save_chat,
                    set_interim, set_batch_stage, text_stamp)
from app.main import app
from app.services import outcomes as O
from tests.conftest import extract_csrf, login_client, tbatch


def _uniq(p: str) -> str:
    return f"{p}_{time.time_ns()}"


def _analysis(op_id: int, uploader: int = None, median: int = 60) -> int:
    chat_id = save_chat(op_id, _uniq("c"), "c.pdf", 2, 2, {"transcript": "[01.10 10:00] К: привет\n[01.10 10:01] О: да"})
    return save_analysis(chat_id, op_id, 2, 2, {"median": median}, {}, {}, full_analysis={"results": []},
                         stage=2, uploaded_by=uploader, batch_id=tbatch(op_id, uploader))


def test_bound_admin_cannot_delete_operator():
    victim = ensure_operator(_uniq("victim"))
    own = ensure_operator(_uniq("own"))
    name = _uniq("adm_bound")
    create_user(name, "bound-admin-pass-1", role="admin", operator_id=own)
    c = login_client(TestClient(app), name, "bound-admin-pass-1")
    try:
        page = c.get("/admin/operators")
        assert page.status_code == 200 and f"/admin/operators/{victim}/delete" not in page.text
        r = c.post(f"/admin/operators/{victim}/delete", data={"csrf_token": extract_csrf(page.text)},
                   follow_redirects=False)
        assert r.status_code == 403
        assert get_conn().execute("SELECT 1 FROM operators WHERE id = ?", (victim,)).fetchone()
    finally:
        delete_operator(victim)
        delete_operator(own)


def test_main_admin_deletes_operator():
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    c = login_client(TestClient(app), "admin", "admin-test-password-ok")
    victim = ensure_operator(_uniq("victim"))
    page = c.get("/admin/operators")
    assert f"/admin/operators/{victim}/delete" in page.text
    r = c.post(f"/admin/operators/{victim}/delete", data={"csrf_token": extract_csrf(page.text)},
               follow_redirects=False)
    assert r.status_code == 303 and "deleted_op=1" in r.headers["location"]
    assert not get_conn().execute("SELECT 1 FROM operators WHERE id = ?", (victim,)).fetchone()


def test_ids_not_reused_after_delete():
    """Удалили последнего оператора с логином и загрузкой — новый не получает их id (вход и загрузки удалённого)."""
    op = ensure_operator(_uniq("gone"))
    uid = create_user(_uniq("gone_u"), "gone-user-pass-1", role="operator", operator_id=op)
    aid = _analysis(op, uid)
    delete_operator(op)
    assert get_user_by_id(uid) is None
    op2 = ensure_operator(_uniq("new"))
    uid2 = create_user(_uniq("new_u"), "new-user-pass-12", role="operator", operator_id=op2)
    aid2 = _analysis(op2, uid2)
    try:
        assert op2 > op and uid2 > uid and aid2 > aid
    finally:
        delete_operator(op2)


def test_autoincrement_migration_keeps_rows(tmp_path):
    """Старая таблица без AUTOINCREMENT пересобирается с теми же строками, колонками и индексами;
    счётчик — не ниже id, на которые ещё ссылаются (удалённые до миграции тоже не вернутся)."""
    import sqlite3
    from app.db import _migrate_autoincrement
    conn = sqlite3.connect(str(tmp_path / "old.db"))
    conn.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, extra TEXT);
        CREATE INDEX idx_u_extra ON users (extra);
        CREATE TABLE analyses (id INTEGER PRIMARY KEY, uploaded_by INTEGER);
        INSERT INTO users VALUES (1, 'a', 'x'), (2, 'b', 'y');
        INSERT INTO analyses VALUES (1, 7);
    """)
    conn.commit()
    _migrate_autoincrement(conn)
    _migrate_autoincrement(conn)        # повторный запуск — ничего не делает
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'users'").fetchone()[0]
    assert "AUTOINCREMENT" in sql.upper()
    assert conn.execute("SELECT * FROM users ORDER BY id").fetchall() == [(1, "a", "x"), (2, "b", "y")]
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_u_extra'").fetchone()
    conn.execute("INSERT INTO users (username) VALUES ('c')")
    assert conn.execute("SELECT id FROM users WHERE username = 'c'").fetchone()[0] == 8   # uploaded_by = 7
    conn.close()


def test_interim_change_makes_outcome_and_tags_stale():
    op = ensure_operator(_uniq("int_op"))
    try:
        aid = _analysis(op)
        stamp = text_stamp(get_analysis_by_id(aid))
        with get_conn() as conn:
            conn.execute("UPDATE analyses SET outcome_ai = ? WHERE id = ?",
                         (json.dumps({"outcome": "refused", "reason_code": "other", "src": stamp}), aid))
            conn.execute("INSERT INTO seller_tags (analysis_id, status, src, result_json) VALUES (?, 'done', ?, '{}')",
                         (aid, stamp))
        row = get_outcome_rows([aid])[0]
        assert O.effective(row)["state"] == "ok" and not O.needs_ai(row)

        assert set_interim(aid, False) is False            # не изменилась — ничего не сбрасываем
        assert O.effective(get_outcome_rows([aid])[0])["state"] == "ok"

        assert set_interim(aid, True) is True
        row = get_outcome_rows([aid])[0]
        e = O.effective(row)
        assert e["state"] == "stale" and e["stale_interim"] and O.needs_ai(row)
        src = get_conn().execute("SELECT src FROM seller_tags WHERE analysis_id = ?", (aid,)).fetchone()[0]
        assert src == INTERIM_CHANGED_SRC
        from app.services.seller_base import tag_state
        st = tag_state(get_analysis_by_id(aid), {"status": "done", "result_json": "{}", "src": src})
        assert st["code"] == "stale_text" and "ещё идёт" in st["label"]
    finally:
        delete_operator(op)


def test_batch_stage_change_moves_whole_upload_and_stales_seller_data():
    """П.7: смена этапа батча — все переписки загрузки; ставшие продажниками получают
    устаревшие исход и разметку (как после смены «ещё идёт»); повтор — ничего не меняет."""
    op = ensure_operator(_uniq("stg_op"))
    try:
        aid = _analysis(op)                          # stage=2
        batch = get_analysis_by_id(aid)["batch_id"]
        stamp = text_stamp(get_analysis_by_id(aid))
        with get_conn() as conn:
            conn.execute("UPDATE analyses SET outcome_ai = ? WHERE id = ?",
                         (json.dumps({"outcome": "refused", "reason_code": "other", "src": stamp}), aid))
            conn.execute("INSERT INTO seller_tags (analysis_id, status, src, result_json) VALUES (?, 'done', ?, '{}')",
                         (aid, stamp))
        assert O.effective(get_outcome_rows([aid])[0])["state"] == "ok"

        assert set_batch_stage(batch, 1) == 1        # стали набивщиками
        assert get_analysis_by_id(aid)["stage"] == 1
        assert get_outcome_rows([aid]) == []         # продажи не видят набивщиков
        # Набивщику исход не нужен — устаревание не применяли
        assert json.loads(get_conn().execute("SELECT outcome_ai FROM analyses WHERE id = ?", (aid,)).fetchone()[0])["src"] == stamp

        assert set_batch_stage(batch, 2) == 1        # обратно в продажники
        assert get_analysis_by_id(aid)["stage"] == 2
        row = get_outcome_rows([aid])[0]
        assert O.effective(row)["state"] == "stale" and O.needs_ai(row)
        src = get_conn().execute("SELECT src FROM seller_tags WHERE analysis_id = ?", (aid,)).fetchone()[0]
        assert src == INTERIM_CHANGED_SRC
        assert set_batch_stage(batch, 2) == 0        # этап уже тот — ничего не меняем
    finally:
        delete_operator(op)


def test_report_median_is_not_average():
    """Итог «Время ответа» в отчёте загрузки — медиана по всем ответам (как в админке), а не среднее."""
    import re
    op = ensure_operator(_uniq("med_op"))
    name = _uniq("med_u")
    uid = create_user(name, "median-user-pass", role="operator", operator_id=op)
    try:
        aids = []
        for i, med in enumerate((60, 60, 600)):        # медиана — 1 мин, среднее — 4 мин
            client = f"Клиент{i}"
            chat_id = save_chat(op, client, f"{client}.pdf", 2, 2, {"transcript": "x"})
            full = {"results": [{"chat": {"client_name": client}, "original_filename": f"{client}.pdf",
                                 "qualitative": {}, "metrics": {"median_response_seconds": med, "min_response_seconds": 10,
                                                                "max_response_seconds": 900, "n_response": 3,
                                                                "chars_operator": 100, "chars_client": 100,
                                                                "ratio_operator_over_client": 1.0}}]}
            aids.append(save_analysis(chat_id, op, 2, 2, {"median": med}, {}, {}, full_analysis=full, stage=2,
                                      uploaded_by=uid, batch_id=tbatch(op, uid)))
        c = login_client(TestClient(app), name, "median-user-pass")
        html = c.get(f"/analysis/{aids[0]}").text
        row = re.search(r"По загрузке</td><td>(.*?)</td>", html)
        assert row and "1 мин" in row.group(1) and "4 мин" not in row.group(1), row and row.group(1)
    finally:
        delete_operator(op)


def test_interim_changed_while_ai_detects_outcome(monkeypatch):
    """Отметку поменяли, пока ИИ определял исход: результат по старой отметке не считается свежим —
    исход определяется ещё раз, уже по новой отметке."""
    from app.db import claim_outcome_running
    op = ensure_operator(_uniq("race_op"))
    try:
        aid = _analysis(op)
        seen = []

        def fake_detect(transcript, interim, followup=""):
            seen.append(interim)
            if len(seen) == 1:
                set_interim(aid, True)          # пользователь нажал «ещё идёт», пока ИИ думал
            return {"outcome": "refused", "reason_code": "other", "reason": "", "quote": ""}
        monkeypatch.setattr(O, "detect_outcome", fake_detect)
        token = claim_outcome_running(aid)
        O.run_outcome(aid, token)
        assert seen == [False, True]
        row = get_outcome_rows([aid])[0]
        assert O.effective(row)["state"] == "ok" and not O.needs_ai(row)
    finally:
        delete_operator(op)


def _report_race(monkeypatch, done_summary, later_rows=None):
    """Дозагрузка разобрана здесь, а сводку в это время собирал другой процесс: ждём его и смотрим,
    соберём ли сводку ещё раз. → вызовы сборки сводки."""
    from app.db import PROCESS_OWNER
    from app.services import ai_jobs
    rows = [{"id": 1}, {"id": 2}, {"id": 3}]
    items = [{"rid": r["id"], "client_name": "к", "analysis_md": "md"} for r in rows]
    from datetime import datetime
    waits = []
    states = iter([{"status": "running", "owner": PROCESS_OWNER, "created_at": datetime.now().isoformat()},
                   done_summary, done_summary, done_summary])
    built = []
    monkeypatch.setattr(ai_jobs, "_collect_items", lambda *a, **k: items)
    monkeypatch.setattr(ai_jobs, "_scope_rows", lambda *a: later_rows or rows)
    monkeypatch.setattr(ai_jobs, "get_group_summary", lambda *a: next(states))
    monkeypatch.setattr(ai_jobs, "get_llm_qualitative", lambda rid: {"created_at": "2026-12-22T10:00:00"})
    monkeypatch.setattr(ai_jobs, "claim_group_running", lambda *a: True)
    monkeypatch.setattr(ai_jobs, "_sleep", lambda s: waits.append(s))
    monkeypatch.setattr(ai_jobs, "_finalize_and_save_summary", lambda op, st, sc, its, *a: built.append(len(its)))
    ai_jobs._gen_report_once(7, rows, "m", False, 2, "u1", own={3}, group_owned=False)
    assert waits                                   # чужую сборку действительно ждали
    return built


def test_summary_rebuilt_when_other_process_missed_new_chats(monkeypatch):
    # другой процесс собрал сводку из двух разборов — без только что сделанной переписки
    assert _report_race(monkeypatch, {"status": "done", "n": 2, "created_at": "2026-12-22T10:05:00"}) == [3]


def test_summary_not_rebuilt_when_already_covers(monkeypatch):
    # сводка уже из всех трёх разборов и новее каждого — второй раз не платим
    assert _report_race(monkeypatch, {"status": "done", "n": 3, "created_at": "2026-12-22T10:05:00"}) == []


def test_qa_of_dead_process_shown_interrupted():
    """Вопрос к ИИ, процесс которого умер (рестарт сайта), не висит «в работе» — сразу «прервался»."""
    from app.db import QA_INTERRUPTED, add_group_qa, get_group_qa, group_qa_running, list_group_qa
    op = ensure_operator(_uniq("qa_op"))
    try:
        qid = add_group_qa(op, 2, "u0.x", "вопрос", None)
        assert group_qa_running(op, 2, "u0.x")                          # свой живой процесс
        with get_conn() as conn:
            conn.execute("UPDATE llm_group_qa SET owner = 'boot:999999999:1' WHERE id = ?", (qid,))
        assert not group_qa_running(op, 2, "u0.x")
        assert get_group_qa(qid)["status"] == "error"
        assert list_group_qa(op, 2, "u0.x")[0]["error"] == QA_INTERRUPTED
    finally:
        delete_operator(op)


def test_fix_mojibake():
    from app.sanitize import fix_mojibake
    assert fix_mojibake("VK ╨а╨╛╨╝╨░╨╜ ╨С╨╛╨▒ 2026-11-03.pdf") == "VK Роман Боб 2026-11-03.pdf"
    assert fix_mojibake("╨б╨╡╤А╨│╨╡╨╕╠Ж") == "Сергей"                    # «й» из двух знаков — в один
    for ok in ("Обычное имя.pdf", "таблица ── │ ┼", "", None):
        assert fix_mojibake(ok) == ok



def test_summary_left_to_next_round_when_chats_added_while_waiting(monkeypatch):
    # пока ждали, дозагрузили ещё переписку — сводку соберёт следующий круг воркера (один платный вызов, а не два)
    more = [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
    assert _report_race(monkeypatch, {"status": "done", "n": 2, "created_at": "2026-12-22T10:05:00"}, more) == []


def test_fix_mojibake_whole_string():
    from app.sanitize import fix_mojibake
    assert fix_mojibake("╨а╨╛╨╝╨░╨╜ тАФ ╨С╨╛╨▒ 2026.pdf") == "Роман — Боб 2026.pdf"
    assert fix_mojibake("╨з╨░╤В тДЦ 5.pdf") == "Чат № 5.pdf"


# ── Задания ИИ (без сдвига оценок) ───────────────────────────────────────────

_OBJ_CARD = {"quote": "пахнет наебаловом, везде где деньги просят вперёд",
             "operator_reply": "Да, тут согласен, на последние деньги в такое лезть точно не стоит",
             "note": "Формально согласился, довода про предоплату нет."}


def test_seller_objection_card_kept_without_better():
    from app.services.llm_analysis import _fmt_analysis_md, _normalize_recs
    ph = {"reached": 3, "items": [], "overall": ""}
    norm = lambda sig, phases=ph: _normalize_recs({"scores": {}, "missed_signals": [dict(sig)],
                                                   **({"phases": phases} if phases else {})})
    for empty in ({}, {"suggested": ""}, {"suggested": None}):
        d = norm({**_OBJ_CARD, **empty})
        assert [s["quote"] for s in d["missed_signals"]] == [_OBJ_CARD["quote"]]
        assert d["missed_signals"][0]["suggested"] == ""
    # повторная нормализация (показ, экспорт) карточку не теряет
    d = _normalize_recs(dict(d, phases=ph))
    assert len(d["missed_signals"]) == 1
    md = _fmt_analysis_md(dict(d, phases=None), "Вилли")
    assert "Промах: Формально согласился" in md and "Можно было" not in md
    # «лучше» = ответ оператора с приставкой или без: ответ был по делу, карточки нет
    for better in ("Да, понимаю. " + _OBJ_CARD["operator_reply"], _OBJ_CARD["operator_reply"]):
        assert norm({**_OBJ_CARD, "suggested": better})["missed_signals"] == []
    # настоящий довод не трогаем
    s, = norm({**_OBJ_CARD, "suggested": "Понимаю. Вторую часть платишь только после выхода в плюс"})["missed_signals"]
    assert s["suggested"].endswith("в плюс")
    # набивщик; не возражение; без пояснения; требование вопроса — карточки без фразы по-прежнему нет
    assert norm(_OBJ_CARD, None)["missed_signals"] == []
    assert norm({"quote": "у меня отец болеет", "note": "Нет отклика на болезнь."})["missed_signals"] == []
    assert norm({**_OBJ_CARD, "note": ""})["missed_signals"] == []
    assert norm({**_OBJ_CARD, "note": "Не уточнил, что именно смущает."})["missed_signals"] == []


def test_prompts_example_for_each_tip_and_short_seller_summary():
    from app.services import qual_prompts as Q
    s1, s2 = Q.SYSTEM_GROUP, Q.SYSTEM_GROUP_STAGE2
    assert "обязательна у КАЖДОГО приёма" in s1 and "пропусти его молча" not in s1
    # Сводке продажника правила разбора одной переписки не нужны, цели фаз и формат — нужны
    assert "САМОПРОВЕРКА" not in s2 and "Режим B" not in s2 and "Рубрика оценки" not in s2
    assert Q.PHASE_GOALS in s2 and "Без давления и допросов" in s2 and "### Таблица оценок" in s2
    assert len(s2) < 20_000
    # Разбор переписки продажника правила сохранил
    assert "САМОПРОВЕРКА" in Q.SYSTEM_SINGLE_STAGE2 and "ломает легенду" in Q.SYSTEM_SINGLE_STAGE2
    assert "ломает легенду" not in Q.SYSTEM_SINGLE_STAGE1


def test_seller_schema_legend_slips_required():
    from app.services.qual_prompts import ANALYSIS_TOOL, ANALYSIS_TOOL_STAGE2
    s1, s2 = ANALYSIS_TOOL["input_schema"], ANALYSIS_TOOL_STAGE2["input_schema"]
    assert "legend_slips" in s2["required"] and "legend_slips" not in s1["required"]
    assert s2["properties"]["legend_slips"]["items"]["required"] == ["quote", "note"]
    assert "required" not in s1["properties"]["legend_slips"]["items"]
    sug = lambda s: s["properties"]["missed_signals"]["items"]["properties"]["suggested"]["description"]
    assert "пустая строка, карточку всё равно оставь" in sug(s2) and "карточку всё равно" not in sug(s1)


def test_tip_example_from_operator_or_client_only():
    from app.services.group_view import drop_unverified_examples, parse_group_md
    md = ("**Общий уровень группы: 7.0 / 10**\n\n### Общий вердикт по группе\nВывод.\n"
          "Главный резерв роста: одно действие.\n\n"
          "1. **Не повторять вопрос.** Подождать.\nПример (Иван): оператор: «Так что скажешь?» → лучше: «Ладно, не горит)»\n"
          "2. **Отвечать на тяжёлое.** Одной фразой.\nПример (Пётр): собеседник: «Третий месяц с гипсом» → лучше: «Ого, пусть срастается»\n")
    tr = ["[01.10 10:00] Оператор: Так что скажешь?", "[01.10 10:00] Пётр: Третий месяц с гипсом"]
    # фраза собеседника под подписью «оператор:» — пример убираем
    swapped = md.replace("оператор: «Так что скажешь?»", "оператор: «Третий месяц с гипсом»")
    assert drop_unverified_examples(swapped, tr)[1] == 1
    out, dropped = drop_unverified_examples(md, tr)
    assert dropped == 0
    a, b = parse_group_md(out)["tips"]
    assert (a["example"]["who"], a["example"]["was"], a["example"]["client"]) == ("Иван", "Так что скажешь?", "")
    assert (b["example"]["client"], b["example"]["was"]) == ("Третий месяц с гипсом", "") and b["example"]["better"]


def test_dynamics_chance_from_analyses():
    import json
    from app.db import save_analysis, save_chat, save_group_summary
    from app.services.dynamics import operator_dynamics
    op = ensure_operator(_uniq("chance_op"))
    try:
        for bid, chances in (("ch_a", (4, 6)), ("ch_b", (7, None))):
            bid = _uniq(bid)
            for i, c in enumerate(chances):
                chat = save_chat(op, f"К{i}_{bid}", f"{bid}{i}.pdf", 2, 1, {"transcript": "[10:00] К: привет"})
                aid = save_analysis(chat, op, 2, 2, {}, {}, {}, stage=2, uploaded_by=None, batch_id=bid)
                data = {"phases": {"reached": 2}, "continuation_chance": c} if c else {"continuation_chance": 1}
                with get_conn() as conn:
                    conn.execute("UPDATE analyses SET llm_qualitative_json = ? WHERE id = ?",
                                 (json.dumps({"status": "done", "data": data}), aid))
            save_group_summary(op, 2, f"u0.{bid}", "**Общий уровень группы: 7.0 / 10**\n" + bid, "m", 2)
        d, = operator_dynamics(op, (2,))
        assert sorted(p["chance"] for p in d["points"]) == [5.0, 7.0]   # разбор без фаз не в счёт
        assert d["has_chance"] and d["chart"]["chance"]
    finally:
        delete_operator(op)


# ── Пакет со сдвигом оценок (22.12.2026) ─────────────────────────────────────

def _f4(status, fails):
    from app.services.llm_analysis import _norm_phases
    d = {"phases": {"reached": 4, "overall": "", "items": [
        {"phase": "f4", "status": status, "summary": "с", "wins": [], "fails": list(fails)}]}}
    _norm_phases(d)
    return d["phases"]["f4"]["status"], d["phases"]["f4"]["fails"]


def test_f4_client_not_interested_is_not_operator_fail():
    client = ["Интерес к покупке не появился: «сам решай»", "Собеседник не проявил интереса к покупке для себя",
              "Интереса для себя пока нет", "Собеседник отказался от темы", "Не хочет покупать: «оператор врёт»",
              "Собеседник не заинтересовался темой", "Желания купить нет", "Покупать для себя собеседник не хочет",
              "Пока наблюдает, к покупке не готов", "Собеседник отказался от предложенной темы"]
    for x in client:
        assert _f4("partial", [x]) == ("partial", []), x
        assert _f4("failed", [x]) == ("partial", []), x
        assert _f4("achieved", [x]) == ("partial", []), x
    own = ["Оператор прямо предложил купить, собеседник отказался", "Проигнорировал интерес: «а мне так можно?»",
           "Дожимал после «денег нет»", "Интерес не появился: оператор сам обесценил тему",
           "Собеседник отказался, но разговор продолжили уговорами", "Настаивал на покупке после отказа, интерес не появился",
           "Позвал купить вместе, собеседник отказался", "Спросил в лоб «будешь брать?», собеседник отказался",
           "Собеседник сказал, что денег нет, — в ответ посоветовал взять кредит",
           "Собеседник спросил «сколько стоит», ответа не последовало — интерес не появился",
           "Не проявил интереса к словам собеседника «тоже хочу»", "Не раскрыл свой результат, поэтому интереса к покупке нет"]
    for x in own:
        assert _f4("failed", [x]) == ("failed", [x]), x
    # Нет денег — обстоятельство: пункт убираем, пройденная фаза остаётся пройденной
    assert _f4("achieved", ["Собеседник хочет зайти, но сейчас денег нет"]) == ("achieved", [])


def test_stage1_scale_and_taxonomy_versions():
    from app.services import qual_prompts as Q, seller_taxonomy as T
    p = Q.system_single(1)
    assert "отсюда начинай" not in p and "образцово" in p and "отреагировал сухо или мимо его слов" in p
    assert "sale" not in p and "этапа продажника" not in p and "не ниже 7." not in p
    assert "отреагировал сухо или мимо его слов" not in Q.system_single(2)
    assert T.TAXONOMY_VERSION == 2 and T.BY_CODE["s_warm"]["v"] == T.BY_CODE["s_responsive"]["v"] == 2


# ── Opus 5.6 с запасной Opus 5.5 ─────────────────────────────────────────────

def _fake_api(monkeypatch, replies):
    """replies — {модель: (код, тело)}; → список моделей, которым ушли запросы."""
    from app.services import llm_analysis as L
    sent = []

    class Resp:
        headers = {}

        def __init__(self, code, body):
            self.status_code, self._b, self.text = code, body, json.dumps(body)

        def json(self):
            return self._b

    def send(payload, *a, **k):
        sent.append(payload["model"])
        r = replies[payload["model"]]
        if isinstance(r, Exception):
            raise r
        return Resp(*r)
    monkeypatch.setattr(L, "_send", send)
    return sent


def _ok(text='{"x": 1}', stop="end_turn"):
    return 200, {"stop_reason": stop, "content": [{"type": "text", "text": text}]}


M56, M55 = "claude-opus-5-6", "claude-opus-5-5"
_TOOL_X = {"name": "t", "input_schema": {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}}


@pytest.mark.parametrize("bad", [
    _ok("", "refusal"), _ok("", "schema_enforcement_failed"), _ok("", "max_tokens"), _ok("не json"),
    (400, {"error": {"type": "invalid_request_error", "message": "x"}}),
    (404, {"error": {"type": "not_found_error", "message": "x"}}), (529, {"error": {"type": "overloaded_error"}}),
    "timeout"])
def test_opus_56_error_goes_to_opus_55(monkeypatch, bad):
    from app import errors
    from app.services import llm_analysis as L
    monkeypatch.setenv("ANTHROPIC_MODEL", M56)
    bad = L.LLMCallError(errors.AI_SLOW) if bad == "timeout" else bad
    sent = _fake_api(monkeypatch, {M56: bad, M55: _ok()})
    assert L._call_claude_structured("s", "u", _TOOL_X) == {"x": 1}
    assert sent == [M56, M55] and L.answered_model(M56) == M55
    if bad != _ok("не json"):     # для сводки это обычный текст
        sent.clear()
        assert L._call_claude("s", "u") == '{"x": 1}'
        assert sent == [M56, M55] and L.answered_model(M56) == M55


def test_opus_56_ok_or_hopeless_has_no_fallback(monkeypatch):
    from app.services import llm_analysis as L
    monkeypatch.setenv("ANTHROPIC_MODEL", M56)
    sent = _fake_api(monkeypatch, {M56: _ok(), M55: _ok()})
    assert L._call_claude_structured("s", "u", _TOOL_X) == {"x": 1}
    assert sent == [M56] and L.answered_model(M56) == M56
    # Деньги кончились и слишком длинная переписка — на другой модели то же самое
    for msg in ("Your credit balance is too low", "prompt is too long"):
        sent = _fake_api(monkeypatch, {M56: (400, {"error": {"type": "invalid_request_error", "message": msg}})})
        with pytest.raises(L.LLMCallError):
            L._call_claude_structured("s", "u", _TOOL_X)
        assert sent == [M56]
    # Обе модели ответили ошибкой — ошибка, без третьей попытки
    sent = _fake_api(monkeypatch, {M56: _ok("", "refusal"), M55: _ok("", "refusal")})
    with pytest.raises(L.LLMCallError):
        L._call_claude_structured("s", "u", _TOOL_X)
    assert sent == [M56, M55]
    # Другая модель из настроек запасной не имеет
    sent = _fake_api(monkeypatch, {"claude-sonnet-5-5": _ok("", "refusal")})
    with pytest.raises(L.LLMCallError):
        L._call_claude_structured("s", "u", _TOOL_X, model="claude-sonnet-5-5")
    assert sent == ["claude-sonnet-5-5"]


def test_saved_analysis_is_signed_by_answering_model(monkeypatch):
    from app.services import ai_jobs as J, llm_analysis as L
    from app.services.llm_usage import cost_usd
    saved = []
    monkeypatch.setattr(J, "analyze_single", lambda *a, **k: (L._with_fallback(M56, call), {}))
    monkeypatch.setattr(J, "_save_chat_analysis", lambda aid, md, model, data: saved.append((md, model)))

    def call(m):
        if m == M56:
            raise L.LLMCallError("сбой")
        return "разбор"
    J._run_analyze_single(0, "т", "к", M56, 2)
    assert saved == [("разбор", M55)]
    assert cost_usd(M56, 1_000_000, 1_000_000) == pytest.approx(24)
