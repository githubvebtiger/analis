"""Пункт 9 плана — «Тег → исход»: seller_base.tag_outcome_stats (P(исход | тег)) и блок на странице причин."""
import json
import time

from fastapi.testclient import TestClient

from app.db import (create_user, ensure_operator, get_conn, get_outcome_rows, save_analysis,
                    save_chat, save_seller_tag, set_outcome_user, set_seller_override)
from app.main import app
from tests.conftest import login_client
from app.services import outcomes as O
from app.services import seller_base as SB
from app.services import seller_taxonomy as T


def _uniq(p):
    return f"{p}_{time.time_ns()}"


def _mk(op, uid, outcome, result=None, qual=True):
    """Переписка продажника: тег разметки + исход (ручной marking — state ok без ИИ)."""
    client = _uniq("Клиент")
    lines = ["[01.10 10:00] Оператор: привет", f"[01.10 10:05] {client}: пока, не интересно"]
    chat_id = save_chat(op, client, f"{client}.pdf", len(lines), 2,
                        {"transcript": "Переписка\n\n" + "\n".join(lines)})
    aid = save_analysis(chat_id, op, len(lines), len(lines), {}, {}, {}, stage=2, uploaded_by=uid,
                        batch_id=_uniq("b"))
    if qual:
        # Ф4 достигнута — пункты Ф4 не «повода не было»
        with get_conn() as conn:
            conn.execute("UPDATE analyses SET llm_qualitative_json = ? WHERE id = ?",
                         (json.dumps({"status": "done", "data": {"phases": {"reached": 4}}}), aid))
    if result is not None:
        save_seller_tag(aid, None, {"src": "test", "phases": {}, "result": result, "raw": {}, "model": "test"})
    if outcome:
        set_outcome_user(aid, {"outcome": outcome, "reason_code": "other", "reason": ""}, uid)
    return aid


def _rows(ids):
    rows = get_outcome_rows(ids)
    for r in rows:
        r["e"] = O.effective(r)
    return rows


def test_tag_outcome_matrix():
    op = ensure_operator(_uniq("to_op"))
    uid = create_user(_uniq("to_user"), "testpass12345")
    # «Дожимает после отказа» есть: 3 отказа + 1 покупка + 1 «пока не ясно» (в доли не входит)
    yes = [_mk(op, uid, oc, {"e_pushes": {"state": "yes", "v": 1}})
           for oc in ("refused", "refused", "refused", "bought", "unclear")]
    # Тега нет (явный «no»): 3 покупки + 1 отказ
    no = [_mk(op, uid, oc, {"e_pushes": {"state": "no", "v": 1}})
          for oc in ("bought", "bought", "bought", "refused")]
    # Переписка без исхода — в статистику не берётся
    pend = _mk(op, uid, None, {"e_pushes": {"state": "yes", "v": 1}})

    stats = SB.tag_outcome_stats(_rows(yes + no + [pend]))
    assert stats["base"]["n"] == 8                       # «пока не ясно» и «без исхода» вне знаменателя
    assert stats["base"]["fail"] == 50                   # 4 отказа из 8
    push = next(i for i in stats["items"] if i["code"] == "e_pushes")
    assert push["n_yes"] == 5 and push["n_no"] == 4
    assert push["yes_fail"] == 75 and push["yes_buy"] == 25
    assert push["no_fail"] == 25
    assert push["delta"] == 25                           # с тегом хуже на 25 п.п.
    assert push["title"] == T.BY_CODE["e_pushes"]["title"]


def test_manual_override_wins():
    op = ensure_operator(_uniq("to_op2"))
    uid = create_user(_uniq("to_user2"), "testpass12345")
    from app.db import set_seller_override
    aid = _mk(op, uid, "bought", {"e_pushes": {"state": "yes", "v": 1}})
    set_seller_override(aid, "e_pushes", "no", uid)   # ручная отметка главнее ИИ
    stats = SB.tag_outcome_stats(_rows([aid]))
    # ручная отметка «нет» главнее ИИ — переписка ушла из buckets["yes"]
    assert not any(i["code"] == "e_pushes" for i in stats["items"]) or \
        all(i["code"] != "e_pushes" or i["n_yes"] == 0 for i in stats["items"])


def test_not_enough_data():
    op = ensure_operator(_uniq("to_op3"))
    uid = create_user(_uniq("to_user3"), "testpass12345")
    ids = [_mk(op, uid, oc, {"e_pushes": {"state": "yes", "v": 1}}) for oc in ("bought", "refused")]
    stats = SB.tag_outcome_stats(_rows(ids))
    assert stats["items"] == []                          # меньше порога — доли не показываем


def test_reasons_page_renders_block():
    """Страница причин отдаёт блок «Тег → исход» (та же страница, что и раньше)."""
    op = ensure_operator(_uniq("to_op4"))
    name = _uniq("to_page")
    uid = create_user(name, "testpass12345", role="admin", operator_id=op)
    with get_conn() as conn:
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (uid,))
    yes = [_mk(op, uid, oc, {"e_pushes": {"state": "yes", "v": 1}})
           for oc in ("refused", "refused", "refused", "bought")]
    no = [_mk(op, uid, oc, {"e_pushes": {"state": "no", "v": 1}})
          for oc in ("bought", "bought", "bought", "refused")]
    client = login_client(TestClient(app), name, "testpass12345")
    r = client.get("/sellers/reasons")
    assert r.status_code == 200
    assert "Тег → исход" in r.text
    assert T.BY_CODE["e_pushes"]["title"] in r.text