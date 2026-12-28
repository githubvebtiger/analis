"""Ссылки-пропуска для ИИ-агентов: кто создаёт, что видно, только просмотр, срок и отключение."""
import re
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from tests.test_features_nov import _uniq, _user      # первым: импорт приложения создаёт тестовую БД
from app.db import (
    delete_operator, ensure_operator, find_agent_link, get_conn, init_db, list_agent_links, save_analysis, save_chat,
    save_llm_qualitative,
)
from app.main import app
from app.services import agent_access as A
from tests.conftest import extract_csrf

SECRET = "тайная-фраза-клиента"


def _chat(op, client, stage=2, batch=None):
    text = f"Переписка: Оператор ↔ {client}\n\n[01.10 10:00] {client}: {SECRET}\n[01.10 10:05] Оператор: <script>alert(1)</script>"
    cid = save_chat(op, client, f"{client}.pdf", 2, 2, {"transcript": text})
    aid = save_analysis(cid, op, 2, 2, {"median": 300, "min": 300, "max": 300, "n": 1, "chars_op": 30, "chars_cl": 10}, {}, {},
                        full_analysis={"results": []}, stage=stage, uploaded_by=1, batch_id=batch or _uniq("b"))
    save_llm_qualitative(aid, "", "m", {
        "overall": 6.4, "continuation_chance": 4, "scale": 4, "client_type": SECRET, "scores": {"emotion": 7, "human": 6},
        "phases": {"f2": {"status": "achieved", "why": SECRET}, "f3": {"status": SECRET}}, "strengths": [f"{client}: {SECRET}"],
        "recommendations": [{"what": SECRET, "quote": SECRET}]})
    return aid


@pytest.fixture
def world():
    init_db()
    ops = [ensure_operator(_uniq("ag_op")) for _ in range(2)]
    names = [_uniq("КлиентАг") for _ in range(2)]
    aids = [_chat(o, n) for o, n in zip(ops, names)]
    adm = _user("admin")
    yield {"ops": ops, "names": names, "aids": aids, "adm": adm}
    for o in ops:
        delete_operator(o)


def _link(w, **kw):
    return f"/a/{A.create_link('бот', w['adm']['id'], **kw)}"


def _pages(w, base):
    return [f"{base}/"] + [f"{base}/operator/{o}" for o in w["ops"]] + [f"{base}/upload/{a}" for a in w["aids"]]


def test_numbers_link_hides_names_and_texts(world):
    c, base = TestClient(app), _link(world)
    for u in _pages(world, base):
        r = c.get(u)
        assert r.status_code == 200, u
        assert SECRET not in r.text and not any(n in r.text for n in world["names"])
        assert "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"
        assert r.headers["referrer-policy"] == "no-referrer" and "noindex" in r.headers["x-robots-tag"]
        assert "<script" not in r.text and "<form" not in r.text
    page = c.get(f"{base}/upload/{world['aids'][0]}").text
    assert f"Переписка №{world['aids'][0]}" in page and "6.4" in page and "пройдена" in page and "строгая" in page
    assert c.get(f"{base}/chat/{world['aids'][0]}").status_code == 404


def test_texts_link_shows_chat_safely(world):
    c, base = TestClient(app), _link(world, with_texts=True)
    page = c.get(f"{base}/chat/{world['aids'][0]}")
    assert page.status_code == 200 and SECRET in page.text and world["names"][0] in page.text
    assert "<script" not in page.text and "&lt;script&gt;" in page.text
    assert "script-src" not in page.headers["content-security-policy"] and "default-src 'none'" in page.headers["content-security-policy"]


def test_one_operator_link(world):
    c, base = TestClient(app), _link(world, operator_id=world["ops"][0], with_texts=True)
    (o1, o2), (a1, a2) = world["ops"], world["aids"]
    home = c.get(f"{base}/").text
    assert f"/operator/{o1}" in home and f"/operator/{o2}" not in home
    assert [c.get(f"{base}/{u}").status_code for u in (f"operator/{o1}", f"upload/{a1}", f"chat/{a1}")] == [200] * 3
    for u in (f"operator/{o2}", f"upload/{a2}", f"chat/{a2}"):
        r = c.get(f"{base}/{u}")
        assert r.status_code == 404 and world["names"][1] not in r.text


def test_link_gives_no_way_into_the_site(world):
    """Ключ работает только в своём разделе: сайт с ним остаётся закрытым, менять что-либо нельзя."""
    c, base = TestClient(app), _link(world, with_texts=True)
    c.get(f"{base}/")
    for u in ("/admin", "/analyses", "/statistics", f"/analysis/{world['aids'][0]}", "/admin/agents"):
        assert c.get(u, follow_redirects=False).status_code in (302, 401, 403), u
    from app.routers import agents
    routes = [r for r in agents.router.routes if r.path.startswith("/a/")]
    gets = [r for r in routes if r.methods <= {"GET", "HEAD"}]
    posts = [r for r in routes if "POST" in r.methods]
    # раздел остался только для просмотра, кроме единственного не-GET: живой разбор по коду
    assert len(gets) == 6 and [r.path for r in posts] == ["/a/{token}/live/analyze"]
    for u in _pages(world, base):
        for r in (c.post(u), c.delete(u), c.put(u)):
            assert r.status_code == 405 and "set-cookie" not in r.headers and "только для просмотра" in r.text


def test_wrong_addresses_stay_inside(world):
    """Ошибки и лишний «/» не выводят на сайт: без cookie, без адреса с другим портом, с теми же заголовками."""
    c, base = TestClient(app, raise_server_exceptions=False), _link(world, with_texts=True)
    big = "9" * 30
    for u in ("operator/abc", "nope", f"operator/{big}", f"upload/{big}", f"chat/{big}", "chat/²", "operator/-1"):
        r = c.get(f"{base}/{u}")
        assert r.status_code == 404 and "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store", u
        assert "/login" not in r.text
    r = c.get(f"{base}/operator/{world['ops'][0]}/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"{base}/operator/{world['ops'][0]}"


def test_key_is_masked_in_logs():
    import logging
    rec = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d', ("1.1.1.1", "GET", "/a/SECRETKEY/chat/5?x=1", "1.1", 200), None)
    assert A.MaskKeys().filter(rec) and rec.getMessage() == '1.1.1.1 - "GET /a/***/chat/5?x=1 HTTP/1.1" 200'
    assert A.mask_key("/a/SECRETKEY") == "/a/***" and A.mask_key("/analysis/5") == "/analysis/5"
    assert any(isinstance(f, A.MaskKeys) for f in logging.getLogger("uvicorn.access").filters)


def test_broken_row_does_not_close_the_section(world):
    import json
    conn = get_conn()
    conn.execute("UPDATE analyses SET metrics_json = ?, llm_qualitative_json = ?, outcome_user = ? WHERE id = ?",
                 ('{"chars_op": "x", "chars_cl": [1], "n": 1, "median": 60}',
                  '{"data": {"overall": Infinity, "scores": {"emotion": NaN}, "phases": {"f2": {"status": ["x"]}, "f3": 5}}}',
                  json.dumps({"outcome": ["bought"]}), world["aids"][0]))
    conn.commit()
    conn.close()
    c, base = TestClient(app), _link(world)
    for u in (f"{base}/", f"{base}/upload/{world['aids'][0]}"):
        r = c.get(u)
        assert r.status_code == 200 and "inf" not in r.text.split("</style>")[1] and ">nan<" not in r.text


def test_expired_revoked_wrong_and_orphan_links(world):
    c = TestClient(app)

    def closed(base):
        for u in _pages(world, base) + [base]:
            r = c.get(u, follow_redirects=False)
            assert r.status_code == 403 and "Ссылка не действует" in r.text and "КлиентАг" not in r.text
    closed("/a/" + "x" * 43)
    base = _link(world, term="1h")
    row = find_agent_link(A._hash(base[3:]))
    assert row["token_hash"] != base[3:] and timedelta(minutes=59) < datetime.fromisoformat(row["expires_at"]) - datetime.now() < timedelta(minutes=61)

    def sql(q, *a):
        conn = get_conn()
        conn.execute(q, a)
        conn.commit()
        conn.close()
    sql("UPDATE agent_links SET expires_at = ? WHERE id = ?", (datetime.now() - timedelta(seconds=1)).isoformat(), row["id"])
    closed(base)
    base = _link(world)
    sql("UPDATE users SET role = 'operator' WHERE id = ?", world["adm"]["id"])      # выдавший больше не админ
    closed(base)
    assert A.state(find_agent_link(A._hash(base[3:]))) == "no_owner"
    sql("UPDATE users SET role = 'admin' WHERE id = ?", world["adm"]["id"])
    assert c.get(f"{base}/").status_code == 200


def test_admin_creates_and_revokes(world):
    c = world["adm"]["client"]
    page = c.get("/admin/agents")
    assert page.status_code == 200 and re.search(r'value="1d" selected', page.text) and 'name="with_texts" value="1">' in page.text
    data = {"title": "Мой бот", "term": "1d", "operator_id": "", "csrf_token": extract_csrf(page.text)}
    r = c.post("/admin/agents", data=data, headers={"origin": "http://testserver:8082"})
    url = re.search(r'value="(http://testserver:8082/a/[\w-]{43}/)"', r.text)
    assert url and r.headers["cache-control"] == "no-store"
    path = url.group(1).split(":8082")[1]
    assert url.group(1) not in c.get("/admin/agents").text
    bot = TestClient(app)
    assert bot.get(path).status_code == 200
    link = next(x for x in list_agent_links() if x["title"] == "Мой бот" and x["created_by"] == world["adm"]["id"])
    assert link["uses"] == 1 and link["last_used_at"] and not link["with_texts"] and "token_hash" not in link
    assert "http://evil.example" not in c.post("/admin/agents", data=data, headers={"origin": "http://evil.example"}).text
    assert "Ссылка не создана" in c.post("/admin/agents", data={**data, "operator_id": "999999"}).text
    c.post(f"/admin/agents/{link['id']}/revoke", data={"csrf_token": data["csrf_token"]})
    assert bot.get(path).status_code == 403


def test_only_main_admin(world):
    for u in (_user("operator", world["ops"][0]), _user("admin", world["ops"][0])):
        assert u["client"].get("/admin/agents").status_code == 403
        tok = extract_csrf(u["client"].get("/my").text) if u["client"].get("/my").status_code == 200 else ""
        n = len(list_agent_links())
        assert u["client"].post("/admin/agents", data={"title": "x", "csrf_token": tok}).status_code == 403
        assert len(list_agent_links()) == n
    assert TestClient(app).get("/admin/agents", follow_redirects=False).status_code == 302
