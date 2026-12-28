"""Разметка базы продажника: хранение, захват, сведение ответов ИИ (ИИ — заглушка, платных вызовов нет)."""
import json

import pytest


def _seller_chat(text=None, stage=2, uploaded_by=None, batch=None, interim=0, phases=None, operator_id=None,
                 created_at=None):
    """Переписка продажника с разбором ИИ (фазы — в llm_qualitative_json). → analysis_id.
    operator_id — тот же продажник, что у другой переписки; created_at — порядок загрузок в ленте."""
    from tests.test_features_nov import _uniq   # первым: импорт приложения создаёт тестовую БД
    from app.db import ensure_operator, get_conn, init_db, save_analysis, save_chat, save_llm_qualitative
    init_db()
    op = operator_id or ensure_operator(_uniq("sb_op"))
    name = _uniq("Клиент")
    text = text or f"Переписка: Оператор ↔ {name}\n\n[01.10 10:00] Оператор: привет\n[01.10 10:05] {name}: привет"
    chat_id = save_chat(op, name, f"{name}.pdf", 2, 2, {"transcript": text})
    aid = save_analysis(chat_id, op, 2, 2, {}, {}, {}, full_analysis={"results": [{"chat": {"client_name": name}}]},
                        stage=stage, uploaded_by=uploaded_by, batch_id=batch or _uniq("b"), interim=interim)
    save_llm_qualitative(aid, "md", "m", data={"phases": phases or {"reached": 3}, "scale": 2, "overall": 7.0})
    if created_at:
        conn = get_conn()
        conn.execute("UPDATE analyses SET created_at = ? WHERE id = ?", (created_at, aid))
        conn.commit()
        conn.close()
    return aid


def test_migration_sets_seller_base_for_admins_with_own_stage2_uploads():
    """Галочка при миграции: у админа со своими загрузками этапа 2 — есть; у админа без них и у оператора — нет."""
    from tests.test_features_nov import _uniq
    from app.db import create_user, ensure_operator, get_conn, get_user_by_id, init_db, save_analysis, save_chat
    init_db()
    op = ensure_operator(_uniq("mig_op"))
    a_with = create_user(_uniq("mig_a1"), "user-pass-12345", role="admin", operator_id=op)
    a_without = create_user(_uniq("mig_a2"), "user-pass-12345", role="admin", operator_id=op)
    a_stage1 = create_user(_uniq("mig_a3"), "user-pass-12345", role="admin", operator_id=op)
    oper = create_user(_uniq("mig_o"), "user-pass-12345", role="operator", operator_id=op)
    for uid, stage in ((a_with, 2), (a_stage1, 1), (oper, 2)):
        chat = save_chat(op, _uniq("К"), "k.pdf", 2, 2, {"transcript": "x"})
        save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=stage, uploaded_by=uid)
    conn = get_conn()
    conn.execute("ALTER TABLE users DROP COLUMN seller_base")        # как на рабочей БД до выкатки (SQLite 3.40)
    conn.commit()
    conn.close()
    init_db()
    got = {uid: get_user_by_id(uid)["seller_base"] for uid in (a_with, a_without, a_stage1, oper)}
    assert got == {a_with: 1, a_without: 0, a_stage1: 0, oper: 0}


def test_tables_and_user_column_exist():
    from app.db import get_conn, init_db
    init_db()
    conn = get_conn()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    conn.close()
    assert {"seller_tags", "seller_tag_overrides", "seller_base_notes"} <= tables
    assert "seller_base" in cols


def test_claim_is_exclusive_and_save_clears_status():
    from app import db
    aid = _seller_chat()
    t1 = db.claim_seller_tag(aid)
    assert t1 and db.claim_seller_tag(aid) is None                 # второй захват живого — нельзя
    assert db.touch_seller_tag(aid, t1) is not None
    db.save_seller_tag(aid, t1, {"src": "s", "result": {"s_warm": {"state": "yes"}}, "raw": {}, "phases": {"reached": 3},
                                 "model": "claude-opus-5-5"})
    row = db.get_seller_tags([aid])[aid]
    assert row["status"] == "done" and json.loads(row["result_json"])["s_warm"]["state"] == "yes"
    assert db.touch_seller_tag(aid, t1) is None                     # захват снят — чужой метки нет


def test_dead_claim_is_taken_over(monkeypatch):
    from app import db
    aid = _seller_chat()
    t1 = db.claim_seller_tag(aid)
    conn = db.get_conn()
    conn.execute("UPDATE seller_tags SET pulse_at = '2000-01-01T00:00:00' WHERE analysis_id = ?", (aid,))
    conn.commit()
    conn.close()
    t2 = db.claim_seller_tag(aid)
    assert t2 and t2 != t1 and db.touch_seller_tag(aid, t1) is None


def test_overrides_roundtrip():
    from app import db
    aid = _seller_chat()
    db.set_seller_override(aid, "e_goals", "yes", 1)
    db.set_seller_override(aid, "s_warm", "na", 1)
    assert db.get_seller_overrides([aid])[aid] == {"e_goals": "yes", "s_warm": "na"}
    db.set_seller_override(aid, "e_goals", None, 1)                # None — вернуть «как решил ИИ»
    assert db.get_seller_overrides([aid])[aid] == {"s_warm": "na"}


def test_deletes_clean_all_three_tables():
    from app import db
    a1 = _seller_chat()
    a = db.get_analysis_by_id(a1)
    db.save_seller_tag(a1, None, {"src": "s", "result": {}, "raw": {}, "phases": {}, "model": "m"})
    db.set_seller_override(a1, "e_goals", "yes", 1)
    db.claim_seller_note(a["operator_id"], a["batch_id"])
    db.delete_batch(a1)
    conn = db.get_conn()
    n = [conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} = ?", (v,)).fetchone()[0]
         for t, c, v in (("seller_tags", "analysis_id", a1), ("seller_tag_overrides", "analysis_id", a1),
                         ("seller_base_notes", "batch_id", a["batch_id"]))]
    conn.close()
    assert n == [0, 0, 0]
    a2 = _seller_chat()
    db.save_seller_tag(a2, None, {"src": "s", "result": {}, "raw": {}, "phases": {}, "model": "m"})
    db.delete_analysis(a2)
    assert a2 not in db.get_seller_tags([a2])
    a3 = _seller_chat()
    op3 = db.get_analysis_by_id(a3)["operator_id"]
    db.save_seller_tag(a3, None, {"src": "s", "result": {}, "raw": {}, "phases": {}, "model": "m"})
    db.claim_seller_note(op3, "x")
    db.delete_operator(op3)
    assert a3 not in db.get_seller_tags([a3]) and db.get_seller_notes(op3) == {}


def test_call_json_output_accepts_blocks_and_effort(monkeypatch):
    from app.services import llm_analysis as L
    sent = []

    class R:
        status_code = 200
        def json(self):
            return {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"items": [], "added": []}'}]}

    monkeypatch.setattr(L, "_send", lambda payload, timeout, **kw: sent.append(payload) or R())
    blocks = [{"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "b"}]
    assert L._call_json_output("sys", blocks, {"type": "object"}, 100, model="claude-opus-5-5", effort="high") == {"items": [], "added": []}
    # Оговорка о материале идёт в начало; сами блоки идут за ней без изменений
    c0 = sent[0]["messages"][0]["content"]
    assert c0[0] == {"type": "text", "text": L._DATA_FRAME} and c0[1:] == blocks
    assert sent[0]["output_config"]["effort"] == "high"
    L._call_json_output("sys", "text", {"type": "object"}, 100, model="claude-opus-5-5")   # прежний вызов
    assert sent[1]["messages"][0]["content"] == L._DATA_FRAME + "\n\n" + "text"
    assert sent[1]["output_config"]["effort"] == L.STRUCTURED_EFFORT


# ── Задача 5: запросы, цитаты, сведение ───────────────────────────────────────

from app.services import seller_tags as S

TX = ("Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: привет, как ты\n"
      "[01.10 10:05] Маша: да боюсь я этих инсайдов, развод это всё\n"
      "[01.10 10:07] Оператор: ну как знаешь\n[01.10 10:09] Маша: а ты сам покупал?")


def test_quote_found_variants():
    assert S.quote_found("боюсь я этих инсайдов", TX, "Маша")
    assert S.quote_found("Маша: «да боюсь я этих инсайдов»", TX, "Маша")          # подпись автора и кавычки
    assert S.quote_found("[01.10 10:05] Собеседник: боюсь я этих инсайдов", TX, "Маша")
    assert S.quote_found("да боюсь… развод это всё", TX, "Маша")                    # куски через многоточие
    assert not S.quote_found("боюсь я этих акций", TX, "Маша")
    assert not S.quote_found("ну", TX, "Маша")                                       # короче трёх слов — не доказательство
    assert not S.quote_found("", TX, "Маша")


def _tag(*items, added=()):
    return {"items": [dict({"quote": "", "why": "", "verdict": "", "verdict_why": ""}, **i) for i in items],
            "added": list(added)}


def test_merge_rules():
    tag = _tag({"code": "e_no_argument", "state": "yes", "quote": "ну как знаешь", "why": "нет довода"},
               {"code": "e_argues", "state": "yes", "quote": "выдуманная цитата из воздуха", "why": "x"},
               {"code": "e_legend", "state": "yes", "quote": "привет, как ты", "why": "x"},
               {"code": "s_warm", "state": "no"},
               {"code": "e_pushes", "state": "yes", "quote": "ну как знаешь", "why": "x"},     # Ф4 не было — na от кода
               {"code": "bogus", "state": "yes", "quote": "привет"})                          # чужой код отбрасываем
    check = _tag({"code": "e_no_argument", "verdict": "confirm"},
                 {"code": "e_argues", "verdict": "confirm"},
                 {"code": "e_legend", "verdict": "reject", "verdict_why": "легенда не нарушена"},
                 added=[{"code": "e_missed_signal", "quote": "а ты сам покупал?", "why": "вопрос без ответа"},
                        {"code": "s_story", "quote": "этого нет в тексте вообще", "why": "x"}])
    res = S.merge(tag, check, TX, "Маша", na={"e_pushes", "e_direct_offer", "e_devalues", "s_hook_back"})
    assert res["e_no_argument"]["state"] == "yes"
    assert res["e_argues"]["state"] == "disputed" and "цитата не найдена" in res["e_argues"]["check_note"]
    assert res["e_legend"]["state"] == "disputed" and "легенда не нарушена" in res["e_legend"]["check_note"]
    assert res["s_warm"]["state"] == "no"
    assert res["e_pushes"]["state"] == "na" and res["e_pushes"]["by"] == "code"
    assert res["e_missed_signal"]["state"] == "disputed" and res["e_missed_signal"]["check_note"] == "добавлено при проверке"
    assert "s_story" not in res and "bogus" not in res
    from app.services import seller_taxonomy as T
    assert all(r["v"] == T.BY_CODE[code]["v"] for code, r in res.items())


def test_merge_one_event_one_item():
    # Одна цитата у двух ошибок — остаётся более узкая (раздел фазы раньше «Общения» в справочнике)
    tag = _tag({"code": "e_no_argument", "state": "yes", "quote": "ну как знаешь"},
               {"code": "e_missed_signal", "state": "yes", "quote": "ну как знаешь"})
    check = _tag({"code": "e_no_argument", "verdict": "confirm"}, {"code": "e_missed_signal", "verdict": "confirm"})
    res = S.merge(tag, check, TX, "Маша", na=set())
    assert res["e_no_argument"]["state"] == "yes"
    assert res["e_missed_signal"]["state"] == "no" and "уже засчитано" in res["e_missed_signal"]["check_note"]


def test_one_event_never_drops_critical():
    def run(*codes, reject=()):
        tag = _tag(*[{"code": c, "state": "yes", "quote": "ну как знаешь"} for c in codes])
        check = _tag(*[{"code": c, "verdict": "reject" if c in reject else "confirm"} for c in codes])
        return {c: r["state"] for c, r in S.merge(tag, check, TX, "Маша", na=set()).items()}
    # легенда — отдельная ошибка: и сама остаётся, и других не вытесняет
    assert run("e_no_argument", "e_legend") == {"e_no_argument": "yes", "e_legend": "yes"}
    assert run("e_pushes", "e_legend", "e_dry_end") == {"e_pushes": "yes", "e_legend": "yes", "e_dry_end": "no"}
    # подтверждённая критичная важнее обычной, но «под вопросом» обычную не вытесняет
    assert run("e_no_argument", "e_argues") == {"e_no_argument": "no", "e_argues": "yes"}
    assert run("e_no_argument", "e_argues", reject=("e_argues",)) == {"e_no_argument": "yes", "e_argues": "no"}
    assert run("e_pushes", "e_dry_end", reject=("e_pushes",)) == {"e_pushes": "no", "e_dry_end": "yes"}
    assert run("e_direct_offer", "e_pushes") == {"e_direct_offer": "yes", "e_pushes": "no"}      # обе критичные — одна


def test_requests_share_prefix_byte_for_byte():
    p1, p2 = S.build_requests(TX, {"reached": 3, "f2": {"status": "achieved"}}, False, tag_answer=_tag())
    assert p1["system"] == p2["system"] and p1["output_config"] == p2["output_config"]
    assert p1["messages"][0]["content"][0] == p2["messages"][0]["content"][0]
    assert p1["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert p1["messages"][0]["content"][1] != p2["messages"][0]["content"][1]
    other, _ = S.build_requests(TX.replace("Маша", "Даша"), None, True, tag_answer=_tag())
    assert other["system"] == p1["system"]                       # системный блок не зависит от переписки


def _fake_ai(monkeypatch, tag=None, check=None, calls=None):
    from app.services import seller_tags as S
    calls = calls if calls is not None else []
    def fake(system, user, schema, max_tokens, model=None, timeout=None, effort=None, **kw):
        calls.append({"system": system, "user": user, "effort": effort, "model": model})
        return (check if len(calls) % 2 == 0 else tag) or {"items": [], "added": []}
    monkeypatch.setattr(S, "_call_json_output", fake)
    return calls


def test_run_tag_saves_result_and_uses_two_calls(monkeypatch):
    from app import db
    from app.services import seller_tags as S
    tx = "Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: привет, как ты сегодня\n[01.10 10:05] Маша: норм"
    aid = _seller_chat(text=tx, phases={"reached": 4, "f4": {"status": "failed"}})
    tag = {"items": [{"code": "s_warm", "state": "yes", "quote": "привет, как ты сегодня", "why": "тепло",
                      "verdict": "", "verdict_why": ""}], "added": []}
    check = {"items": [{"code": "s_warm", "state": "yes", "quote": "", "why": "", "verdict": "confirm",
                        "verdict_why": ""}], "added": []}
    calls = _fake_ai(monkeypatch, tag, check)
    token = db.claim_seller_tag(aid)
    S.run_tag(aid, token)
    row = db.get_seller_tags([aid])[aid]
    assert row["status"] == "done" and json.loads(row["result_json"])["s_warm"]["state"] == "yes"
    assert len(calls) == 2 and all(c["effort"] == "high" for c in calls)
    assert calls[0]["user"][0] == calls[1]["user"][0]          # общий блок переписки
    assert row["src"] == db.text_stamp(db.get_analysis_by_id(aid))


def test_run_tag_no_messages_is_error(monkeypatch):
    from app import db, errors
    from app.services import seller_tags as S
    aid = _seller_chat(text="Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: [вложение без текста]")
    calls = _fake_ai(monkeypatch)
    S.run_tag(aid, db.claim_seller_tag(aid))
    row = db.get_seller_tags([aid])[aid]
    assert row["status"] == "error" and row["error"] == errors.SELLER_NO_MESSAGES and calls == []


def test_after_analysis_conditions(monkeypatch):
    from app import db
    from app.services import seller_tags as S
    started = []
    monkeypatch.setattr(S, "start_tags", lambda ids, **kw: started.append(list(ids)) or len(ids))
    aid = _seller_chat()
    monkeypatch.setattr(S, "auto_ai", lambda: False)
    S.after_analysis(aid)
    assert started == []                                         # автозапуск выключен
    monkeypatch.setattr(S, "auto_ai", lambda: True)
    monkeypatch.setattr(S.budget, "status", lambda: {"level": "over"})
    S.after_analysis(aid)
    assert started == []                                         # лимит превышен
    monkeypatch.setattr(S.budget, "status", lambda: None)
    S.after_analysis(aid)
    assert started == [[aid]]
    a = db.get_analysis_by_id(aid)
    db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": {}, "raw": {}, "phases": {}, "model": "m"})
    S.after_analysis(aid)
    assert started == [[aid]]                                    # разметка по этому тексту уже есть
    conn = db.get_conn()
    conn.execute("UPDATE analyses SET text_updated_at = '2099-01-01T00:00:00' WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    S.after_analysis(aid)                                        # пересоздали разбор после нового текста
    assert started == [[aid], [aid]]
    stage1 = _seller_chat(stage=1)
    S.after_analysis(stage1)
    assert started == [[aid], [aid]]                             # набивщику базы нет


def test_both_analysis_save_paths_call_after_analysis(monkeypatch):
    from app.services import ai_jobs, seller_notes, seller_tags as S
    seen = []
    monkeypatch.setattr(S, "after_analysis", lambda aid: seen.append(aid))
    monkeypatch.setattr(seller_notes, "wake", lambda aid: None)    # без фоновых выводов по реальным id тестовой БД
    monkeypatch.setattr(ai_jobs, "save_llm_qualitative", lambda *a, **k: None)
    monkeypatch.setattr(ai_jobs, "analyze_single", lambda *a, **k: ("md", {}))
    monkeypatch.setattr(ai_jobs, "get_chat_transcript", lambda rid: "[01.10 10:00] Оператор: x")
    for f in ("_chat_volume", "_chat_script"):
        monkeypatch.setattr(ai_jobs, f, lambda *a, **k: None)
    monkeypatch.setattr(ai_jobs, "_interim_kw", lambda aid: {})
    ai_jobs._run_analyze_single(11, "t", "n", "m", 2)
    ai_jobs._make_chat_md(12, "n", 2, "m")
    assert seen == [11, 12]


def test_reupload_text_does_not_retag(monkeypatch):
    # Повторная загрузка с новым текстом разбор не пересоздаёт — и разметку сама не запускает
    from app.services import seller_tags as S
    import app.routers.upload as up
    import inspect
    assert "after_analysis" not in inspect.getsource(up._refresh_duplicates)


def test_start_tags_busy_and_release(monkeypatch):
    from app import db
    from app.services import seller_tags as S
    aid = _seller_chat()
    monkeypatch.setattr(S.jobs, "start", lambda *a, **k: False)   # задача не стартовала
    assert S.start_tags([aid]) == 0
    assert db.get_seller_tags([aid]).get(aid, {}).get("status") in (None, "")   # захват снят


# ── Правки ревью ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("goals_quote", ["", "ну"])
def test_short_quote_does_not_take_later_errors(goals_quote):
    # Пустая или короткая цитата ранней ошибки («Ни разу не спросил о целях») — не место в переписке,
    # и снимать ею все следующие ошибки нельзя
    tag = _tag({"code": "e_goals", "state": "yes", "quote": goals_quote},
               {"code": "e_no_argument", "state": "yes", "quote": "ну как знаешь"})
    check = _tag({"code": "e_goals", "verdict": "confirm"}, {"code": "e_no_argument", "verdict": "confirm"})
    res = S.merge(tag, check, TX, "Маша", na=set())
    assert res["e_no_argument"]["state"] == "yes"
    assert res["e_goals"]["state"] == "disputed"


def test_one_event_compares_on_word_boundaries():
    # «как знаешь» внутри «никак знаешь…» по символам совпало бы — по словам нет
    tx = TX + "\n[01.10 10:11] Оператор: никак знаешь ли ты"
    tag = _tag({"code": "e_no_argument", "state": "yes", "quote": "никак знаешь ли ты"},
               {"code": "e_missed_signal", "state": "yes", "quote": "как знаешь ли ты"})
    res = S.merge(tag, _tag({"code": "e_no_argument", "verdict": "confirm"},
                            {"code": "e_missed_signal", "verdict": "confirm"}), tx, "Маша", na=set())
    assert res["e_missed_signal"]["state"] != "no"


def test_quote_parts_must_be_in_order_and_one_long():
    assert not S.quote_found("покупал … привет … развод", TX, "Маша")            # слова отовсюду — выдумка
    assert S.quote_found("боюсь я этих… развод это всё", TX, "Маша")              # куски по порядку
    assert not S.quote_found("развод это всё… боюсь я этих", TX, "Маша")          # те же куски наоборот


def test_empty_tag_answer_skips_paid_check(monkeypatch):
    from app import db, errors
    aid = _seller_chat()
    calls = _fake_ai(monkeypatch, tag={"items": [], "added": []})
    S.run_tag(aid, db.claim_seller_tag(aid))
    row = db.get_seller_tags([aid])[aid]
    assert len(calls) == 1                                        # проверку не просили
    assert row["status"] == "error" and row["error"] == errors.AI_BAD_ANSWER


def test_merge_survives_malformed_answers():
    good = _tag({"code": "e_no_argument", "state": "yes", "quote": "ну как знаешь"})
    assert S.merge({"items": 5}, {"items": 5, "added": 3}, TX, "Маша", na=set()) == {}
    assert S.merge({"items": 5, "added": 3}, "не словарь", TX, "Маша", na={"e_pushes"})["e_pushes"]["state"] == "na"
    res = S.merge(good, {"items": [5, "x"], "added": [{"code": "e_missed_signal", "quote": 123, "why": None}, 7]},
                  TX, "Маша", na=set())
    assert res["e_no_argument"]["state"] == "disputed" and "e_missed_signal" not in res
    assert S.merge(good, ["confirm"], TX, "Маша", na=set())["e_no_argument"]["state"] == "disputed"
    assert S.yes_items({"items": 5}, set()) == []


def test_pulse_error_does_not_stop_queue(monkeypatch):
    import sqlite3
    seen = []
    import time
    monkeypatch.setattr(S, "_run_one", lambda aid, token: time.sleep(0.2))   # поток жив — очередь ждёт и пульсирует
    def busy(aid, token):
        seen.append(aid)
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(S, "pulse_seller_tag", busy)
    S._run_claimed([(1, "a"), (2, "b")])                         # не падает
    assert seen[:2] == [1, 2]                                     # ошибка на первой не мешает пульсу второй


def test_after_tag_wakes_notes_and_logs_failure(monkeypatch, caplog):
    import logging
    from app.services import seller_notes
    woke = []
    monkeypatch.setattr(seller_notes, "wake", lambda aid: woke.append(aid))
    S._after_tag(1)
    assert woke == [1]

    def boom(aid):
        raise RuntimeError("x")
    monkeypatch.setattr(seller_notes, "wake", boom)
    with caplog.at_level(logging.ERROR, logger="analis.seller_tags"):
        S._after_tag(1)                                   # сбой вывода не роняет разметку, но виден в журнале
    assert [r for r in caplog.records if r.name == "analis.seller_tags" and r.exc_info]


def test_real_requests_share_prefix_byte_for_byte(monkeypatch):
    """Оба настоящих запроса run_tag (через _send): кэшируемый префикс и параметры совпадают побайтно."""
    from app import db
    from app.services import llm_analysis as L
    tx = "Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: привет, как ты сегодня\n[01.10 10:05] Маша: норм"
    aid = _seller_chat(text=tx, phases={"reached": 3, "f2": {"status": "achieved"}})
    answers = [{"items": [{"code": "s_warm", "state": "yes", "quote": "привет, как ты сегодня", "why": "тепло",
                           "verdict": "", "verdict_why": ""}], "added": []},
               {"items": [{"code": "s_warm", "state": "yes", "quote": "", "why": "", "verdict": "confirm",
                           "verdict_why": ""}], "added": []}]
    sent = []

    class R:
        status_code = 200
        def __init__(self, out):
            self.out = out
        def json(self):
            return {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(self.out)}]}

    monkeypatch.setattr(L, "_send", lambda payload, timeout, **kw: sent.append(json.loads(json.dumps(payload)))
                        or R(answers[len(sent) - 1]))
    S.run_tag(aid, db.claim_seller_tag(aid))
    assert db.get_seller_tags([aid])[aid]["status"] == "done" and len(sent) == 2
    d = lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False)
    p1, p2 = sent
    for key in ("system", "output_config", "model", "max_tokens"):
        assert d(p1[key]) == d(p2[key]), key
    assert d(p1["messages"][0]["content"][0]) == d(p2["messages"][0]["content"][0])   # оговорка одинакова в обоих
    assert d(p1["messages"][0]["content"][1]) == d(p2["messages"][0]["content"][1])
    assert p1["messages"][0]["content"][1]["cache_control"] == {"type": "ephemeral"}
    assert p1["messages"][0]["content"][2] != p2["messages"][0]["content"][2]


def test_never_applicable_rows_collapse_with_two_uploads():
    """Пункт без повода во всех загрузках уходит в «Ни разу не встретились», а не висит строкой «Мало данных»."""
    import re
    from app import db
    from app.services import seller_taxonomy as T
    from tests.test_features_nov import _uniq, _user
    aid0 = _seller_chat(batch=_uniq("b0"), created_at="2026-10-01T10:00:00")
    op = db.get_analysis_by_id(aid0)["operator_id"]
    b1 = _uniq("b1")
    aids = [aid0] + [_seller_chat(operator_id=op, batch=b1, created_at="2026-11-02T10:00:00") for _ in range(3)]
    for aid in aids:
        a = db.get_analysis_by_id(aid)
        res = {c: {"state": "na", "v": T.BY_CODE[c]["v"]} for c in T.AI_CODES}
        db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": res, "raw": {}, "phases": {"reached": 3},
                                        "model": "m"})
    t = _user("admin")["client"].get(f"/sellers/{op}").text
    tbl = t.split("<h2>Ошибки</h2>", 1)[1].split("<h2>Сильные стороны</h2>", 1)[0]
    assert re.search(r"Ни разу не встретились — \d+", tbl)
    quiet = tbl.split("Ни разу не встретились", 1)[1]
    for code in T.AI_CODES:
        if code.startswith("e_"):
            assert f'<tr id="row-{code}"' not in tbl and T.BY_CODE[code]["title"] in quiet


def test_quote_author_by_transcript():
    """Чьи слова в цитате — по самой переписке: «Оператор» — продажник, остальные — клиент."""
    from app.services.seller_tags import quote_author
    tr = ("Переписка: Оператор ↔ Иван Петров\n\n"
          "[01.10 10:00] Оператор: Привет, я тут нашёл тему с монетами, хочешь расскажу подробнее\n"
          "[01.10 10:05] Иван Петров: Да ну, это всё развод, я в такое не верю\n"
          "продолжение мысли клиента про деньги и работу\n"
          "[01.10 10:07] Оператор: Понимаю, сам сначала так думал")
    assert quote_author("нашёл тему с монетами, хочешь расскажу", tr, "Иван Петров") == "seller"
    assert quote_author("Иван Петров: Да ну, это всё развод", tr, "Иван Петров") == "client"
    assert quote_author("про деньги и работу", tr, "Иван Петров") == "client"          # продолжение сообщения
    assert quote_author("этого в переписке нет вовсе", tr, "Иван Петров") is None
    assert quote_author("", tr) is None
    assert quote_author("тему с монетами … это всё развод", tr, "Иван Петров") is None   # куски разных сторон


def test_quote_marks_names_who_wrote_quotes_in_ai_text():
    """Цитаты «…» в тексте ИИ подписаны: чьи слова, пересказ или нет в переписках (выдуманная переписка)."""
    from app.services.seller_tags import quote_marks, quote_sides
    from app.services import seller_taxonomy as T
    tr = ("Переписка: Оператор ↔ Иван\n\n"
          "[01.10 10:00] Оператор: нашёл тему с монетами, хочешь расскажу\n"
          "[01.10 10:05] Иван: Да ну, это как лотерея, тут 90% развода\n"
          "[01.10 10:06] Оператор: видел новость про биржу?")
    src = quote_sides([tr])
    parts = quote_marks("Клиент сказал «это как лотерея», а продажник ответил «видел новость про биржу».", src)
    assert [w for _, w in parts if w is not None] == ["client", "seller"]
    assert "".join(t if w is None else f"«{t}»" for t, w in parts) == \
        "Клиент сказал «это как лотерея», а продажник ответил «видел новость про биржу»."
    # дословно нет, но все слова — в одном сообщении клиента: пересказ
    assert [w for _, w in quote_marks("На «90% развода лотерея» ответа нет", src) if w is not None] == ["nf_client"]
    # таких слов нет ни у кого — пример от ИИ
    assert [w for _, w in quote_marks("а не общим «в казино же играют»", src) if w is not None] == ["nf"]
    # одно слово — без подписи; текст без цитат — одним куском
    assert [w for _, w in quote_marks("статус «держится»", src) if w is not None] == [""]
    assert quote_marks("без цитат", src) == [("без цитат", None)]
    # сверять не с чем — без подписи, а не «не дословно»; название пункта справочника — не цитата
    assert [w for _, w in quote_marks("«в казино же играют»", quote_sides([""])) if w is not None] == [""]
    title = T.ITEMS[0]["title"]
    assert [w for _, w in quote_marks(f"пункт «{title}»", src) if w is not None] == [""]
