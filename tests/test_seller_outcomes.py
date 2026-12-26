"""«Исходы и причины» на странице продажника, набор «успешные и неуспешные», собранный сам,
и переезд «Причин» и «Наборов» в раздел «Продажники» (переписки выдуманные, ИИ не вызывается)."""
from fastapi.testclient import TestClient

from app import errors
from app.db import create_user, ensure_operator, get_conn, get_set, set_item_ids, set_outcome_user
from app.main import app
from app.services import outcome_sets as S
from app.services import seller_outcomes as SO
from tests.conftest import extract_csrf, login_client
from tests.test_features_nov import _uniq
from tests.test_seller_tags import _seller_chat


def _base_admin(op=None):
    """Админ с галочкой «База продажников», привязан к оператору — видит свои загрузки."""
    name = _uniq("so_user")
    uid = create_user(name, "testpass12345", role="admin", operator_id=op or ensure_operator(_uniq("so_bound")))
    with get_conn() as conn:
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (uid,))
    return {"uid": uid, "client": login_client(TestClient(app), name, "testpass12345")}


def _mark(aid, outcome, uid):
    reason = {"bought": "trust", "refused": "no_money", "ghosted": "other"}.get(outcome, "")
    set_outcome_user(aid, {"outcome": outcome, "reason_code": reason, "reason": ""}, uid)


def _seller_with(u, outcomes):
    """Продажник с разобранными переписками (страница продажника) и отмеченными исходами. → (op, [aid…])."""
    first = _seller_chat(uploaded_by=u["uid"])
    with get_conn() as conn:
        op = conn.execute("SELECT operator_id FROM analyses WHERE id = ?", (first,)).fetchone()[0]
    ids = [first] + [_seller_chat(uploaded_by=u["uid"], operator_id=op) for _ in outcomes[1:]]
    for aid, oc in zip(ids, outcomes):
        _mark(aid, oc, u["uid"])
    return op, ids


def _row(i, outcome):
    return {"id": i, "has_text": 1, "e": {"state": "ok", "outcome": outcome, "reason_code": ""}}


def test_pick_alternates_and_fits_text_budget(monkeypatch):
    rows = [_row(1, "bought"), _row(2, "bought"), _row(3, "bought"), _row(4, "refused"), _row(5, "ghosted"),
            _row(6, "unclear")]
    got = [r["id"] for r in SO.pick_for_set(rows, {})]
    assert got == [1, 4, 2, 5, 3]                           # по очереди, свежие первыми; «не ясно» не идёт
    monkeypatch.setattr(S, "TEXT_MAX", 100)
    got = [r["id"] for r in SO.pick_for_set(rows, {1: 60, 4: 60, 2: 30, 5: 5, 3: 5})]
    assert got == [1, 2, 5, 3]                             # длинная 4 не влезла — взяли покороче
    monkeypatch.setattr(S, "SET_MAX", 2)
    assert [r["id"] for r in SO.pick_for_set(rows, {})] == [1, 4]


def test_set_problem_needs_both_sides():
    assert SO.set_problem([_row(1, "bought"), _row(2, "bought"), _row(3, "bought"), _row(4, "refused")]) == ""
    msg = SO.set_problem([_row(1, "bought")] * 5)
    assert msg == errors.SELLER_SET_FEW.format(need=S.RUN_MIN, ok=5, bad=0)


def test_seller_page_block_and_compare_set():
    u = _base_admin()
    op, ids = _seller_with(u, ["bought", "bought", "refused", "ghosted", "unclear"])
    c = u["client"]
    page = c.get(f"/sellers/{op}").text
    assert "Исходы и причины" in page and "Сравнить успешные и неуспешные" in page
    assert f"/sellers/reasons?op={op}&show=buy#list" in page             # счётчик ведёт к списку с правкой исхода
    assert f'action="/sellers/{op}/compare-set"' in page
    token = extract_csrf(page)
    r = c.post(f"/sellers/{op}/compare-set", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/compare/sets/")
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    assert set(set_item_ids(sid)) == set(ids[:4]) and get_set(sid)["owner_id"] == u["uid"]   # без «не ясно»
    # тот же состав — тот же набор, без копий
    r = c.post(f"/sellers/{op}/compare-set", data={"csrf_token": token}, follow_redirects=False)
    assert r.headers["location"] == f"/compare/sets/{sid}"
    page = c.get(f"/sellers/{op}").text
    assert "Прошлые сравнения" in page and f"/compare/sets/{sid}" in page
    set_page = c.get(f"/compare/sets/{sid}").text
    assert f'href="/sellers/{op}#outcomes"' in set_page                  # назад — к продажнику


def test_compare_set_too_few_explains():
    u = _base_admin()
    op, _ = _seller_with(u, ["bought", "bought"])
    c = u["client"]
    page = c.get(f"/sellers/{op}").text
    assert f'action="/sellers/{op}/compare-set"' not in page             # кнопки нет — причина словами
    assert "Сравнивать пока не с чем" in page
    r = c.post(f"/sellers/{op}/compare-set", data={"csrf_token": extract_csrf(page)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/sellers/{op}#outcomes"     # текст — не в адресе
    assert "Сравнивать пока не с чем" in c.get(r.headers["location"]).text


def test_foreign_uploads_not_in_block_or_set():
    """Не главный админ видит и собирает только свои загрузки — как на странице причин."""
    u, other = _base_admin(), _base_admin()
    op, _ = _seller_with(u, ["bought", "refused", "bought", "refused"])
    blk = SO.block({"id": other["uid"], "role": "admin", "operator_id": 1}, op)
    assert blk["n"] == 0 and blk["problem"]


def test_old_urls_redirect_and_access():
    u = _base_admin()
    r = u["client"].get("/compare/reasons?op=5&days=30", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/sellers/reasons?op=5&days=30"
    page = u["client"].get("/sellers/reasons").text
    assert "Причины отказов и покупок" in page and 'aria-current="page">Причины отказов и покупок' in page
    assert 'href="/sellers"' in u["client"].get("/sellers").text
    r = u["client"].get("/compare/sets", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/sellers"
    # без «Базы продажников» раздел закрыт
    name = _uniq("so_op")
    create_user(name, "testpass12345", role="operator", operator_id=ensure_operator(_uniq("so_op")))
    oc = login_client(TestClient(app), name, "testpass12345")
    assert oc.get("/sellers/reasons").status_code == 403
    assert oc.post("/sellers/1/compare-set", data={"csrf_token": extract_csrf(oc.get("/compare").text)},
                   follow_redirects=False).status_code == 403
    # без доступа к продажникам список наборов ведёт в «Сравнение», а не на «нет доступа»
    r = oc.get("/compare/sets", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/compare"
    # в «Сравнении» вкладок больше нет — только «Две переписки»
    assert "/compare/sets" not in u["client"].get("/compare").text
