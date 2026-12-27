"""Блок «Что было не так в отказах» на странице причин: seller_base.fail_patterns и фильтр переписок по пункту."""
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


ERR, STR = "e_pushes", "s_warm"


def _res(err, strong):
    return {ERR: {"state": err, "v": 1}, STR: {"state": strong, "v": 1}}


def _seller():
    return ensure_operator(_uniq("to_op")), create_user(_uniq("to_user"), "testpass12345")


def _item(xs, code):
    return next((x for x in xs if x["code"] == code), None)


def test_few_buys_no_comparison():
    """Одна покупка — не с чем сравнивать: только доли среди отказов; «пока не ясно», «без исхода» и неразмеченные не в счёт."""
    op, uid = _seller()
    bad = [_mk(op, uid, oc, _res("yes", "no")) for oc in ("refused", "refused", "ghosted")]
    ok = [_mk(op, uid, "refused", _res("no", "yes")) for _ in range(2)]
    rest = [_mk(op, uid, "bought", _res("no", "yes")), _mk(op, uid, "unclear", _res("yes", "no")),
            _mk(op, uid, None, _res("yes", "no")), _mk(op, uid, "refused")]
    p = SB.fail_patterns(_rows(bad + ok + rest))
    assert (p["fail_n"], p["buy_n"], p["compare"]) == (5, 1, False)
    e, m = _item(p["errors"], ERR), _item(p["missing"], STR)
    for x in (e, m):                                     # ошибка была / сильной стороны не было — в тех же трёх
        assert (x["n"], x["of"], x["pct"], x["buy"]) == (3, 5, 60, None) and x["ids"] == sorted(bad)
    assert e["title"] == T.BY_CODE[ERR]["title"]


def test_enough_buys_compares():
    op, uid = _seller()
    ids = [_mk(op, uid, "refused", _res("yes", "no")) for _ in range(4)] + [_mk(op, uid, "refused", _res("no", "no"))]
    ids += [_mk(op, uid, "bought", _res("yes" if i == 0 else "no", "no")) for i in range(5)]
    p = SB.fail_patterns(_rows(ids))
    assert p["compare"] and _item(p["errors"], ERR)["buy"]["pct"] == 20 and _item(p["errors"], ERR)["pct"] == 80
    assert _item(p["missing"], STR)["buy"]["pct"] == 100


def test_manual_override_wins():
    op, uid = _seller()
    ids = [_mk(op, uid, "refused", _res("yes", "yes")) for _ in range(5)]
    set_seller_override(ids[0], ERR, "no", uid)          # ручная отметка главнее ИИ
    x = _item(SB.fail_patterns(_rows(ids))["errors"], ERR)
    assert x["n"] == 4 and ids[0] not in x["ids"]


def test_reminders_counted_by_code(monkeypatch):
    """Частые напоминания считает код — они тоже ошибка отказа; но переписка без разметки в счёт не идёт."""
    import src.reminders
    op, uid = _seller()
    ids = [_mk(op, uid, "refused", _res("no", "yes")) for _ in range(5)]
    raw = [_mk(op, uid, "refused"), _mk(op, uid, "bought")]
    with get_conn() as conn:
        conn.executemany("UPDATE analyses SET full_analysis_json = ? WHERE id = ?",
                         [(json.dumps({"results": [{"metrics": {}}]}), i) for i in ids + raw])
    monkeypatch.setattr(src.reminders, "reminders", lambda text, ref: {"errors": [{"label": "рано", "when": ["01.10"]}]})
    p = SB.fail_patterns(_rows(ids + raw))
    x = _item(p["errors"], "e_reminders")
    assert (p["fail_n"], p["buy_n"]) == (5, 0) and (x["n"], x["of"]) == (5, 5)


def test_not_enough_data():
    op, uid = _seller()
    assert SB.fail_patterns([]) is None
    assert SB.fail_patterns(_rows([_mk(op, uid, "refused", _res("yes", "no")) for _ in range(4)])) is None
    one = [_mk(op, uid, "refused", _res("yes" if i == 0 else "no", "yes")) for i in range(5)]
    assert _item(SB.fail_patterns(_rows(one))["errors"], ERR) is None      # один случай — не «чаще всего»


def test_page_block_and_filter():
    op = ensure_operator(_uniq("to_op"))
    name = _uniq("to_page")
    uid = create_user(name, "testpass12345", role="admin", operator_id=op)
    with get_conn() as conn:
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (uid,))
    bad = [_mk(op, uid, "refused", _res("yes", "yes")) for _ in range(3)]
    ok = [_mk(op, uid, "refused", _res("no", "yes")) for _ in range(2)] + [_mk(op, uid, "bought", _res("no", "yes"))]
    c = login_client(TestClient(app), name, "testpass12345")
    r = c.get("/sellers/reasons")
    assert r.status_code == 200 and "Что было не так в отказах" in r.text and "Размеченная покупка пока одна" in r.text
    assert "3 из 5" in r.text and f"show=fail&tag={ERR}#list" in r.text
    r = c.get(f"/sellers/reasons?show=fail&tag={ERR}")
    table = r.text.split('id="list"')[1]
    assert "Была ошибка" in table
    assert all(f'href="/analysis/{i}" class="rs-name"' in table for i in bad)
    assert not any(f'href="/analysis/{i}" class="rs-name"' in table for i in ok)
    for q in ("tag=nope", f"show=buy&tag={ERR}"):        # чужой пункт или не та вкладка — без фильтра
        r = c.get(f"/sellers/reasons?{q}")
        assert r.status_code == 200 and "Была ошибка" not in r.text
