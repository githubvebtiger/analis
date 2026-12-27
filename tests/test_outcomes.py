"""Исход переписки продажника и база причин."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.db import (claim_outcome_running, create_user, ensure_operator, fail_outcome, get_conn,
                    get_outcome_rows, save_analysis, save_chat, save_outcome_ai, set_outcome_user)
from app import errors
from app.main import app
from tests.conftest import extract_csrf, login_client


def test_structured_call_takes_model(monkeypatch):
    import app.services.llm_analysis as L
    seen = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"content": [{"type": "text", "text": "{\"x\": 1}"}], "stop_reason": "end_turn"}

    monkeypatch.setattr(L, "_send", lambda payload, timeout=None, **kw: (seen.update(payload), R())[1])
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    tool = {"name": "t", "input_schema": {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}}
    assert L._call_claude_structured("s", "u", tool, model="claude-opus-5-5") == {"x": 1}
    assert seen["model"] == "claude-opus-5-5"
    L._call_claude_structured("s", "u", tool)
    assert seen["model"] == "claude-sonnet-5-5"


def test_usage_purposes():
    from app.services.llm_usage import PURPOSES, PURPOSE_RU
    assert {"outcome", "outcome_set"} <= set(PURPOSES)
    assert PURPOSE_RU["outcome"] == "Исход переписки" and PURPOSE_RU["outcome_set"] == "Разбор набора"


def _uniq(p):
    return f"{p}_{time.time_ns()}"


def mk_chat(op, uploader, client=None, stage=2, lines=None, text=True):
    client = client or _uniq("Клиент")
    lines = lines or ["[01.10 10:00] Оператор: привет", f"[01.10 10:05] {client}: дорого, денег нет"]
    tr = (f"Переписка: Оператор ↔ {client}\n\n" + "\n".join(lines)) if text else ""
    chat_id = save_chat(op, client, f"{client}.pdf", len(lines), 2, {"transcript": tr})
    return save_analysis(chat_id, op, len(lines), len(lines), {}, {}, {}, stage=stage, uploaded_by=uploader,
                         batch_id=_uniq("b"))


@pytest.fixture
def seller():
    op = ensure_operator(_uniq("out_op"))
    name = _uniq("out_user")
    # Причины — в разделе «Продажники»: админ, привязанный к оператору, с галочкой «База продажников»
    uid = create_user(name, "testpass12345", role="admin", operator_id=op)
    with get_conn() as conn:
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (uid,))
    return {"op": op, "uid": uid, "client": login_client(TestClient(app), name, "testpass12345")}


def test_claim_save_and_rows(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    src = claim_outcome_running(aid)
    assert src                                  # метка захвата
    assert claim_outcome_running(aid) is None   # второй захват — нет
    row, = get_outcome_rows([aid])
    assert row["outcome_status"] == "running" and row["has_text"] == 1 and row["client_name"]
    save_outcome_ai(aid, {"outcome": "refused", "reason_code": "no_money", "reason": "нет денег", "quote": "", "src": src})
    row, = get_outcome_rows([aid])
    assert row["outcome_status"] is None and json.loads(row["outcome_ai"])["reason_code"] == "no_money"
    assert claim_outcome_running(aid)           # снова можно
    fail_outcome(aid, "сбой")
    row, = get_outcome_rows([aid])
    assert row["outcome_status"] == "error" and row["outcome_error"] == "сбой"
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    row, = get_outcome_rows([aid])
    assert json.loads(row["outcome_user"])["outcome"] == "bought" and row["outcome_user_by"] == seller["uid"]
    set_outcome_user(aid, None, seller["uid"])
    assert get_outcome_rows([aid])[0]["outcome_user"] is None


def test_dead_running_is_reclaimed(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    claim_outcome_running(aid)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    assert claim_outcome_running(aid)


def test_rows_filters(seller):
    a2 = mk_chat(seller["op"], seller["uid"])
    a1 = mk_chat(seller["op"], seller["uid"], stage=1)
    other = mk_chat(seller["op"], 999999)
    ids = {r["id"] for r in get_outcome_rows(uploaded_by=seller["uid"])}
    assert a2 in ids and a1 not in ids and other not in ids     # только продажник и только свои
    assert {r["id"] for r in get_outcome_rows(operator_id=seller["op"])} >= {a2, other}
    assert get_outcome_rows([]) == []
    no_text = mk_chat(seller["op"], seller["uid"], text=False)
    assert get_outcome_rows([no_text])[0]["has_text"] == 0


def test_rows_survive_broken_raw_data(seller):
    """Битый raw_data одной переписки не роняет весь список — она просто «без текста»."""
    good = mk_chat(seller["op"], seller["uid"])
    bad = mk_chat(seller["op"], seller["uid"])
    with get_conn() as conn:
        conn.execute("UPDATE chats SET raw_data = 'x' WHERE id = (SELECT chat_id FROM analyses WHERE id = ?)", (bad,))
    rows = {r["id"]: r for r in get_outcome_rows([good, bad])}
    assert rows[good]["has_text"] == 1 and rows[bad]["has_text"] == 0


from app.services import outcomes as O


def fake_ai(monkeypatch, answer, calls=None):
    from app import jobs
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def fake(system, user, tool, max_tokens=4000, model=None):
        if calls is not None:
            calls.append({"system": system, "user": user, "tool": tool, "model": model})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)
    monkeypatch.setattr(O, "_call_claude_structured", fake)
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])


REFUSE = {"outcome": "refused", "reason_code": "no_money", "reason": "Сказал, что денег нет",
          "quote": "дорого, денег нет"}


def test_detect_and_effective(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([aid]) == 1 and len(calls) == 1
    assert calls[0]["tool"]["name"] == "outcome" and "дорого, денег нет" in calls[0]["user"]
    e = O.effective(get_outcome_rows([aid])[0])
    assert (e["outcome"], e["reason_code"], e["source"], e["state"]) == ("refused", "no_money", "ai", "ok")
    assert e["quote"] == "дорого, денег нет" and e["reason_label"] == "Нет денег сейчас"
    assert O.start_outcomes([aid]) == 0 and len(calls) == 1          # актуальный исход — не платим снова


def test_bad_code_and_fake_quote_cleaned(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, {"outcome": "bought", "reason_code": "no_money", "reason": "ок", "quote": "такого не было вовсе"})
    O.start_outcomes([aid])
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["reason_code"] == "other" and e["quote"] == ""          # код от другого исхода → «Другое»


def test_unclear_has_no_reason(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, {"outcome": "unclear", "reason_code": "trust", "reason": "думает", "quote": ""})
    O.start_outcomes([aid])
    assert O.effective(get_outcome_rows([aid])[0])["reason_code"] == ""


def test_detect_outcome_followup_in_context(seller, monkeypatch):
    """Хвост новой переписки того же клиента уходит ИИ контекстом; цитата из продолжения не снимается."""
    calls = []
    fake_ai(monkeypatch, {"outcome": "bought", "reason_code": "trust", "reason": "по продолжению", "quote": "оплачу завтра же"}, calls)
    out = O.detect_outcome("[01.10 10:00] Оператор: привет", False, followup="[02.10 10:00] Клиент: оплачу завтра же")
    assert "продолжение той же переписки" in calls[0]["user"]
    assert out["quote"] == "оплачу завтра же"
    out2 = O.detect_outcome("[01.10 10:00] Оператор: привет", False)
    assert out2["quote"] == ""                       # без продолжения такой цитаты в тексте нет


def test_recheck_same_client_only_suspect_ai_outcomes(seller, monkeypatch):
    """П.6: новая переписка того же клиента — старые «пока не ясно»/«пропал» ИИ переразматываются
    с продолжением; ручная отметка, другой исход и другой клиент — не трогаем."""
    client = _uniq("Рекинг Клиент")
    old = mk_chat(seller["op"], seller["uid"], client=client)
    fake_ai(monkeypatch, {"outcome": "unclear", "reason_code": "none", "reason": "переписка оборвалась", "quote": ""})
    O.start_outcomes([old])
    assert O.effective(get_outcome_rows([old])[0])["outcome"] == "unclear"
    # Не кандидаты: другой исход у того же клиента, другой клиент, ручная отметка
    other_outcome = mk_chat(seller["op"], seller["uid"], client=client)
    fake_ai(monkeypatch, REFUSE)
    O.start_outcomes([other_outcome])
    stranger = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, {"outcome": "ghosted", "reason_code": "silent", "reason": "пропал", "quote": ""})
    O.start_outcomes([stranger])
    manual = mk_chat(seller["op"], seller["uid"], client=client)
    set_outcome_user(manual, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    calls = []
    fake_ai(monkeypatch, {"outcome": "bought", "reason_code": "own_wish", "reason": "купил по продолжению",
                          "quote": "оплачу завтра же"}, calls)
    n = O.recheck_continuations(seller["op"],
                                [{"analysis_id": manual, "client_name": client,
                                  "transcript": "[02.10 10:00] " + client + ": оплачу завтра же"}])
    assert n == 1                                    # только «пока не ясно»
    assert len(calls) == 1
    assert "продолжение той же переписки" in calls[0]["user"] and "оплачу завтра же" in calls[0]["user"]
    e = O.effective(get_outcome_rows([old])[0])
    assert (e["outcome"], e["source"], e["state"]) == ("bought", "ai", "ok")
    # Ручная отметка не тронута, чужой исход — тоже
    assert json.loads(get_outcome_rows([manual])[0]["outcome_user"])["outcome"] == "bought"
    assert O.effective(get_outcome_rows([other_outcome])[0])["outcome"] == "refused"
    # Повтор без новой переписки — не ставим в очередь
    assert O.recheck_continuations(seller["op"], []) == 0


def test_user_mark_wins_and_text_refresh_makes_ai_stale(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, REFUSE)
    O.start_outcomes([aid])
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": "оплатил позже"}, seller["uid"])
    e = O.effective(get_outcome_rows([aid])[0])
    assert (e["outcome"], e["source"]) == ("bought", "user") and e["ai"]["outcome"] == "refused"
    set_outcome_user(aid, None, None)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET text_updated_at = '2099-01-01T00:00:00' WHERE id = ?", (aid,))
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "stale"
    assert O.start_outcomes([aid]) == 1


def test_errors_and_no_text(seller, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, LLMCallError("ИИ не ответил"))
    O.start_outcomes([aid])
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["state"] == "error" and e["error"] == "ИИ не ответил"
    no_text = mk_chat(seller["op"], seller["uid"], text=False)
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([no_text]) == 0 and not calls
    assert O.effective(get_outcome_rows([no_text])[0])["state"] == "no_text"


def test_running_and_dead_running(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    claim_outcome_running(aid)
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "running"
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["state"] == "error" and "прервалось" in e["error"]


def test_set_user_validation():
    assert O.normalize("nope", "", "") is None
    assert O.normalize("ghosted", "trust", "x")["reason_code"] == "other"
    assert O.normalize("bought", "goal_need", "x" * 500)["reason"] == "x" * 200


# ── Повторная оплата, гонки, очередь ─────────────────────────────────────────

def test_lazy_rerun_does_not_pay_again(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    O._run_lazy([aid])
    assert len(calls) == 1 and O.effective(get_outcome_rows([aid])[0])["state"] == "ok"
    O._run_lazy([aid])                    # второй проход «для всех» со старым списком
    assert len(calls) == 1


def test_start_rechecks_need_inside_claim(seller, monkeypatch):
    """Окно между списком и захватом: сосед уже определил — список устарел, но захват не берёт."""
    aid = mk_chat(seller["op"], seller["uid"])
    old_rows = get_outcome_rows([aid])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([aid]) == 1 and len(calls) == 1
    monkeypatch.setattr(O, "get_outcome_rows", lambda ids: old_rows)
    assert O.start_outcomes([aid]) == 0 and len(calls) == 1


def test_lazy_skips_user_mark(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    O._run_lazy([aid])
    assert not calls and get_outcome_rows([aid])[0]["outcome_status"] is None


def test_redo_pays_even_for_current(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    O.start_outcomes([aid])
    assert len(calls) == 1
    assert O.redo_outcome(aid) is True and len(calls) == 2


def test_start_skips_live_running(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    claim_outcome_running(aid)
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([aid]) == 0 and not calls
    O._run_lazy([aid])
    assert not calls


def _no_live_running():
    with get_conn() as conn:     # живые захваты других тестов в общей тестовой БД
        conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_claim = NULL WHERE outcome_status = 'running'")
        conn.execute("DELETE FROM app_settings WHERE key = ?", (O.BACKFILL_SETTING,))    # и «идущая» очередь «для всех»


def test_backfill_started_nothing_busy(seller, monkeypatch):
    from app import jobs
    _no_live_running()
    aid = mk_chat(seller["op"], seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_backfill([aid]) == "started" and len(calls) == 1
    assert O.start_backfill([aid]) == "nothing" and len(calls) == 1
    other = mk_chat(seller["op"], seller["uid"])
    monkeypatch.setattr(jobs, "is_running", lambda key: key == O.BACKFILL_KEY)     # очередь идёт в этом процессе
    assert O.start_backfill([other]) == "busy" and len(calls) == 1
    monkeypatch.undo()
    fake_ai(monkeypatch, REFUSE, calls)
    from app.db import OUTCOME_BACKFILL_KIND
    third = mk_chat(seller["op"], seller["uid"])
    claim_outcome_running(aid, kind=OUTCOME_BACKFILL_KIND)    # живая очередь «для всех» в другом воркере
    assert O.start_backfill([other]) == "busy" and len(calls) == 1
    with get_conn() as conn:                     # мёртвый захват «для всех» не мешает
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    assert O.start_backfill([other]) == "started" and len(calls) == 2
    claim_outcome_running(aid)                   # живой НЕ backfill-захват («заново», загрузка) — не мешает
    assert O.start_backfill([third]) == "started" and len(calls) == 3


def test_backfill_claims_are_marked(seller, monkeypatch):
    from app.db import OUTCOME_BACKFILL_KIND
    _no_live_running()
    aid = mk_chat(seller["op"], seller["uid"])
    seen = []
    fake_ai(monkeypatch, REFUSE)
    real = O.run_outcome
    monkeypatch.setattr(O, "run_outcome", lambda a, token, **k: (seen.append(token), real(a, token, **k))[1])
    assert O.start_backfill([aid]) == "started"
    assert seen and seen[0].startswith(OUTCOME_BACKFILL_KIND + ":")
    assert not claim_outcome_running(mk_chat(seller["op"], seller["uid"])).startswith(OUTCOME_BACKFILL_KIND)


def test_running_without_claim_and_dead_owner_is_reclaimed(seller):
    """Старая запись: running без метки, процесс-владелец умер (время свежее) — перехватывается."""
    from datetime import datetime
    aid = mk_chat(seller["op"], seller["uid"])
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_status = 'running', outcome_claim = NULL, "
                     "outcome_owner = 'deadboot:99999999:1', outcome_started_at = ? WHERE id = ?",
                     (datetime.now().isoformat(), aid))
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "error"      # «прервалось»
    token = claim_outcome_running(aid, only_if_needed=True)
    assert token and get_outcome_rows([aid])[0]["outcome_status"] == "running"


def test_backfill_job_key_taken_is_busy(seller, monkeypatch):
    from app import jobs
    _no_live_running()
    aid = mk_chat(seller["op"], seller["uid"])
    keys = []
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (keys.append(key), False)[1])
    assert O.start_backfill([aid]) == "busy" and keys == [O.BACKFILL_KEY]


def test_claims_released_if_job_not_started(seller, monkeypatch):
    from app import jobs
    aid = mk_chat(seller["op"], seller["uid"])
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: False)
    with pytest.raises(RuntimeError):
        O.start_outcomes([aid])
    row = get_outcome_rows([aid])[0]
    assert row["outcome_status"] is None and O.effective(row)["state"] == "none"


def test_redo_releases_claim_if_job_not_started(seller, monkeypatch):
    from app import jobs
    aid = mk_chat(seller["op"], seller["uid"])
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: False)
    assert O.redo_outcome(aid) is False
    assert get_outcome_rows([aid])[0]["outcome_status"] is None

    def boom(key, fn, *a, **k):
        raise RuntimeError("no thread")
    monkeypatch.setattr(jobs, "start", boom)
    with pytest.raises(RuntimeError):
        O.redo_outcome(aid)
    assert get_outcome_rows([aid])[0]["outcome_status"] is None


def test_redo_with_user_mark_still_asks_ai(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.redo_outcome(aid) and len(calls) == 1
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["source"] == "user" and e["ai"]["outcome"] == "refused"


def _text_refresh_ai(monkeypatch, aid, every_call):
    """ИИ, во время вызова которого переписку загружают заново (первый вызов или каждый)."""
    from app import jobs
    from app.db import get_analysis_by_id, update_chat_transcript
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    chat_id = get_analysis_by_id(aid)["chat_id"]
    calls = []

    def fake(system, user, tool, max_tokens=4000, model=None):
        calls.append(user)
        if every_call or len(calls) == 1:
            time.sleep(0.002)          # новая отметка text_updated_at заведомо отличается от прежней
            update_chat_transcript(chat_id, f"Переписка: Оператор ↔ К\n\n[01.10 10:00] Оператор: привет\n"
                                            f"[01.10 10:05] К: подумаю {len(calls)}")
        return dict(REFUSE)
    monkeypatch.setattr(O, "_call_claude_structured", fake)
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])
    return calls


def test_text_refreshed_during_detection_retries_once(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    calls = _text_refresh_ai(monkeypatch, aid, every_call=False)
    assert O.start_outcomes([aid]) == 1
    assert len(calls) == 2 and "подумаю 1" in calls[1]           # второй раз — по новому тексту
    row = get_outcome_rows([aid])[0]
    assert json.loads(row["outcome_ai"])["src"] == row["text_updated_at"]
    assert O.effective(row)["state"] == "ok"


def test_text_refresh_retry_is_bounded(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    calls = _text_refresh_ai(monkeypatch, aid, every_call=True)
    O.start_outcomes([aid])
    assert len(calls) == 2                                          # не больше одного повтора
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "stale"


def test_text_without_messages_leaves_queue_until_reupload(seller, monkeypatch):
    from app import errors
    from app.db import get_analysis_by_id, update_chat_transcript
    aid = mk_chat(seller["op"], seller["uid"], lines=["просто строка без реплик"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([aid]) == 1 and not calls
    row = get_outcome_rows([aid])[0]
    assert row["has_text"] == 1 and row["outcome_error"] == errors.OUTCOME_NO_TEXT
    assert not O.needs_ai(row)
    e = O.effective(row)
    assert e["state"] == "no_text" and O.reasons_summary([{**row, "e": e}])["counts"]["pending"] == 0
    assert O.start_outcomes([aid]) == 0
    O._run_lazy([aid])
    assert get_outcome_rows([aid])[0]["outcome_status"] == "error"      # захвата не было
    time.sleep(0.002)
    update_chat_transcript(get_analysis_by_id(aid)["chat_id"],
                           "Переписка: Оператор ↔ К\n\n[01.10 10:00] Оператор: привет\n[01.10 10:05] К: дорого")
    assert O.needs_ai(get_outcome_rows([aid])[0])                      # новый текст — снова нужно
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "error"
    assert O.start_outcomes([aid]) == 1 and len(calls) == 1


def test_touch_outcome_running(seller):
    from app.db import text_stamp, touch_outcome_running
    aid = mk_chat(seller["op"], seller["uid"])
    assert touch_outcome_running(aid, "x") is None                      # не занята
    token = claim_outcome_running(aid)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    row = get_outcome_rows([aid])[0]
    assert touch_outcome_running(aid, token) == text_stamp(row)          # → отметка текста на момент начала
    row = get_outcome_rows([aid])[0]
    assert row["outcome_started_at"] > "2000-01-02" and O.effective(row)["state"] == "running"   # пульс
    assert touch_outcome_running(aid, "чужая метка") is None
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    assert touch_outcome_running(aid, token, skip_if_user=False) == text_stamp(row)
    assert touch_outcome_running(aid, token) is None                    # ручная отметка — захват снят
    assert get_outcome_rows([aid])[0]["outcome_status"] is None


def test_save_and_fail_keep_foreign_claim(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    old = claim_outcome_running(aid)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    new = claim_outcome_running(aid)                                     # перехват
    assert new and new != old
    save_outcome_ai(aid, {**REFUSE, "src": "x"}, old)
    row = get_outcome_rows([aid])[0]
    assert json.loads(row["outcome_ai"])["outcome"] == "refused"        # оплаченный результат сохранён
    assert row["outcome_status"] == "running"                           # чужой захват не снят
    fail_outcome(aid, "сбой", old)
    assert get_outcome_rows([aid])[0]["outcome_status"] == "running"
    fail_outcome(aid, "сбой", new)
    assert get_outcome_rows([aid])[0]["outcome_status"] == "error"
    claim_outcome_running(aid)
    fail_outcome(aid, "сбой 2")                                         # без метки — безусловно
    assert get_outcome_rows([aid])[0]["outcome_error"] == "сбой 2"


def test_run_outcome_skips_lost_claim(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    token = claim_outcome_running(aid)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_claim = 'other' WHERE id = ?", (aid,))
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    O.run_outcome(aid, token)
    assert not calls


def _ai_with_hook(monkeypatch, on_first):
    from app import jobs
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    calls = []

    def fake(system, user, tool, max_tokens=4000, model=None):
        calls.append(user)
        if len(calls) == 1:
            on_first()
        return dict(REFUSE)
    monkeypatch.setattr(O, "_call_claude_structured", fake)
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])
    return calls


def test_reupload_while_queued_in_batch_pays_once(seller, monkeypatch):
    """Переписку загрузили заново, пока она ждала в пакете: отметка берётся в начале работы — один вызов."""
    from app.db import get_analysis_by_id, update_chat_transcript
    b = _uniq("B")
    a2 = mk_chat(seller["op"], seller["uid"], client=b)
    a1 = mk_chat(seller["op"], seller["uid"])
    chat2 = get_analysis_by_id(a2)["chat_id"]

    def reupload():
        time.sleep(0.002)
        update_chat_transcript(chat2, f"Переписка: Оператор ↔ {b}\n\n[01.10 10:00] Оператор: привет\n"
                                      f"[01.10 10:05] {b}: новое")
        assert O.start_outcomes([a2]) == 0        # загрузка зовёт start_outcomes — a2 занята, пропущена
    calls = _ai_with_hook(monkeypatch, reupload)
    O.start_outcomes([a1, a2])
    b_calls = [c for c in calls if f"{b}:" in c]
    assert len(b_calls) == 1 and "новое" in b_calls[0]
    row = get_outcome_rows([a2])[0]
    assert json.loads(row["outcome_ai"])["src"] == row["text_updated_at"] and O.effective(row)["state"] == "ok"


def test_manual_mark_while_queued_in_batch_not_paid(seller, monkeypatch):
    a2 = mk_chat(seller["op"], seller["uid"])
    a1 = mk_chat(seller["op"], seller["uid"])
    calls = _ai_with_hook(monkeypatch, lambda: set_outcome_user(
        a2, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"]))
    O.start_outcomes([a1, a2])
    assert len(calls) == 1
    row = get_outcome_rows([a2])[0]
    assert row["outcome_status"] is None and O.effective(row)["source"] == "user"


def test_same_process_steal_of_stale_batch_tail_pays_once(seller, monkeypatch):
    """Хвост пакета устарел и перехвачен в том же процессе: старый пакет до него дошёл — не платит."""
    aid = mk_chat(seller["op"], seller["uid"])
    token = claim_outcome_running(aid, only_if_needed=True)             # хвост пакета
    with get_conn() as conn:                                            # ждал в очереди > LLM_STALE_MINUTES
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    calls = _ai_with_hook(monkeypatch, lambda: O.run_outcome(aid, token))
    O._run_lazy([aid])                                                   # «для всех» перехватывает
    assert len(calls) == 1 and O.effective(get_outcome_rows([aid])[0])["state"] == "ok"


def test_redo_with_user_mark_and_text_refresh_no_retry(seller, monkeypatch):
    """«Заново» при ручной отметке: текст обновили во время вызова — повтора нет (отметка главнее)."""
    from app.db import get_analysis_by_id, update_chat_transcript
    aid = mk_chat(seller["op"], seller["uid"])
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    chat_id = get_analysis_by_id(aid)["chat_id"]

    def reupload():
        time.sleep(0.002)
        update_chat_transcript(chat_id, "Переписка: Оператор ↔ К\n\n[01.10 10:00] Оператор: привет\n[01.10 10:05] К: новое")
    calls = _ai_with_hook(monkeypatch, reupload)
    assert O.redo_outcome(aid) is True
    assert len(calls) == 1
    row = get_outcome_rows([aid])[0]
    assert row["outcome_status"] is None and O.effective(row)["source"] == "user"


def test_effective_and_needs_ai_agree():
    """Таблица согласованности: в очередь идут none, stale и error, кроме «нет сообщений» и ручной отметки."""
    from datetime import datetime
    from app import errors
    from app.db import PROCESS_OWNER
    t = "2026-01-01T00:00:00"
    now = datetime.now().isoformat()
    ai = lambda src: json.dumps({**REFUSE, "src": src})
    base = {"created_at": t, "text_updated_at": None, "has_text": 1}
    cases = [
        ("none", {}, "none", True),
        ("has_text по умолчанию", {"has_text": None}, "none", True),
        ("ok", {"outcome_ai": ai(t)}, "ok", False),
        ("stale", {"outcome_ai": ai("2025-01-01T00:00:00")}, "stale", True),
        ("running", {"outcome_status": "running", "outcome_owner": PROCESS_OWNER, "outcome_started_at": now},
         "running", False),
        ("прервалось", {"outcome_status": "running", "outcome_owner": PROCESS_OWNER,
                        "outcome_started_at": "2000-01-01T00:00:00"}, "error", True),
        ("error", {"outcome_status": "error", "outcome_error": "сбой", "outcome_started_at": now}, "error", True),
        ("нет сообщений", {"outcome_status": "error", "outcome_error": errors.OUTCOME_NO_TEXT,
                           "outcome_started_at": now}, "no_text", False),
        ("нет сообщений, текст новее", {"outcome_status": "error", "outcome_error": errors.OUTCOME_NO_TEXT,
                                        "outcome_started_at": t, "text_updated_at": "2026-02-01T00:00:00"},
         "error", True),
        ("нет текста", {"has_text": 0}, "no_text", False),
        ("ручная отметка", {"outcome_user": json.dumps({"outcome": "bought", "reason_code": "trust"})}, "ok", False),
        ("ручная + stale", {"outcome_user": json.dumps({"outcome": "bought", "reason_code": "trust"}),
                            "outcome_ai": ai("2025-01-01T00:00:00")}, "ok", False),
    ]
    for name, extra, state, need in cases:
        row = {**base, **extra}
        if row.get("has_text") is None:
            row.pop("has_text")
        e = O.effective(row)
        assert (e["state"], O.needs_ai(row)) == (state, need), name
        assert O.needs_ai(row) == (e["source"] != "user" and e["state"] in ("none", "stale", "error")), name


def test_queue_item_failure_does_not_stop_queue(seller, monkeypatch):
    a1, a2 = mk_chat(seller["op"], seller["uid"]), mk_chat(seller["op"], seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    real = O.claim_outcome_running

    def flaky(aid, **kw):
        if aid == a1:
            raise RuntimeError("database is locked")
        return real(aid, **kw)
    monkeypatch.setattr(O, "claim_outcome_running", flaky)
    O._run_lazy([a1, a2])
    assert len(calls) == 1 and O.effective(get_outcome_rows([a2])[0])["state"] == "ok"


def test_silent_only_for_ghosted():
    assert O.normalize("refused", "silent", "x")["reason_code"] == "other"
    assert O.normalize("ghosted", "silent", "x")["reason_code"] == "silent"


def test_reasons_summary_counts_and_shares():
    def r(state, outcome="", code=""):
        return {"e": {"state": state, "outcome": outcome, "reason_code": code}}
    rows = [r("ok", "refused", "no_money"), r("ok", "refused", "no_money"), r("ok", "ghosted", "silent"),
            r("ok", "bought", "trust"), r("none"), r("error"), r("no_text")]
    s = O.reasons_summary(rows)
    c = s["counts"]
    assert (c["refused"], c["ghosted"], c["bought"], c["unclear"], c["pending"]) == (2, 1, 1, 0, 2)  # no_text не в счёт
    assert s["fail_n"] == 3 and s["buy_n"] == 1
    assert [(g["code"], g["n"], g["share"]) for g in s["fail"]] == [("no_money", 2, 67), ("silent", 1, 33)]
    assert [(g["code"], g["n"], g["share"]) for g in s["buy"]] == [("trust", 1, 100)]


def _upload(c, op_name, path, stage="2"):
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    files = [("files", (path.name, path.read_bytes(), "application/json"))]
    return c.post("/analyze", files=files, headers=csrf, follow_redirects=False,
                  data={"operator_name": op_name, "stage": stage})


def _auto(monkeypatch, calls):
    from app import jobs
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(O, "_call_claude_structured",
                        lambda s, u, t, max_tokens=4000, model=None: (calls.append(u), dict(REFUSE))[1])
    # Разбор переписок (report-…) в тесте не запускаем — только исходы
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k) if key.startswith("outcome") else None, True)[1])


def test_upload_seller_detects_outcome(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_analyses_for_operator
    calls = []
    _auto(monkeypatch, calls)
    c = login_client(client, test_operator["name"], test_operator["password"])
    assert _upload(c, test_operator["name"], create_telegram_json(_uniq("Исход"))).status_code == 303
    aid, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    assert len(calls) == 1 and O.effective(get_outcome_rows([aid])[0])["outcome"] == "refused"


def test_upload_stage1_no_outcome(client, test_operator, create_telegram_json, monkeypatch):
    calls = []
    _auto(monkeypatch, calls)
    c = login_client(client, test_operator["name"], test_operator["password"])
    assert _upload(c, test_operator["name"], create_telegram_json(_uniq("Набивка")), stage="1").status_code == 303
    assert calls == []


def _post(c, url, data, page="/sellers/reasons"):
    token = extract_csrf(c.get(page).text)
    return c.post(url, data={"csrf_token": token, **data}, follow_redirects=False)


def test_reasons_page_and_manual_mark(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    aid = mk_chat(seller["op"], seller["uid"], client="Семён")
    O.start_outcomes([aid])
    c = seller["client"]
    page = c.get("/sellers/reasons").text
    assert "Почему отказали" in page and "Нет денег сейчас" in page and "Семён" in page
    r = _post(c, f"/outcome/{aid}", {"outcome": "bought", "reason_code": "trust", "reason": "оплатил",
                                    "back": "/sellers/reasons"})
    assert r.status_code == 303 and r.headers["location"] == "/sellers/reasons"
    e = O.effective(get_outcome_rows([aid])[0])
    assert (e["outcome"], e["source"]) == ("bought", "user")
    _post(c, f"/outcome/{aid}", {"outcome": "ai", "back": "/sellers/reasons"})
    assert O.effective(get_outcome_rows([aid])[0])["source"] == "ai"


def test_reasons_access(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    other = mk_chat(seller["op"], 999999, client="Чужой")
    O.start_outcomes([other])
    c = seller["client"]
    assert "Чужой" not in c.get("/sellers/reasons").text
    r = _post(c, f"/outcome/{other}", {"outcome": "bought", "back": "/sellers/reasons"})
    assert r.status_code == 404
    assert _post(c, f"/outcome/{other}/redo", {"back": "/sellers/reasons"}).status_code == 404
    # «Для всех» — только главный админ
    assert _post(c, "/compare/reasons/backfill", {}).status_code == 403


def test_backfill_for_main_admin(monkeypatch):
    name = _uniq("main_admin")
    create_user(name, "testpass12345", role="admin")
    c = login_client(TestClient(app), name, "testpass12345")
    op = ensure_operator(_uniq("bf_op"))
    _no_live_running()      # живые захваты других тестов в общей БД дали бы «уже идёт»
    a1, a2 = mk_chat(op, 1), mk_chat(op, 2)
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    r = _post(c, "/compare/reasons/backfill", {})
    assert r.status_code == 303 and r.headers["location"] == "/sellers/reasons?bf=started" and len(calls) >= 2
    assert "Запущено" in c.get(r.headers["location"]).text
    assert all(O.effective(x)["state"] == "ok" for x in get_outcome_rows([a1, a2]))


def test_redo_and_status(seller, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, LLMCallError("нет"))
    O.start_outcomes([aid])
    c = seller["client"]
    assert f"/outcome/{aid}/redo" in c.get("/sellers/reasons").text      # у упавшего — «Определить заново»
    fake_ai(monkeypatch, REFUSE)
    assert _post(c, f"/outcome/{aid}/redo", {"back": "/sellers/reasons"}).status_code == 303
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "ok"
    claim_outcome_running(aid)
    assert c.get(f"/outcome/status?ids={aid},abc").json() == {"running": [aid]}


def test_back_url_is_local(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    aid = mk_chat(seller["op"], seller["uid"])
    r = _post(seller["client"], f"/outcome/{aid}", {"outcome": "refused", "back": "https://evil.example/"})
    assert r.headers["location"] == "/sellers/reasons"


# ── Ревью задач 6–7: фильтры, доступ, формы, ошибки словами ──────────────────

def _main_admin():
    name = _uniq("main_admin")
    create_user(name, "testpass12345", role="admin")
    return login_client(TestClient(app), name, "testpass12345")


def _bf_count(html):
    import re
    m = re.search(r"Определить для всех \((\d+)\)", html)
    return int(m.group(1)) if m else None


def test_filter_narrows_rows_but_backfill_count_is_global():
    c = _main_admin()
    op1, op2 = ensure_operator(_uniq("f_op1")), ensure_operator(_uniq("f_op2"))
    mk_chat(op1, 1, client="Фильтр-Первый")
    mk_chat(op2, 1, client="Фильтр-Второй")
    full = c.get("/sellers/reasons").text
    only = c.get(f"/sellers/reasons?op={op1}").text
    assert "Фильтр-Первый" in only and "Фильтр-Второй" not in only
    assert _bf_count(full) and _bf_count(only) == _bf_count(full)
    assert "Во всей базе" in only and "Во всей базе" not in full


def test_admin_with_operator_sees_own_only_and_no_backfill():
    op = ensure_operator(_uniq("adm_op"))
    name = _uniq("op_admin")
    uid = create_user(name, "testpass12345", role="admin", operator_id=op)
    with get_conn() as conn:                    # причины — в разделе «Продажники»
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (uid,))
    c = login_client(TestClient(app), name, "testpass12345")
    mk_chat(op, uid, client="Свой-Админа")
    mk_chat(op, 999999, client="Чужой-Админу")
    page = c.get("/sellers/reasons").text
    assert "Свой-Админа" in page and "Чужой-Админу" not in page
    assert "Определить для всех" not in page
    r = _post(c, "/compare/reasons/backfill", {})
    assert r.status_code == 403 and errors.ONLY_MAIN_ADMIN in r.text


def test_no_backfill_button_for_seller(seller):
    mk_chat(seller["op"], seller["uid"])
    assert "Определить для всех" not in seller["client"].get("/sellers/reasons").text


def test_status_hides_foreign_running(seller):
    other = mk_chat(seller["op"], 999999)
    claim_outcome_running(other)
    assert seller["client"].get(f"/outcome/status?ids={other}").json() == {"running": []}


def test_back_rejects_foreign_urls():
    from app.routers.reasons import _back
    for bad in ("//evil.example", "/compare//evil", "/compare\\evil", "https://evil.example/compare/", ""):
        assert _back(bad) == "/sellers/reasons"
    assert _back("/sellers/reasons?op=3") == "/sellers/reasons?op=3"


def test_forms_ask_confirmation():
    import re
    c = _main_admin()
    aid = mk_chat(ensure_operator(_uniq("cf_op")), 1)
    page = c.get("/sellers/reasons?show=all").text
    assert re.search(rf'action="/outcome/{aid}/redo"[^>]*data-confirm="', page)
    assert re.search(r'action="/compare/reasons/backfill"[^>]*data-confirm="', page)


def test_reason_text_is_escaped(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    r = _post(seller["client"], f"/outcome/{aid}", {"outcome": "refused", "reason_code": "no_money",
                                                    "reason": "<script>alert(1)</script>", "back": "/sellers/reasons"})
    assert r.status_code == 303
    page = seller["client"].get("/sellers/reasons").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


def test_backfill_notes():
    c = _main_admin()
    assert errors.OUTCOME_BACKFILL_BUSY in c.get("/sellers/reasons?bf=busy").text
    assert errors.OUTCOME_BACKFILL_NOTHING in c.get("/sellers/reasons?bf=nothing").text


def test_foreign_chat_error_in_words(seller):
    other = mk_chat(seller["op"], 999999)
    r = _post(seller["client"], f"/outcome/{other}", {"outcome": "bought", "back": "/sellers/reasons"})
    assert r.status_code == 404 and errors.OUTCOME_CHAT_NOT_FOUND in r.text and not r.text.lstrip().startswith("{")


def test_redo_busy_note_and_clean_back(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    mk_chat(seller["op"], seller["uid"])          # у неё есть формы с полем back
    claim_outcome_running(aid)
    fake_ai(monkeypatch, REFUSE)
    r = _post(seller["client"], f"/outcome/{aid}/redo", {"back": f"/sellers/reasons?op={seller['op']}"})
    assert r.status_code == 303 and r.headers["location"] == f"/sellers/reasons?op={seller['op']}&oc=busy"
    page = seller["client"].get(f"/sellers/reasons?op={seller['op']}&bf=busy&oc=busy").text
    assert errors.OUTCOME_REDO_BUSY in page
    assert f'name="back" value="/sellers/reasons?op={seller["op"]}"' in page


def test_no_text_not_in_pending(seller):
    mk_chat(seller["op"], seller["uid"], client="Без-Текста", text=False)
    page = seller["client"].get(f"/sellers/reasons?op={seller['op']}").text
    assert 'Нет текста <span class="n">1</span>' in page and "Без исхода <span" not in page     # вкладка «без исхода» — только если есть
    page = seller["client"].get(f"/sellers/reasons?op={seller['op']}&show=no_text").text
    assert "Без-Текста" in page and "Текст переписки не сохранён" in page


def test_backfill_keeps_filters(monkeypatch):
    """После «Определить для всех» возвращаемся на страницу с теми же фильтрами."""
    name = _uniq("main_admin_f")
    create_user(name, "testpass12345", role="admin")
    c = login_client(TestClient(app), name, "testpass12345")
    _no_live_running()
    fake_ai(monkeypatch, REFUSE)
    r = _post(c, "/compare/reasons/backfill", {"back": "/sellers/reasons?days=30"})
    assert r.status_code == 303 and r.headers["location"].startswith("/sellers/reasons?days=30&bf=")
    r = _post(c, "/compare/reasons/backfill", {"back": "https://evil.example/"})
    assert r.headers["location"].startswith("/sellers/reasons?bf=")


# ── Окно хода «Определить для всех» и фильтры таблицы ─────────────────────────

def _bf_set(**kw):
    import json as _json
    from app.db import get_setting, set_setting
    rec = _json.loads(get_setting(O.BACKFILL_SETTING))
    rec.update(kw)
    set_setting(O.BACKFILL_SETTING, _json.dumps(rec))


def test_backfill_progress_states(seller, monkeypatch):
    from datetime import datetime
    from app.db import PROCESS_OWNER
    _no_live_running()
    a1, a2 = mk_chat(seller["op"], seller["uid"], client="Прогресс1"), mk_chat(seller["op"], seller["uid"], client="Прогресс2")
    fake_ai(monkeypatch, REFUSE)
    assert O.start_backfill([a1, a2]) == "started"
    p = O.backfill_progress()
    assert p["state"] == "done" and (p["total"], p["done"], p["failed"], p["left"], p["pct"]) == (2, 2, 0, 0, 100)
    assert {x["name"] for x in p["recent"]} == {"Прогресс1", "Прогресс2"} and p["recent"][0]["tone"] == "lose"
    # Процесс жив, пульс свежий, конца нет, есть кого ждать — идёт: второй запуск — «уже идёт»
    a3 = mk_chat(seller["op"], seller["uid"])
    _bf_set(ids=[a1, a2, a3], finished_at=None, owner=PROCESS_OWNER, beat=datetime.now().isoformat())
    assert O.backfill_progress()["state"] == "running"
    assert O.start_backfill([a3]) == "busy"
    # Пульса нет дольше LLM_STALE_MINUTES (перезапуск) — прервалась, можно запускать снова
    _bf_set(beat="2000-01-01T00:00:00", started_at="2000-01-01T00:00:00")
    assert O.backfill_progress()["state"] == "interrupted"
    assert O.start_backfill([a3]) == "started"


def test_backfill_progress_counts_failed_and_left(seller, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    from app.db import PROCESS_OWNER
    from datetime import datetime
    _no_live_running()
    ok, bad = mk_chat(seller["op"], seller["uid"]), mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, REFUSE)
    O.start_outcomes([ok])
    fake_ai(monkeypatch, LLMCallError("Сервис ИИ сейчас перегружен"))
    started = datetime.now().isoformat()
    assert O.start_backfill([bad]) == "started"
    _bf_set(ids=[ok, bad], started_at=started)          # ok определён до очереди этого прохода — «готово»
    p = O.backfill_progress()
    assert (p["done"], p["failed"], p["left"]) == (1, 1, 0)
    # Ещё не дошли: переписка без исхода в списке очереди — «осталось»
    waiting = mk_chat(seller["op"], seller["uid"])
    _bf_set(ids=[ok, bad, waiting], finished_at=None, owner=PROCESS_OWNER, beat=datetime.now().isoformat())
    p = O.backfill_progress()
    assert (p["total"], p["left"], p["state"]) == (3, 1, "running")


def test_backfill_status_endpoint_and_card(seller, monkeypatch):
    from app.db import PROCESS_OWNER
    from datetime import datetime
    assert TestClient(app).get("/compare/reasons/backfill/status", follow_redirects=False).status_code == 401
    assert seller["client"].get("/compare/reasons/backfill/status").status_code == 403
    c = _main_admin()
    _no_live_running()
    fake_ai(monkeypatch, REFUSE)
    O.start_backfill([mk_chat(seller["op"], seller["uid"])])
    assert c.get("/compare/reasons/backfill/status").json()["state"] == "done"
    page = c.get("/sellers/reasons").text
    assert "Готово — исход определён" not in page            # итог — только сразу после конца (bf=finished)
    assert "Готово — исход определён" in c.get("/sellers/reasons?bf=finished").text
    waiting = mk_chat(seller["op"], seller["uid"])          # есть что определять — кнопка была бы
    from app.db import get_setting
    import json as _json
    _bf_set(ids=_json.loads(get_setting(O.BACKFILL_SETTING))["ids"] + [waiting],
            finished_at=None, owner=PROCESS_OWNER, beat=datetime.now().isoformat())
    page = c.get("/sellers/reasons?bf=started").text
    assert "ИИ определяет исход переписок" in page and "data-bf-live" in page
    assert _bf_count(page) is None and "Запущено —" not in page   # пока идёт — ни кнопки, ни плашки «Запущено»
    assert "bf-card" not in seller["client"].get("/sellers/reasons").text.replace(".bf-card", "")     # не главный админ окна не видит


def test_reasons_tabs_and_reason_filter(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    refused = mk_chat(seller["op"], seller["uid"], client="ФильтрОтказ")
    O.start_outcomes([refused])
    bought = mk_chat(seller["op"], seller["uid"], client="ФильтрПокупка")
    set_outcome_user(bought, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    c = seller["client"]
    page = c.get("/sellers/reasons?show=all").text
    assert "ФильтрОтказ" in page and "ФильтрПокупка" in page
    page = c.get("/sellers/reasons").text                                # без выбора — сначала отказы
    assert "ФильтрОтказ" in page and "ФильтрПокупка" not in page
    page = c.get("/sellers/reasons?show=fail&reason=no_money").text
    assert "ФильтрОтказ" in page and "ФильтрПокупка" not in page and "Причина: <b>Нет денег сейчас</b>" in page
    page = c.get("/sellers/reasons?show=buy").text
    assert "ФильтрПокупка" in page and "ФильтрОтказ" not in page
    page = c.get("/sellers/reasons?show=buy&reason=no_money").text       # причина не из этой группы — без фильтра
    assert "ФильтрПокупка" in page and "Причина:" not in page
    page = c.get("/sellers/reasons?show=bogus").text                     # неизвестная вкладка — как без выбора
    assert "ФильтрОтказ" in page and "ФильтрПокупка" not in page
    # Ссылка причины ведёт в свою группу и сохраняет оператора
    page = c.get(f"/sellers/reasons?op={seller['op']}").text
    assert f"/sellers/reasons?op={seller['op']}&amp;show=fail&reason=no_money#list" in page    # & экранирован


def test_backfill_second_worker_loses_race(seller, monkeypatch):
    """Два воркера прочитали «очереди нет» одновременно: запись занимает только первый, второй — «уже идёт»."""
    _no_live_running()
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    aid = mk_chat(seller["op"], seller["uid"])
    real_get = O.get_setting
    monkeypatch.setattr(O, "get_setting", lambda key, default=None: None if key == O.BACKFILL_SETTING else real_get(key, default))
    from app.db import set_setting
    set_setting(O.BACKFILL_SETTING, '{"run": "other", "ids": [], "started_at": "x"}')   # сосед успел записать свою
    assert O.start_backfill([aid]) == "busy" and not calls


def test_progress_done_when_nothing_left_but_end_not_written(seller, monkeypatch):
    from app.db import PROCESS_OWNER
    from datetime import datetime
    _no_live_running()
    fake_ai(monkeypatch, REFUSE)
    O.start_backfill([mk_chat(seller["op"], seller["uid"])])
    _bf_set(finished_at=None, owner=PROCESS_OWNER, beat=datetime.now().isoformat())   # конец не записался
    assert O.backfill_progress()["state"] == "done"


def test_redo_wakes_seller_note(seller, monkeypatch):
    """«Определить заново» в конце будит вывод ИИ по загрузке — и при ошибке исхода."""
    from app.services import seller_notes
    aid = mk_chat(seller["op"], seller["uid"])
    woke = []
    monkeypatch.setattr(seller_notes, "wake", lambda a: woke.append(a))
    fake_ai(monkeypatch, REFUSE, [])
    assert O.redo_outcome(aid) is True
    assert woke == [aid]
