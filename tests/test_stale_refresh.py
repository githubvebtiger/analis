"""«Обновить устаревшее» (/admin/regen): что устарело, что устареет следом, порядок и защита от лишней оплаты. ИИ — заглушка."""
import json
import time

import pytest

from tests.test_seller_tags import _seller_chat
from tests.test_seller_pages_more import _done_tag
from tests.test_features_nov import _uniq
from tests.conftest import extract_csrf
from tests.test_usage_regen import admin_client  # noqa: F401 — фикстура

DAY = "2026-09-0{}T10:00:00"


def _set(aid, **cols):
    from app.db import get_conn
    conn = get_conn()
    conn.execute(f"UPDATE analyses SET {', '.join(k + ' = ?' for k in cols)} WHERE id = ?", (*cols.values(), aid))
    conn.commit()
    conn.close()


def _q(status="done", scale=4, at="2026-10-01T10:00:00", **kw):
    return json.dumps({"md": "м", "status": status, "created_at": at, "data": {"phases": {"reached": 3}, "scale": scale}, **kw})


def _fresh(batch=None, op=None, day=1, tagged=True, **states):
    """Переписка продажника, где всё актуально: разбор по нынешней шкале, исход вручную, разметка."""
    from app import db
    aid = _seller_chat(operator_id=op, batch=batch, created_at=DAY.format(day))
    _set(aid, llm_qualitative_json=_q(), outcome_user=json.dumps({"outcome": "interested"}))
    if tagged:
        _done_tag(db, aid, **states)
    return aid, db.get_analysis_by_id(aid)["operator_id"]


def _note(op, batch, stale=False):
    from app import db
    from app.services import seller_base as B
    ups = B._uploads(B._load(op))
    j = next(k for k, u in enumerate(ups) if u["batch_id"] == batch)
    tok = db.claim_seller_note(op, batch)
    db.save_seller_note(op, batch, tok, "старое" if stale else B.note_src(ups, j), None, {"summary": "с"}, "m")


def _mine(plan, op, aids):
    """Пункты плана только этого теста (база тестов общая): [(вид, причина, следом)]."""
    out = []
    for p in plan["phases"]:
        for i in p:
            if i.get("aid") in aids or i.get("op_id") == op:
                out.append((i["kind"], i["why"], i["follow"]))
    return out


def test_chat_reasons():
    from app import errors
    from app.services import stale_refresh as R
    why = lambda q, stage=2, text=True, upd=None: R._chat_why(
        {"id": 1, "stage": stage, "llm_qualitative_json": q, "text_updated_at": upd}, text)
    assert why(_q()) is None and why(_q(scale=3), stage=1) is None
    assert why(None)[1] == "разбора ещё нет" and why(None, text=False) is None          # без текста разбирать нечего
    assert why(json.dumps({"status": "error"}))[1] == "разбор не получился"
    assert why(_q(status="error"))[1] == "прошлое обновление не получилось"
    assert why(_q(), upd="2026-10-02T10:00:00")[1] == "текст переписки обновился" and why(_q(), upd="2026-09-02T10:00:00") is None
    assert why(_q(scale=3)) == ("chats", "старая шкала оценок")                            # продажник: нужна строгая
    assert why(_q(scale=None), stage=1) == ("chats_old", "старая шкала оценок")
    empty = lambda at: json.dumps({"status": "error", "error": errors.CHAT_NO_MESSAGES, "status_at": at})
    assert why(json.dumps({"status": "error", "error": errors.CHAT_NO_MESSAGES[:-1], "created_at": "2026-10-01T10:00:00"})) is None
    assert why(empty("2026-10-01T10:00:00")) is None                                       # сообщений нет — повтор не поможет
    assert why(empty("2026-10-01T10:00:00"), upd="2026-10-02T10:00:00")[1] == "разбор не получился"   # файл обновили
    assert "chats_old" not in R.DEFAULT_KINDS


def test_fresh_seller_is_not_in_plan_and_changes_cascade():
    from app import db
    from app.services import stale_refresh as R
    b1, b2 = _uniq("s1"), _uniq("s2")
    a1, op = _fresh(b1, day=1)
    a2, _ = _fresh(b2, op=op, day=2)
    _note(op, b1), _note(op, b2)
    ids = {a1, a2}
    assert _mine(R.plan(R.KINDS), op, ids) == []

    _done_tag(db, a2, e_legend="yes")                                   # поменялись отметки только второй загрузки
    assert _mine(R.plan(R.KINDS), op, ids) == [("note", "отметки изменились", False)]

    _set(a1, text_updated_at="2026-11-01T10:00:00")                     # новый текст первой: дальше всё по цепочке
    got = _mine(R.plan(R.KINDS), op, ids)
    assert got == [("chat", "текст переписки обновился", False), ("tag", "текст переписки обновился", False),
                   ("note", "", True), ("note", "отметки изменились", False)]
    # разборы и разметка не выбраны — «следом» ничего не добавляется
    assert _mine(R.plan({"notes"}), op, ids) == [("note", "отметки изменились", False)]
    rows = {r["key"]: r for r in R.plan({"notes"})["rows"]}
    assert rows["notes"]["on"] and not rows["tags"]["on"]


def test_rules_update_marks_tags_and_notes_wait_for_them(monkeypatch):
    from app.services import seller_taxonomy as T, stale_refresh as R
    b = _uniq("rv")
    aid, op = _fresh(b)
    _note(op, b)
    monkeypatch.setitem(T.BY_CODE["e_goals"], "v", 99)
    assert _mine(R.plan(R.KINDS), op, {aid}) == [("tag", "обновились правила разметки", False), ("note", "", True)]


def test_run_items_skip_what_is_fresh_and_do_not_pay_twice(monkeypatch):
    from app import db
    from app.services import seller_notes as N, seller_tags as S, stale_refresh as R
    b = _uniq("rn")
    aid, op = _fresh(b)
    _note(op, b)
    calls = []
    # ИИ ответил по одному пункту из всех: остальные «не размечены», но заново из-за этого не платим
    monkeypatch.setattr(S, "_ask_tag", lambda *a: calls.append("tag") or {"items": [
        {"code": "s_warm", "state": "no", "quote": "", "why": ""}], "added": []})
    monkeypatch.setattr(S, "_ask_check", lambda *a: calls.append("check") or {"items": [], "added": []})
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append("note") or {"summary": "новый", "work_on": [], "praise": []})
    note = {"kind": "note", "op_id": op, "batch_id": b}
    tag = {"kind": "tag", "aid": aid, "op_id": op}
    chat = {"kind": "chat", "aid": aid, "group": "chats"}
    boom = lambda item: pytest.fail("разбор актуален — платить не за что")
    assert [R.run_item(i, boom) for i in (chat, tag, note)] == [None] * 3 and calls == []      # всё свежее — бесплатно

    _set(aid, text_updated_at="2026-11-01T10:00:00")
    done = []
    assert R.run_item(chat, lambda i: done.append(i["aid"])) is None and done == [aid]
    assert R.run_item(tag, boom) is None and calls == ["tag", "check"]
    assert R.run_item(note, boom) is None and calls == ["tag", "check", "note"]                # отметки другие — вывод новый
    assert json.loads(db.get_seller_notes(op)[b]["result_json"])["summary"] == "новый"
    assert R.run_item(note, boom) is None and R.run_item(tag, boom) is None and len(calls) == 3  # второй раз не платим


def test_run_reports_error_and_busy(monkeypatch):
    from app import db, errors
    from app.services import seller_notes as N, stale_refresh as R
    from app.services.llm_analysis import LLMCallError
    b = _uniq("re")
    aid, op = _fresh(b)
    _note(op, b, stale=True)
    note = {"kind": "note", "op_id": op, "batch_id": b}

    def fail(p):
        raise LLMCallError("не вышло")
    monkeypatch.setattr(N, "_ask_note", fail)
    assert R.run_item(note, None) == "не вышло"
    waits = []
    monkeypatch.setattr(R, "_sleep", lambda s: waits.append(s))
    assert db.claim_seller_note(op, b)                       # пишется кнопкой: ждём, второй раз не запускаем
    assert R.run_item(note, None) == errors.STALE_BUSY and sum(waits) >= R.WAIT_SECONDS


def _wait_done(client):
    for _ in range(200):
        st = client.get("/admin/regen/status").json()
        if not st["running"]:
            return st
        time.sleep(0.05)
    pytest.fail("очередь не закончилась")


def test_page_and_start(admin_client, monkeypatch, tmp_path):  # noqa: F811
    from app.routers import admin_ai
    from app.services import seller_notes as N, stale_refresh as R
    b = _uniq("pg")
    aid, op = _fresh(b)
    _note(op, b, stale=True)
    real = R.plan                                             # общая тестовая база: оставляем в плане только своё

    def only_mine(kinds):
        p = real(kinds)
        phases = [[i for i in q if i.get("op_id") == op] for q in p["phases"]]
        phases = [q for q in phases if q]
        return dict(p, phases=phases, items=sum(map(len, phases)))
    monkeypatch.setattr(R, "plan", only_mine)
    monkeypatch.setattr(admin_ai, "REGEN_BACKUP_DIR", tmp_path / "b")
    monkeypatch.setattr(N, "_ask_note", lambda p: {"summary": "новый", "work_on": [], "praise": []})
    page = admin_client.get("/admin/regen").text
    assert "Обновить устаревшее" in page and "Пересоздать выборочно" in page
    tok, hdr = extract_csrf(page), {"Accept": "application/json"}
    p = admin_client.get("/admin/regen/stale?kinds=notes").json()
    assert p["items"] == 1 and not {"phases", "known"} & set(p) and {r["key"] for r in p["rows"] if r["on"]} == {"notes"}
    assert admin_client.get("/admin/regen/stale?kinds=").json()["items"] == 0
    assert admin_client.get("/admin/regen/stale").json()["items"] >= 1                 # без выбора — строки по умолчанию

    def start(items="1", cost=p["cost"], **kw):
        shown = json.dumps({"rows": {r["key"]: r["n"] if items == "1" else 0 for r in p["rows"]}, "cost": cost})
        return admin_client.post("/admin/regen/stale/start", headers=hdr,
                                 data={"csrf_token": tok, "kinds": "notes", "shown": shown, **kw})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert start(confirm="1", items="1").status_code == 400
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert start(items="1").status_code == 400                                          # без подтверждения
    r = start(confirm="1", items="0")
    assert r.status_code == 409 and r.json()["changed"]                                 # согласие было на меньшее
    assert start(confirm="1", kinds="").status_code == 400
    r = start(confirm="1", items="1")
    assert r.status_code == 200, r.text
    st = _wait_done(admin_client)
    assert st["done"] == st["total"] == 1 and not st["error_count"] and st["what"] == "обновление устаревшего" and st["stage"] is None
    assert list((tmp_path / "b").glob("before_regen_*.db"))
    assert start(confirm="1", items="1").status_code == 400                              # обновлять больше нечего


def test_group_item_does_not_analyze_missing(monkeypatch):
    """Сводка из «Обновить устаревшее» берёт только готовые разборы — иначе стоила бы больше показанного."""
    from app.routers import admin_ai
    seen = []
    monkeypatch.setattr(admin_ai, "claim_group_running", lambda *a: True)
    monkeypatch.setattr(admin_ai, "_gen_group_worker", lambda *a, **k: seen.append(k))
    item = {"kind": "group", "op_id": 1, "stage": 2, "scope": "u0.x"}
    admin_ai._regen_run_item(item)
    admin_ai._regen_run_item({**item, "group": "groups"})
    assert seen == [{}, {"analyze_missing": False}]


def test_stale_urls_forbidden_for_operator(client, test_operator):
    from tests.conftest import login_client
    login_client(client, test_operator["name"], test_operator["password"])
    assert client.get("/admin/regen/stale", follow_redirects=False).status_code == 403
    tok = extract_csrf(client.get("/upload").text)
    r = client.post("/admin/regen/stale/start", data={"csrf_token": tok, "confirm": "1", "kinds": "notes"},
                    headers={"Accept": "application/json"})
    assert r.status_code == 403


def test_consent_is_per_row_and_price():
    from app.routers.admin_ai import _stale_agreed
    plan = lambda cost, **n: {"cost": cost, "rows": [{"key": k, "n": v, "on": True} for k, v in n.items()]}
    shown = json.dumps({"rows": {"notes": 6, "tags": 1}, "cost": 0.3})
    assert _stale_agreed(plan(0.3, notes=6, tags=1), shown) and _stale_agreed(plan(0.2, notes=5), shown)
    assert not _stale_agreed(plan(0.3, notes=2, tags=4), shown)               # всего столько же, но дорогих больше
    assert not _stale_agreed(plan(0.9, notes=6, tags=1), shown)               # сменилась модель — цена другая
    assert not _stale_agreed(plan(None, notes=6), shown)
    for bad in (None, "", "[]", "{}", '{"rows": 5}', '{"rows": {"notes": "x"}, "cost": 1}', '{"rows": {"notes": Infinity}, "cost": 1}'):
        assert not _stale_agreed(plan(0.1, notes=1), bad)


def _auto_on(monkeypatch):
    from app.services import ai_auto, seller_tags as S
    monkeypatch.setattr(ai_auto, "auto_ai", lambda: True)
    monkeypatch.setattr(S, "auto_ai", lambda: True)


def _stub_ai(monkeypatch, calls):
    from app import jobs
    from app.services import seller_notes as N, seller_tags as S, seller_taxonomy as T
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a: fn(*a) or True)      # «в фоне» — сразу, чтобы всё посчитать
    monkeypatch.setattr(S, "_ask_tag", lambda *a: calls.append("tag") or {
        "items": [{"code": c, "state": "no", "quote": "", "why": ""} for c in T.AI_CODES], "added": []})
    monkeypatch.setattr(S, "_ask_check", lambda *a: {"items": [], "added": []})
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append("note") or {"summary": "н", "work_on": [], "praise": []})


def test_queue_pays_only_for_ticked_even_with_auto_ai_on(monkeypatch):
    """Автозапуск включён, как на сайте: очередь не тянет за собой неотмеченные шаги и не пишет вывод дважды."""
    from app import db
    from app.services import ai_jobs as J, seller_tags as S, stale_refresh as R
    _auto_on(monkeypatch)
    calls = []
    _stub_ai(monkeypatch, calls)
    b = _uniq("au")
    a1, op = _fresh(b)
    ids = [a1] + [_fresh(b, op=op, tagged=False)[0] for _ in range(3)]
    _done_tag(db, ids[1])                                                       # размечена половина, вывода нет

    def run(kinds):
        n = 0
        for phase in R.plan(kinds)["phases"]:
            for i in phase:
                if i.get("aid") in ids or i.get("op_id") == op:
                    n += 1
                    assert R.run_item(i, lambda x: J._save_chat_analysis(x["aid"], "м", "m", {
                        "phases": {"reached": 3}, "scale": 4})) is None
        return n
    assert run({"tags"}) == 2 and calls == ["tag", "tag"]                       # вывод не отмечен — не пишется
    assert run({"notes"}) == 1 and calls == ["tag", "tag", "note"]
    calls.clear()
    for aid in ids:
        _set(aid, text_updated_at="2026-11-01T10:00:00")
    assert run({"chats"}) == 4 and calls == []                                  # разметка не отмечена — не запускается
    n = run({"tags", "notes"})
    assert n == 5 and calls[:4] == ["tag"] * 4 and calls[4:] in ([], ["note"])  # вывод — после всей разметки и один раз
    # вывода нет, половина размечена: раньше его писали бы после первой разметки и ещё раз в конце
    conn = db.get_conn()
    conn.execute("DELETE FROM seller_base_notes WHERE operator_id = ?", (op,))
    conn.commit()
    conn.close()
    for aid in ids[:2]:
        _set(aid, text_updated_at="2026-11-02T10:00:00", llm_qualitative_json=_q(at="2026-11-03T10:00:00"))
    calls.clear()
    assert run({"tags", "notes"}) == 3 and calls == ["tag", "tag", "note"]
    # вне очереди автозапуск прежний
    _set(a1, text_updated_at="2099-01-01T00:00:00")
    calls.clear()
    S.after_analysis(a1)
    assert calls[0] == "tag"


def test_stage1_does_not_touch_team_and_team_numbers_are_fresh(monkeypatch):
    from app import db
    from app.services import seller_base as B, stale_refresh as R, team_notes as TN
    aid = _seller_chat(stage=1, batch=_uniq("t1"))
    _set(aid, llm_qualitative_json=_q(scale=None))
    monkeypatch.setattr(R, "_team_why", lambda: None)
    monkeypatch.setattr(R, "get_team_note", lambda: {"status": "done"})
    monkeypatch.setattr(R, "get_refresh_rows", lambda ids=None, op_id=None: db.get_refresh_rows(ids=[aid]))
    assert [r["key"] for r in R.plan({"chats_old"})["rows"] if r["on"]] == ["chats_old"]
    assert "team" not in {r["key"] for r in R.plan({"chats_old"})["rows"]}      # набивщики на вывод команды не влияют
    monkeypatch.setattr(B, "_matrix_cache", {"m": (time.monotonic(), {"src": "старые"})})
    assert B.team_matrix()["src"] == "старые" and B.team_matrix(fresh=True)["src"] != "старые"
    assert B.team_matrix()["src"] != "старые"


def test_run_outcome_waits_for_other_executor(monkeypatch):
    """M8: исход уже считает чужой исполнитель (running с живым владельцем) — очередь ждёт его,
    а не молча пропускает пункт, как _run_tag/_run_note."""
    from app import db
    from app.services import outcomes as O, stale_refresh as R
    b = _uniq("ow")
    aid, op = _fresh(b)
    _set(aid, outcome_user=None)
    tok = db.claim_outcome_running(aid, only_if_needed=True)
    assert tok, "исполнитель занял исход — состояние running"
    sleeps = []

    def sleep_then_release(s):                       # чужой исполнитель закончил (упал) после первой проверки
        sleeps.append(s)
        conn = db.get_conn()
        conn.execute("UPDATE analyses SET outcome_status = 'error', outcome_error = 'упал' WHERE id = ?", (aid,))
        conn.commit()
        conn.close()

    monkeypatch.setattr(R, "_sleep", sleep_then_release)
    ran = []
    monkeypatch.setattr(O, "_run_claimed", lambda pairs: ran.extend(p[0] for p in pairs))
    assert R._run_outcome({"aid": aid}) is None      # дождались, заняли сами, отработали — ошибки нет
    assert sleeps and ran == [aid]


def test_stop_is_seen_while_waiting(monkeypatch):
    from app import errors, regen
    from app.services import stale_refresh as R
    monkeypatch.setattr(R, "_sleep", lambda s: None)
    monkeypatch.setattr(regen, "status", lambda: {"stopping": True})
    assert R._wait(lambda: True) == errors.STALE_STOPPED and R._wait(lambda: False) is None


def test_upload_during_queue_still_gets_its_note(monkeypatch):
    """Во время очереди загрузили новые переписки того же продажника: их вывод ждал конца разметки — после очереди пишется.
    Вывода у загрузки из плана, который не отметили, по-прежнему нет."""
    from app import db, regen
    from app.services import ai_auto, seller_notes as N, stale_refresh as R
    _auto_on(monkeypatch)
    monkeypatch.setattr(R, "auto_ai", lambda: True)
    calls = []
    _stub_ai(monkeypatch, calls)
    old, new = _uniq("o"), _uniq("n")
    a1, op = _fresh(old, tagged=False)
    p = R.plan({"tags"})
    items = [i for q in p["phases"] for i in q if i.get("aid") == a1]

    def run_item(item):                                 # разметка идёт — в это время загрузили и разметили новые
        _fresh(new, op=op, day=2)
        assert db.claim_seller_tag(a1) and N.maybe_start(op, new) == "waiting"
        conn = db.get_conn()
        conn.execute("DELETE FROM seller_tags WHERE analysis_id = ?", (a1,))
        conn.commit()
        conn.close()
        return R.run_item(item, None)
    # в общей тестовой базе есть чужие загрузки — будим только свои
    real = N.maybe_start
    monkeypatch.setattr(N, "maybe_start", lambda o, b, **k: real(o, b, **k) if o == op else "nothing")
    token = regen.claim({"what": "тест"}, 1)
    regen._run(token, [items], run_item, lambda: R.wake_new(p["known"]))
    notes = db.get_seller_notes(op)
    assert calls == ["tag", "note"] and set(notes) == {new} and notes[new]["status"] == "done"
    assert not ai_auto.auto_off_for(a1)
