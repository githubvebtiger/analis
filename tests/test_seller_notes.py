"""Вывод ИИ по загрузке продажника: когда писать, один раз, коды — только из справочника."""
import json
import threading

from tests.test_seller_tags import _seller_chat


def _done_tag(db, aid, phases=None, quotes=None, **states):
    """Готовая разметка. phases — как в разборе переписки (у _seller_chat по умолчанию {"reached": 3}),
    иначе состояние будет «разбор пересоздан после разметки», а не «размечено». quotes — {код: цитата}."""
    from app.services import seller_taxonomy as T
    a = db.get_analysis_by_id(aid)
    res = {c: dict({"state": s, "v": T.BY_CODE[c]["v"]}, **({"quote": quotes[c]} if c in (quotes or {}) else {}))
           for c, s in states.items()}
    db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": res,
                                   "raw": {}, "phases": phases or {"reached": 3}, "model": "m"})


def _sync_jobs(monkeypatch, N):
    monkeypatch.setattr(N.jobs, "start", lambda key, fn, *a, **k: fn(*a, **k) or True)


def test_waits_for_running_then_writes_once(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda payload: calls.append(payload) or
                        {"summary": "Стало лучше.", "work_on": [{"code": "e_goals", "text": "спрашивать о целях"},
                                                                {"code": "bogus", "text": "x"}], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    batch = "nb_" + str(id(object()))
    a1, a2 = _seller_chat(batch=batch), None
    op = db.get_analysis_by_id(a1)["operator_id"]
    from app.db import save_analysis, save_chat, save_llm_qualitative
    chat = save_chat(op, "Вася", "v.pdf", 2, 2, {"transcript": "Переписка: Оператор ↔ Вася\n\n[02.10 10:00] Оператор: привет"})
    a2 = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=2, batch_id=batch)
    save_llm_qualitative(a2, "md", "m", data={"phases": {"reached": 2}})
    _done_tag(db, a1, e_goals="yes")
    db.claim_seller_tag(a2)                                  # вторая ещё размечается — ждём
    N.maybe_start(op, batch)
    assert calls == []
    _done_tag(db, a2, phases={"reached": 2}, e_goals="no")
    N.maybe_start(op, batch)
    N.maybe_start(op, batch)                                 # второй вызов — вывод уже есть
    assert len(calls) == 1
    note = db.get_seller_notes(op)[batch]
    res = json.loads(note["result_json"])
    assert note["status"] == "done" and [w["code"] for w in res["work_on"]] == ["e_goals"]


def test_failed_analysis_does_not_block(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    batch = "nf_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    from app.db import save_analysis, save_chat, save_llm_status
    chat = save_chat(op, "Петя", "p.pdf", 2, 2, {"transcript": "x"})
    a2 = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=2, batch_id=batch)
    save_llm_status(a2, "error", "сбой")                     # разбор упал — разметки нет и не будет
    _done_tag(db, a1, s_warm="yes")
    N.maybe_start(op, batch)
    assert len(calls) == 1 and "1 переписка не размечена" in calls[0]["messages"][0]["content"]


def test_budget_over_no_note(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    monkeypatch.setattr(N.budget, "status", lambda: {"level": "over"})
    monkeypatch.setattr(N, "_ask_note", lambda p: (_ for _ in ()).throw(AssertionError("не должен звать ИИ")))
    batch = "no_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    _done_tag(db, a1, s_warm="yes")
    assert N.maybe_start(db.get_analysis_by_id(a1)["operator_id"], batch) == "budget"


def test_note_claim_is_atomic_between_threads(monkeypatch):
    """Два процесса одновременно — вывод пишется один раз (проверка и захват в одной транзакции)."""
    from app import db
    batch = "nt_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    got, bar = [], threading.Barrier(2)

    def go():
        bar.wait()
        got.append(db.claim_seller_note(op, batch, only_if_absent=True))
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(1 for t in got if t) == 1
    tok = next(t for t in got if t)
    db.save_seller_note(op, batch, tok, "src", None, {"summary": "x", "work_on": [], "praise": []}, "m")
    assert db.claim_seller_note(op, batch, only_if_absent=True) is None        # уже есть — второй раз не платим


def test_dead_running_note_is_reclaimed(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    batch = "nd_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    _done_tag(db, a1, s_warm="yes")
    assert db.claim_seller_note(op, batch)
    assert N.maybe_start(op, batch) == "busy"                                  # живая запись — не трогаем
    monkeypatch.setattr("app.db.sellers._seller_dead", lambda owner, pulse: True)       # процесс умер во время записи
    assert N.maybe_start(op, batch) == "started" and len(calls) == 1
    assert db.get_seller_notes(op)[batch]["status"] == "done"


def test_wake_starts_next_upload(monkeypatch):
    """Разметка прошлой загрузки закончилась — вывод по следующей, ждавшей её, тоже пишется."""
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")       # автоматический ИИ включён
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    _sync_jobs(monkeypatch, N)
    b1, b2 = "nw1_" + str(id(object())), "nw2_" + str(id(object()))
    a1 = _seller_chat(batch=b1, created_at="2026-10-01T10:00:00")
    op = db.get_analysis_by_id(a1)["operator_id"]
    a2 = _seller_chat(batch=b2, operator_id=op, created_at="2026-11-01T10:00:00")
    _done_tag(db, a2, s_warm="yes")
    db.claim_seller_tag(a1)                                  # прошлая загрузка ещё размечается
    assert N.maybe_start(op, b2) == "waiting"
    _done_tag(db, a1, s_warm="no")
    N.wake(a1)
    assert {n for n, d in db.get_seller_notes(op).items() if d["status"] == "done"} == {b1, b2}


def test_executors_wake_note_on_success_and_error(monkeypatch):
    """Разбор и исход в конце (и при ошибке) будят вывод; возвращаемое значение разбора прежнее."""
    from app.services import ai_jobs, outcomes, seller_notes as N
    woke = []
    monkeypatch.setattr(N, "wake", lambda aid: woke.append(aid))
    monkeypatch.setattr(ai_jobs, "save_llm_status", lambda *a, **k: None)
    monkeypatch.setattr(ai_jobs, "_run_analyze_single", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    ai_jobs._gen_single_worker(21, "t", "n", "m", 2)
    monkeypatch.setattr(ai_jobs, "get_chat_transcript", lambda rid: "")
    assert ai_jobs._make_chat_md(22, "n", 2, "m") == ""
    monkeypatch.setattr(outcomes, "run_outcome", lambda aid, token: (_ for _ in ()).throw(RuntimeError("x")))
    outcomes._run_claimed([(23, "t")])
    monkeypatch.setattr(outcomes, "claim_outcome_running", lambda aid, **k: "t")
    outcomes._run_lazy([24])
    assert woke == [21, 22, 23, 24]


def _note_stubs(monkeypatch, N):
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    return calls


def test_no_note_until_half_of_upload_is_tagged(monkeypatch):
    """Без кнопки вывод не пишется, пока размечено меньше половины переписок загрузки; кнопкой — пишется."""
    from app import db
    from app.services import seller_notes as N
    calls = _note_stubs(monkeypatch, N)
    batch = "nh_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    ids = [a1] + [_seller_chat(batch=batch, operator_id=op) for _ in range(3)]
    _done_tag(db, ids[0], s_warm="yes")
    assert N.maybe_start(op, batch) == "nothing" and calls == []          # 1 из 4
    _done_tag(db, ids[1], s_warm="no")
    assert N.maybe_start(op, batch) == "started" and len(calls) == 1      # 2 из 4
    batch2 = "nh2_" + str(id(object()))
    b1 = _seller_chat(batch=batch2, operator_id=op)
    [_seller_chat(batch=batch2, operator_id=op) for _ in range(3)]
    _done_tag(db, b1, s_warm="yes")
    assert N.maybe_start(op, batch2) == "nothing"
    assert N.maybe_start(op, batch2, force=True) == "started" and len(calls) == 2


def test_ask_note_retries_only_unsent(monkeypatch):
    from app.services import seller_notes as N
    got = {}
    monkeypatch.setattr(N, "_call_json_output", lambda *a, **k: got.update(k) or {})
    N._ask_note({"system": "s", "messages": [{"role": "user", "content": "c"}]})
    assert got.get("retry_unsent_only") is True and got.get("effort") == "medium"


def test_jobs_start_exception_fails_note(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    monkeypatch.setattr(N.budget, "status", lambda: None)
    monkeypatch.setattr(N.jobs, "start", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("нет потоков")))
    batch = "ns_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    _done_tag(db, a1, s_warm="yes")
    assert N.maybe_start(op, batch) == "busy"
    note = db.get_seller_notes(op)[batch]
    assert note["status"] == "error" and note["error"] == N.errors.AI_INTERNAL


def _solo_chat(db, op):
    """Переписка этапа 2 без batch_id (старые загрузки) — на странице это загрузка solo<id>."""
    from app.db import save_analysis, save_chat, save_llm_qualitative
    chat = save_chat(op, "Соло", "solo.pdf", 2, 2, {"transcript": "Переписка: Оператор ↔ Соло\n\n[01.10 10:00] Оператор: привет"})
    from app.db import get_conn
    aid = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=2, batch_id=None)
    save_llm_qualitative(aid, "md", "m", data={"phases": {"reached": 3}})
    conn = get_conn()                       # save_analysis теперь ставит 'solo' || id — старые строки без него
    conn.execute("UPDATE analyses SET batch_id = NULL WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    assert not db.get_analysis_by_id(aid).get("batch_id")
    return aid


def test_wake_and_delete_for_chat_without_batch(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    a0 = _seller_chat()
    op = db.get_analysis_by_id(a0)["operator_id"]
    aid = _solo_chat(db, op)
    started = []
    monkeypatch.setattr(N, "maybe_start", lambda o, b, force=False: started.append((o, b)) or "nothing")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    N.wake(aid)
    assert (op, f"solo{aid}") in started
    tok = db.claim_seller_note(op, f"solo{aid}")
    db.save_seller_note(op, f"solo{aid}", tok, "src", None, {"summary": "x", "work_on": [], "praise": []}, "m")
    keep = db.get_analysis_by_id(a0)["batch_id"]
    tok2 = db.claim_seller_note(op, keep)
    db.save_seller_note(op, keep, tok2, "src", None, {"summary": "y", "work_on": [], "praise": []}, "m")
    assert db.delete_analysis(aid)
    notes = db.get_seller_notes(op)
    assert f"solo{aid}" not in notes and keep in notes                 # вывод соседней загрузки цел
    new_solo = _seller_chat(operator_id=op)                             # новая одиночная: batch_id = solo<id>
    conn = db.get_conn()
    conn.execute("UPDATE analyses SET batch_id = ? WHERE id = ?", (f"solo{new_solo}", new_solo))
    conn.commit()
    conn.close()
    tok3 = db.claim_seller_note(op, f"solo{new_solo}")
    db.save_seller_note(op, f"solo{new_solo}", tok3, "src", None, {"summary": "z", "work_on": [], "praise": []}, "m")
    assert db.delete_analysis(new_solo) and f"solo{new_solo}" not in db.get_seller_notes(op)


def test_wake_skips_stage1(monkeypatch):
    from app.services import seller_notes as N
    aid = _seller_chat(stage=1)
    started = []
    monkeypatch.setattr(N, "maybe_start", lambda *a, **k: started.append(a))
    N.wake(aid)
    assert started == []


def test_payload_status_uses_whole_series_and_quotes_only_with_status(monkeypatch):
    """Вход — вся история: доли по загрузкам, начало, недавно и статус, как на странице; цитаты — только у пунктов со статусом."""
    from app import db
    from app.services import seller_base as B, seller_notes as N
    b0 = "np_" + str(id(object()))
    first = _seller_chat(batch=b0 + "1", created_at="2026-09-01T10:00:00")
    op = db.get_analysis_by_id(first)["operator_id"]
    for k, day in ((1, "09-01"), (2, "10-01"), (3, "11-01")):
        for n in range(3):
            aid = first if (k, n) == (1, 0) else _seller_chat(batch=f"{b0}{k}", operator_id=op,
                                                                created_at=f"2026-{day}T10:0{n}:00")
            st = {"e_goals": "yes", "s_warm": "yes" if (k, n) == (3, 0) else "na"}
            _done_tag(db, aid, quotes={"e_goals": f"цель{k}{n}", "s_warm": "тепло"}, **st)
    ups = B._uploads(B._load(op))
    assert [u["batch_id"] for u in ups] == [f"{b0}1", f"{b0}2", f"{b0}3"]

    def row(content, code):
        return next(x for x in content.split("\n") if x.startswith(f"- {code} "))
    last = N._payload(ups, 2)["messages"][0]["content"]
    assert "Повторяется с самого начала" in row(last, "e_goals")
    assert "по загрузкам 3/3, 3/3, 3/3" in row(last, "e_goals")
    assert "было (загрузки 1–2) 6 из 6" in row(last, "e_goals") and "стало (загрузка 3) 3 из 3" in row(last, "e_goals")
    assert "Всего загрузок: 3" in last and "в первой загрузке" in last
    with_prev = N._payload(ups, 2, ["e_goals", "нет_такого"])["messages"][0]["content"]
    assert "советовали поработать над: e_goals" in with_prev and "нет_такого" not in with_prev
    assert "цитаты: цель30 | цель31" in row(last, "e_goals")
    assert "Мало данных" in row(last, "s_warm") and "цитаты" not in row(last, "s_warm")
    first_up = N._payload(ups, 0)["messages"][0]["content"]
    assert "статус" not in row(first_up, "e_goals") and "цитаты" not in first_up


def test_clean_drops_repeated_codes():
    from app.services import seller_notes as N
    out = N._clean({"summary": "Итог.", "work_on": [{"code": "e_goals", "text": "a"}, {"code": "e_goals", "text": "b"},
                                                     {"code": "s_warm", "text": "c"}],
                    "praise": [{"code": "s_warm", "text": "d"}, {"code": "s_warm", "text": "e"}]})
    assert [(p["code"], p["text"]) for p in out["work_on"]] == [("e_goals", "a"), ("s_warm", "c")]
    assert [(p["code"], p["text"]) for p in out["praise"]] == [("s_warm", "d")]


def test_clean_checks_against_computed_statuses():
    """«Поработать» над исправленным и похвала за ухудшение — отбрасываются (сверка со статусами кода)."""
    from app.services import seller_notes as N
    st = {"e_goals": {"code": "holds", "tone": "win"}, "e_pushes": {"code": "worse", "tone": "lose"},
          "s_warm": {"code": "dropped", "tone": "lose"}, "s_story": {"code": "holds", "tone": "win"}}
    out = N._clean({"summary": "Итог.", "work_on": [{"code": "e_goals", "text": "a"}, {"code": "e_pushes", "text": "b"}],
                    "praise": [{"code": "s_warm", "text": "c"}, {"code": "s_story", "text": "d"}]}, st)
    assert [p["code"] for p in out["work_on"]] == ["e_pushes"]
    assert [p["code"] for p in out["praise"]] == ["s_story"]


def test_make_chat_md_success_wakes_note(monkeypatch):
    from app.services import ai_jobs, seller_notes as N
    woke, saved = [], []
    monkeypatch.setattr(N, "wake", lambda aid: woke.append(aid))
    monkeypatch.setattr(ai_jobs, "get_chat_transcript", lambda rid: "текст")
    monkeypatch.setattr(ai_jobs, "analyze_single", lambda *a, **k: ("готовый md", {"phases": {}}))
    monkeypatch.setattr(ai_jobs, "_chat_volume", lambda rid: None)
    monkeypatch.setattr(ai_jobs, "_chat_script", lambda stage, t: None)
    monkeypatch.setattr(ai_jobs, "_interim_kw", lambda rid: {})
    monkeypatch.setattr(ai_jobs, "_save_chat_analysis", lambda *a: saved.append(a))
    assert ai_jobs._make_chat_md(31, "n", 2, "m") == "готовый md"
    assert woke == [31] and saved and saved[0][0] == 31


def test_wake_exception_does_not_break_executors(monkeypatch):
    """Сбой внутри seller_notes.wake не ломает исполнителей: они отрабатывают, значения прежние."""
    from app.services import ai_jobs, outcomes, seller_notes as N
    woke = []

    def boom(aid):
        woke.append(aid)
        raise RuntimeError("сбой вывода")
    monkeypatch.setattr(N, "wake", boom)
    statuses, ran = [], []
    monkeypatch.setattr(ai_jobs, "save_llm_status", lambda *a, **k: statuses.append(a))
    monkeypatch.setattr(ai_jobs, "_run_analyze_single", lambda *a, **k: ran.append(a[0]))
    ai_jobs._gen_single_worker(41, "t", "n", "m", 2)
    monkeypatch.setattr(ai_jobs, "get_chat_transcript", lambda rid: "текст")
    monkeypatch.setattr(ai_jobs, "analyze_single", lambda *a, **k: ("md42", {}))
    monkeypatch.setattr(ai_jobs, "_chat_volume", lambda rid: None)
    monkeypatch.setattr(ai_jobs, "_chat_script", lambda stage, t: None)
    monkeypatch.setattr(ai_jobs, "_interim_kw", lambda rid: {})
    monkeypatch.setattr(ai_jobs, "_save_chat_analysis", lambda *a: None)
    assert ai_jobs._make_chat_md(42, "n", 2, "m") == "md42"
    monkeypatch.setattr(ai_jobs, "get_chat_transcript", lambda rid: "")
    assert ai_jobs._make_chat_md(43, "n", 2, "m") == ""
    out = []
    monkeypatch.setattr(outcomes, "run_outcome", lambda aid, token: out.append((aid, token)))
    outcomes._run_claimed([(44, "t1"), (45, "t2")])
    assert ran == [41] and out == [(44, "t1"), (45, "t2")] and woke == [41, 42, 43, 44, 45]
    assert [s[0] for s in statuses] == [43]                       # ошибка только у переписки без текста



def test_wake_respects_auto_ai_switch(monkeypatch):
    """Автоматический ИИ выключен — вывод сам не пишется (только кнопкой)."""
    from app.services import seller_notes as N
    started = []
    monkeypatch.setattr(N, "maybe_start", lambda *a, **k: started.append(a))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    aid = _seller_chat(batch="off_" + str(id(object())))
    N.wake(aid)
    assert started == []
