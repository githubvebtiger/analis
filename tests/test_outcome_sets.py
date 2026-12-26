"""Наборы переписок продажника и их разбор ИИ."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.db import (add_set_items, create_set, create_user, delete_analysis, delete_batch, delete_set,
                    ensure_operator, get_set, list_sets, remove_set_item, rename_set, set_item_ids)
from app.main import app
from app.services import outcome_sets as S
from tests.conftest import extract_csrf, login_client
from tests.test_outcomes import _uniq, fake_ai, mk_chat, REFUSE


@pytest.fixture(autouse=True)
def _sync_jobs(monkeypatch):
    """Фоновые задачи (исходы при добавлении в набор) — сразу и в этом потоке: без гонок с тестом."""
    from app import jobs
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])


@pytest.fixture
def owner():
    op = ensure_operator(_uniq("set_op"))
    name = _uniq("set_user")
    uid = create_user(name, "testpass12345", role="operator", operator_id=op)
    return {"op": op, "uid": uid, "client": login_client(TestClient(app), name, "testpass12345")}


def test_set_crud_and_limit(owner):
    sid = create_set("Ноябрь", owner["uid"])
    assert get_set(sid)["title"] == "Ноябрь" and get_set(sid)["owner_id"] == owner["uid"]
    ids = [mk_chat(owner["op"], owner["uid"]) for _ in range(21)]
    assert add_set_items(sid, ids) == 20 and len(set_item_ids(sid)) == 20     # больше 20 не кладём
    assert add_set_items(sid, ids[:3]) == 0                                    # повторно — не дублируем
    remove_set_item(sid, ids[0])
    assert len(set_item_ids(sid)) == 19
    rename_set(sid, "Декабрь")
    assert get_set(sid)["title"] == "Декабрь"
    assert sid in [s["id"] for s in list_sets(owner["uid"])] and sid in [s["id"] for s in list_sets(None)]
    assert sid not in [s["id"] for s in list_sets(owner["uid"] + 100000)]
    delete_set(sid)
    assert get_set(sid) is None and set_item_ids(sid) == []


def test_deleting_chat_removes_it_from_sets(owner):
    sid = create_set("x", owner["uid"])
    a, b = mk_chat(owner["op"], owner["uid"]), mk_chat(owner["op"], owner["uid"])
    add_set_items(sid, [a, b])
    delete_analysis(a)
    assert set_item_ids(sid) == [b]
    delete_batch(b)
    assert set_item_ids(sid) == []


def test_access_rules(owner):
    sid = create_set("x", owner["uid"])
    s = get_set(sid)
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    stranger = {"id": owner["uid"] + 100000, "role": "operator", "operator_id": owner["op"]}
    main_admin = {"id": -1, "role": "admin", "operator_id": None}
    assert S.can_view(me, s) and S.can_edit_items(me, s)
    assert not S.can_view(stranger, s)
    assert S.can_view(main_admin, s) and not S.can_edit_items(main_admin, s)


def test_add_only_own_seller_chats(owner):
    sid = create_set("x", owner["uid"])
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    mine = mk_chat(owner["op"], owner["uid"])
    stage1 = mk_chat(owner["op"], owner["uid"], stage=1)
    foreign = mk_chat(owner["op"], 999999)
    res = S.add_chats(me, get_set(sid), [mine, stage1, foreign, 10 ** 9])
    assert res == {"added": 1, "skipped": 3, "full": False} and set_item_ids(sid) == [mine]


def test_non_owner_cannot_add(owner):
    sid = create_set("x", owner["uid"])
    mine = mk_chat(owner["op"], owner["uid"])
    main_admin = {"id": -1, "role": "admin", "operator_id": None}
    res = S.add_chats(main_admin, get_set(sid), [mine])
    assert res["added"] == 0 and set_item_ids(sid) == []


def test_add_chats_full_flag(owner):
    sid = create_set("x", owner["uid"])
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    ids = [mk_chat(owner["op"], owner["uid"]) for _ in range(21)]
    res = S.add_chats(me, get_set(sid), ids)
    assert res["added"] == 20 and res["full"] is True


def test_set_rows_counts_and_picker(owner, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    sid = create_set("x", owner["uid"])
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    a = mk_chat(owner["op"], owner["uid"])
    b = mk_chat(owner["op"], owner["uid"])
    assert {a, b} <= {r["id"] for r in S.picker_rows(me, sid)}
    assert {r["id"] for r in S.picker_rows(me, sid) if r["uploaded_by"] != owner["uid"]} == set()
    S.add_chats(me, get_set(sid), [a])                 # при добавлении исход определяется
    row, = S.set_rows(sid)
    assert row["id"] == a and row["e"]["outcome"] == "refused"
    s, = S.with_counts([get_set(sid)])
    assert (s["ok"], s["fail"], s["other"]) == (0, 1, 0)
    assert a not in [r["id"] for r in S.picker_rows(me, sid)]


def _post(c, url, data, page="/compare"):
    token = extract_csrf(c.get(page).text)
    return c.post(url, data={"csrf_token": token, **data}, follow_redirects=False)


def test_delete_set_removes_reports(owner):
    from app.db import _db
    sid = create_set("x", owner["uid"])
    with _db() as c:
        c.execute("INSERT INTO outcome_set_reports (set_id, status) VALUES (?, 'done')", (sid,))
    delete_set(sid)
    with _db() as c:
        assert c.execute("SELECT COUNT(*) FROM outcome_set_reports WHERE set_id = ?", (sid,)).fetchone()[0] == 0


def test_operator_admin_does_not_see_foreign_set(owner):
    s = get_set(create_set("x", owner["uid"]))
    op_admin = {"id": owner["uid"] + 5, "role": "admin", "operator_id": owner["op"]}
    assert not S.can_view(op_admin, s) and not S.can_edit_items(op_admin, s)


def test_ownerless_set(owner):
    sid = create_set("x", owner["uid"])
    from app.db import _db
    with _db() as c:
        c.execute("UPDATE outcome_sets SET owner_id = NULL WHERE id = ?", (sid,))
    s = get_set(sid)
    main_admin = {"id": -1, "role": "admin", "operator_id": None}
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    anon = {"id": None, "role": "operator", "operator_id": 1}
    assert S.can_view(main_admin, s) and not S.can_edit_items(main_admin, s)
    assert not S.can_view(me, s) and not S.can_edit_items(me, s) and not S.can_edit_items(anon, s)


def test_delete_operator_orphans_sets(owner):
    from app.db import delete_operator
    sid = create_set("x", owner["uid"])
    assert get_set(sid)["owner_name"]
    assert delete_operator(owner["op"])
    s = get_set(sid)
    assert s and s["owner_id"] is None and s["owner_name"]
    new_op = ensure_operator(_uniq("set_op2"))
    from app.db import _db
    with _db() as c:     # пользователь, которому достался бы тот же id
        c.execute("INSERT INTO users (id, username, hashed_password, role, operator_id) VALUES (?, ?, 'x', 'operator', ?)",
                  (owner["uid"], _uniq("reuse"), new_op))
    newbie = {"id": owner["uid"], "role": "operator", "operator_id": new_op}
    assert not S.can_view(newbie, s)
    delete_set(sid)


def test_add_chats_skips_ai_for_known_outcome(owner, monkeypatch):
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    sid = create_set("x", owner["uid"])
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    a = mk_chat(owner["op"], owner["uid"])
    S.add_chats(me, get_set(sid), [a])
    n = len(calls)
    assert n >= 1
    remove_set_item(sid, a)
    S.add_chats(me, get_set(sid), [a])
    assert len(calls) == n


def test_main_admin_adds_foreign_chat_to_own_set(owner):
    main_admin = {"id": -1, "role": "admin", "operator_id": None}
    sid = create_set("x", None)
    s = get_set(sid)
    foreign = mk_chat(owner["op"], owner["uid"])
    # владелец None: менять никому; набор админа — с owner_id равным его id
    assert S.add_chats(main_admin, s, [foreign])["added"] == 0
    from app.db import _db
    with _db() as c:
        c.execute("UPDATE outcome_sets SET owner_id = -1 WHERE id = ?", (sid,))
    assert S.add_chats(main_admin, get_set(sid), [foreign])["added"] == 1
    assert foreign in [r["id"] for r in S.set_rows(sid)]
    assert S.picker_rows(main_admin, sid) is not None


def test_add_set_items_skips_missing_and_stage1(owner):
    sid = create_set("x", owner["uid"])
    ok, st1 = mk_chat(owner["op"], owner["uid"]), mk_chat(owner["op"], owner["uid"], stage=1)
    assert add_set_items(sid, [ok, st1, 10 ** 9]) == 1 and set_item_ids(sid) == [ok]


def test_create_add_remove_via_pages(owner, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    c = owner["client"]
    r = c.get("/compare/sets", follow_redirects=False)          # список переехал к продажникам; оператору — «Сравнение»
    assert r.status_code == 302 and r.headers["location"] == "/compare"
    r = _post(c, "/compare/sets", {"title": "  "})
    assert r.status_code == 303 and r.headers["location"] == "/compare"     # оператор — без доступа к продажникам
    r = _post(c, "/compare/sets", {"title": "Ноябрь"})
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    a, b = mk_chat(owner["op"], owner["uid"], client="Аркадий"), mk_chat(owner["op"], owner["uid"], client="Борис")
    page = c.get(f"/compare/sets/{sid}").text
    assert "Ноябрь" in page and "Аркадий" in page                         # в выборе «Добавить переписки»
    token = extract_csrf(page)
    # httpx 0.28: список пар в data теряется — только словарь со списком
    r = c.post(f"/compare/sets/{sid}/add", data={"csrf_token": token, "ids": [str(a), str(b)]},
               follow_redirects=False)
    assert r.status_code == 303 and set(set_item_ids(sid)) == {a, b}
    page = c.get(f"/compare/sets/{sid}").text
    assert "Нет денег сейчас" in page
    _post(c, f"/compare/sets/{sid}/remove", {"aid": str(a)}, page=f"/compare/sets/{sid}")
    assert set_item_ids(sid) == [b]
    _post(c, f"/compare/sets/{sid}/rename", {"title": "Декабрь"}, page=f"/compare/sets/{sid}")
    assert get_set(sid)["title"] == "Декабрь"
    _post(c, f"/compare/sets/{sid}/delete", {}, page=f"/compare/sets/{sid}")
    assert get_set(sid) is None


def test_foreign_set_hidden_and_admin_read_only(owner):
    sid = create_set("Чужой набор", owner["uid"])
    name = _uniq("stranger")
    create_user(name, "testpass12345", role="operator", operator_id=owner["op"])
    other = login_client(TestClient(app), name, "testpass12345")
    assert other.get(f"/compare/sets/{sid}").status_code == 404
    assert "Чужой набор" not in other.get("/compare/sets").text
    adm = _uniq("adm")
    create_user(adm, "testpass12345", role="admin")
    ac = login_client(TestClient(app), adm, "testpass12345")
    page = ac.get(f"/compare/sets/{sid}").text
    assert "Чужой набор" in page and f"/compare/sets/{sid}/add" not in page
    mine = mk_chat(owner["op"], owner["uid"])
    assert _post(ac, f"/compare/sets/{sid}/add", {"ids": str(mine)}, page=f"/compare/sets/{sid}").status_code == 403


# --- Загрузка в набор (to_set) ---

def _upload_to_set(c, op_name, paths, sid, stage="2", extra=None):
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    files = [("files", (p.name, p.read_bytes(), "application/json")) for p in paths]
    data = {"operator_name": op_name, "stage": stage, "to_set": str(sid), **(extra or {})}
    return c.post("/analyze", files=files, headers=csrf, follow_redirects=False, data=data)


def test_upload_into_set(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_analyses_for_operator, get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    sid = create_set("Загрузка", uid)
    p1, p2 = create_telegram_json("Первый"), create_telegram_json("Второй")
    # Роль из формы игнорируется — в наборе только продажник
    r = _upload_to_set(c, test_operator["name"], [p1], sid, stage="1")
    assert r.status_code == 303 and r.headers["location"].startswith(f"/compare/sets/{sid}")
    a1, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    assert set_item_ids(sid) == [a1]
    # Повтор того же файла + новый: старый уже загружен — в набор без дубля, новый — сохранён
    r = _upload_to_set(c, test_operator["name"], [p1, p2], sid)
    assert r.headers["location"].startswith(f"/compare/sets/{sid}") and "existing" not in r.headers["location"]
    assert len(get_analyses_for_operator(test_operator["id"], 10)) == 2 and len(set_item_ids(sid)) == 2
    # Все уже загружены — снова на страницу набора, а не ошибка
    r = _upload_to_set(c, test_operator["name"], [p1], sid)
    assert r.headers["location"].startswith(f"/compare/sets/{sid}") and "error=" not in r.headers["location"]
    # Вместе с add_to — ошибка
    r = _upload_to_set(c, test_operator["name"], [p2], sid, extra={"add_to": str(a1)})
    assert "error=" in r.headers["location"] and f"to_set={sid}" in r.headers["location"]


def test_upload_into_set_stage1_duplicate_and_form(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_analyses_for_operator, get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    sid = create_set("Набивщик", uid)
    p = create_telegram_json("Набивщиков")
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    c.post("/analyze", files=[("files", (p.name, p.read_bytes(), "application/json"))], headers=csrf,
           follow_redirects=False, data={"operator_name": test_operator["name"], "stage": "1"})
    assert len(get_analyses_for_operator(test_operator["id"], 10)) == 1
    r = _upload_to_set(c, test_operator["name"], [p], sid)
    assert "stage1=1" in r.headers["location"] and set_item_ids(sid) == []
    # Форма загрузки: свой набор — виден, чужой — нет
    foreign = create_set("Чужой", uid + 100000)
    assert "Переписки попадут в набор" in c.get(f"/upload?to_set={sid}").text
    assert "Переписки попадут в набор" not in c.get(f"/upload?to_set={foreign}").text


def test_upload_into_foreign_or_full_set(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    foreign = create_set("Чужой", uid + 100000)
    r = _upload_to_set(c, test_operator["name"], [create_telegram_json("Ч")], foreign)
    assert "error=" in r.headers["location"]
    full = create_set("Полный", uid)
    add_set_items(full, [mk_chat(test_operator["id"], uid) for _ in range(19)])
    r = _upload_to_set(c, test_operator["name"], [create_telegram_json("Х1"), create_telegram_json("Х2")], full)
    assert "error=" in r.headers["location"] and len(set_item_ids(full)) == 19     # ничего не сохранено


# --- Исправления по ревью части C ---

def _form_post(c, url, data=None):
    d = {"csrf_token": c.cookies.get("csrf_token"), **(data or {})}
    return c.post(url, data=d, headers={"X-CSRF-Token": c.cookies.get("csrf_token")}, follow_redirects=False)


def _admin(operator_id=None):
    name = _uniq("adm")
    create_user(name, "testpass12345", role="admin", operator_id=operator_id)
    return login_client(TestClient(app), name, "testpass12345")


def test_huge_set_id_everywhere(owner):
    c, big = owner["client"], "99999999999999999999"
    assert get_set(int(big)) is None
    assert c.get(f"/compare/sets/{big}").status_code == 404
    for tail in ("rename", "delete", "add", "remove"):
        r = _form_post(c, f"/compare/sets/{big}/{tail}", {"title": "x", "ids": "1", "aid": "1"})
        assert r.status_code == 404, tail
    assert c.get(f"/upload?to_set={big}").status_code == 200
    assert c.get(f"/upload?add_to={big}").status_code == 200
    sid = create_set("Свой", owner["uid"])
    assert _form_post(c, f"/compare/sets/{sid}/add", {"ids": big}).status_code == 303
    assert _form_post(c, f"/compare/sets/{sid}/remove", {"aid": big}).status_code == 303


def test_huge_to_set_in_analyze(client, test_operator, create_telegram_json, monkeypatch):
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    r = _upload_to_set(c, test_operator["name"], [create_telegram_json("Огромный")], "99999999999999999999")
    assert r.status_code == 303 and "error=" in r.headers["location"]


def test_notice_params_only_positive(owner):
    c = owner["client"]
    sid = create_set("Счётчики", owner["uid"])
    assert "уже были загружены" not in c.get(f"/compare/sets/{sid}?existing=-3&foreign=1e3&stage1=-1").text
    assert "другим пользователем" not in c.get(f"/compare/sets/{sid}?existing=-3&foreign=1e3").text
    assert "другим пользователем" in c.get(f"/compare/sets/{sid}?foreign=2").text


def test_rename_empty_shows_error(owner):
    from app import errors
    c = owner["client"]
    sid = create_set("Имя", owner["uid"])
    r = _form_post(c, f"/compare/sets/{sid}/rename", {"title": "   "})
    assert r.status_code == 303 and "error=" in r.headers["location"] and get_set(sid)["title"] == "Имя"
    assert errors.SET_TITLE_EMPTY in c.get(r.headers["location"]).text


def test_set_access_matrix(owner):
    sid = create_set("Чужой", owner["uid"])
    main = _admin()
    # главный админ: страница есть, менять состав нельзя (403), переименовать и удалить — можно
    page = main.get(f"/compare/sets/{sid}").text
    assert "Чужой" in page and f"/compare/sets/{sid}/add" not in page and f"/compare/sets/{sid}/remove" not in page
    a = mk_chat(owner["op"], owner["uid"])
    add_set_items(sid, [a])
    assert _form_post(main, f"/compare/sets/{sid}/remove", {"aid": str(a)}).status_code == 403
    assert set_item_ids(sid) == [a]
    assert _form_post(main, f"/compare/sets/{sid}/rename", {"title": "Новое"}).status_code == 303
    assert get_set(sid)["title"] == "Новое"
    # не-админ (чужой пользователь): 404
    name = _uniq("stranger")
    create_user(name, "testpass12345", role="operator", operator_id=owner["op"])
    other = login_client(TestClient(app), name, "testpass12345")
    assert _form_post(other, f"/compare/sets/{sid}/rename", {"title": "x"}).status_code == 404
    assert _form_post(other, f"/compare/sets/{sid}/delete").status_code == 404
    # админ с operator_id — не главный: 404 на странице и POST
    sub = _admin(owner["op"])
    assert sub.get(f"/compare/sets/{sid}").status_code == 404
    assert _form_post(sub, f"/compare/sets/{sid}/rename", {"title": "x"}).status_code == 404
    assert _form_post(sub, f"/compare/sets/{sid}/delete").status_code == 404
    # главный админ удаляет
    assert _form_post(main, f"/compare/sets/{sid}/delete").status_code == 303
    assert get_set(sid) is None


def test_set_without_owner_read_only(owner):
    sid = create_set("Без владельца", None)
    page = _admin().get(f"/compare/sets/{sid}").text
    assert "Без владельца" in page and f"/compare/sets/{sid}/add" not in page and f"/compare/sets/{sid}/remove" not in page


def test_upload_foreign_duplicate_and_existing_zero(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    p = create_telegram_json("Чужая загрузка")
    # тот же файл к этому оператору загрузил другой пользователь
    other_name = _uniq("other_up")
    create_user(other_name, "testpass12345", role="operator", operator_id=test_operator["id"])
    oc = login_client(TestClient(app), other_name, "testpass12345")
    csrf = {"X-CSRF-Token": oc.cookies.get("csrf_token")}
    oc.post("/analyze", files=[("files", (p.name, p.read_bytes(), "application/json"))], headers=csrf,
            follow_redirects=False, data={"operator_name": test_operator["name"], "stage": "2"})
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    sid = create_set("Чужой дубль", uid)
    r = _upload_to_set(c, test_operator["name"], [p], sid)
    assert "foreign=1" in r.headers["location"] and set_item_ids(sid) == []
    # свой файл, уже лежащий в наборе: existing = 0 (ничего не добавлено)
    p2 = create_telegram_json("Свой")
    _upload_to_set(c, test_operator["name"], [p2], sid)
    assert len(set_item_ids(sid)) == 1
    r = _upload_to_set(c, test_operator["name"], [p2], sid)
    assert "existing" not in r.headers["location"]


def test_upload_full_set_creates_nothing(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_analyses_for_operator, get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    full = create_set("Полный2", uid)
    add_set_items(full, [mk_chat(test_operator["id"], uid) for _ in range(20)])
    before = len(get_analyses_for_operator(test_operator["id"], 100))
    r = _upload_to_set(c, test_operator["name"], [create_telegram_json("Лишний")], full)
    assert "error=" in r.headers["location"]
    assert len(get_analyses_for_operator(test_operator["id"], 100)) == before
    assert "В наборе уже 20 переписок" in c.get(f"/upload?to_set={full}").text


def test_report_claim_save_history(owner):
    from app.db import claim_set_report, fail_set_report, get_set_reports, get_conn, save_set_report
    sid = create_set("x", owner["uid"])
    rid = claim_set_report(sid, owner["uid"])
    assert rid and claim_set_report(sid, owner["uid"]) is None        # идёт — второй не начинаем
    assert save_set_report(rid, {"summary": "ок"}, "claude-opus-5-5", "k1")
    rid2 = claim_set_report(sid, owner["uid"])
    assert fail_set_report(rid2, "сбой")
    reps = get_set_reports(sid)
    assert [r["status"] for r in reps] == ["error", "done"] and reps[1]["result"]["summary"] == "ок"
    rid3 = claim_set_report(sid, owner["uid"])
    with get_conn() as conn:
        conn.execute("UPDATE outcome_set_reports SET started_at = '2000-01-01T00:00:00' WHERE id = ?", (rid3,))
    assert get_set_reports(sid)[0]["status"] == "error"               # зависший — ошибка
    rid4 = claim_set_report(sid, owner["uid"])                         # и можно запустить снова
    assert rid4 and rid4 != rid3
    with get_conn() as conn:                                           # старая строка помечена прерванной
        old = conn.execute("SELECT status, error FROM outcome_set_reports WHERE id = ?", (rid3,)).fetchone()
    from app.db import SET_REPORT_INTERRUPTED
    assert old["status"] == "error" and old["error"] == SET_REPORT_INTERRUPTED
    # опоздавший результат перехваченного запуска не затирает ни его строку, ни новый захват
    assert not save_set_report(rid3, {"summary": "поздно"}, "m", "k")
    assert get_set_reports(sid)[0]["id"] == rid4 and get_set_reports(sid)[0]["status"] == "running"


def test_report_dead_owner_takeover(owner):
    from app.db import claim_set_report, get_set_reports, get_conn
    sid = create_set("x", owner["uid"])
    rid = claim_set_report(sid, owner["uid"])
    with get_conn() as conn:
        conn.execute("UPDATE outcome_set_reports SET owner = '0:99999999:1' WHERE id = ?", (rid,))
    assert get_set_reports(sid)[0]["status"] == "error"
    assert claim_set_report(sid, owner["uid"]) not in (None, rid)


def test_report_not_written_after_set_deleted(owner):
    from app.db import claim_set_report, fail_set_report, get_conn, save_set_report
    sid = create_set("x", owner["uid"])
    rid = claim_set_report(sid, owner["uid"])
    delete_set(sid)
    assert save_set_report(rid, {"summary": "ок"}, "m", "k") is False
    assert fail_set_report(rid, "сбой") is False
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM outcome_set_reports WHERE id = ?", (rid,)).fetchone()[0] == 0


def test_report_by_id_not_by_set_id(owner):
    """id набора переиспользуется: опоздавший разбор старого набора не попадает в новый."""
    from app.db import claim_set_report, fail_set_report, get_conn, get_set_reports, save_set_report
    sid = create_set("x", owner["uid"])
    old = claim_set_report(sid, owner["uid"])
    delete_set(sid)
    with get_conn() as conn:                                           # новый набор с тем же id
        conn.execute("INSERT INTO outcome_sets (id, title, owner_id, created_at, updated_at) VALUES (?, 'y', ?, 'a', 'a')",
                     (sid, owner["uid"]))
    new = claim_set_report(sid, owner["uid"])
    assert new and new != old
    assert not save_set_report(old, {"summary": "чужой"}, "m", "k") and not fail_set_report(old, "чужая")
    r = get_set_reports(sid)
    assert len(r) == 1 and r[0]["id"] == new and r[0]["status"] == "running" and r[0]["result"] is None


def test_delete_operator_cleans_set_items(owner):
    from app.db import delete_operator
    sid = create_set("x", owner["uid"])
    add_set_items(sid, [mk_chat(owner["op"], owner["uid"])])
    delete_operator(owner["op"])
    assert set_item_ids(sid) == [] and get_set(sid) is not None         # набор остаётся, состав очищен


def _init_in_proc(path, barrier_file, q):
    import os, time
    try:
        import app.db as d
        from pathlib import Path
        d.DB_PATH = Path(path)          # модуль мог импортироваться раньше (spawn тянет тестовый модуль)
        while not os.path.exists(barrier_file):
            time.sleep(0.001)
        d.init_db()
        q.put("ok")
    except BaseException as e:   # noqa
        import traceback; q.put(repr(e) + traceback.format_exc())


@pytest.mark.parametrize("attempt", range(5))
def test_init_db_migration_two_processes(tmp_path, attempt):
    """Два воркера одновременно поднимают БД со старой таблицей разборов (без AUTOINCREMENT)."""
    import multiprocessing as mp
    import sqlite3
    path = str(tmp_path / "old.db")
    ctx = mp.get_context("spawn")
    # Схема уже существует (как на боевой БД), таблица разборов — в старом виде без AUTOINCREMENT, одна строка
    q0 = ctx.Queue()
    p0 = ctx.Process(target=_init_in_proc, args=(path, str(tmp_path / "go0"), q0))
    open(tmp_path / "go0", "w").close()
    p0.start(); assert q0.get(timeout=60) == "ok"; p0.join(30)
    c = sqlite3.connect(path)
    c.execute("DROP TABLE outcome_set_reports")
    c.execute("CREATE TABLE outcome_set_reports (id INTEGER PRIMARY KEY, set_id INTEGER NOT NULL, status TEXT, "
              "result_json TEXT, src_key TEXT, model TEXT, error TEXT, owner TEXT, started_by INTEGER, "
              "started_at TEXT, created_at TEXT)")
    c.execute("CREATE INDEX idx_set_reports ON outcome_set_reports (set_id, id)")
    c.execute("INSERT INTO outcome_set_reports (set_id, status) VALUES (7, 'done')")
    c.commit(); c.close()
    barrier = str(tmp_path / "go")
    q = ctx.Queue()
    ps = [ctx.Process(target=_init_in_proc, args=(path, barrier, q)) for _ in range(2)]
    for p in ps:
        p.start()
    time.sleep(2)                       # оба импортировали модуль и ждут сигнала
    open(barrier, "w").close()
    res = [q.get(timeout=60) for _ in ps]
    for p in ps:
        p.join(30)
    assert res == ["ok", "ok"], res
    c = sqlite3.connect(path)
    assert "AUTOINCREMENT" in c.execute("SELECT sql FROM sqlite_master WHERE name='outcome_set_reports'").fetchone()[0]
    assert c.execute("SELECT id, set_id, status FROM outcome_set_reports").fetchall() == [(1, 7, "done")]
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'outcome_set_reports%'").fetchone()[0] == 1
    c.close()


# ── Разбор набора: вход, ответ, единые правила (задача 14) ───────────────────

from app import errors
from app.db import claim_set_report, get_conn, get_set_reports, save_llm_qualitative, set_outcome_user

LINES = {
    "s1": ["[01.10 10:00] Оператор: я сам так зашёл, рассказал про жену", "[01.10 10:05] Аня: ну давай, оплачу"],
    "s2": ["[01.10 10:00] Оператор: я сам так зашёл, рассказал про жену", "[01.10 10:05] Вика: беру"],
    "f1": ["[01.10 10:00] Оператор: ну так что, берёшь?", "[01.10 10:05] Гена: отстань"],
    "f2": ["[01.10 10:00] Оператор: ну так что, берёшь?", "[01.10 10:05] Дима: это развод, все вы такие"],
}


def _phases(stuck=3):
    """Готовый разбор продажника: Ф2 достигнута, Ф3 провал, Ф4 не дошли → _norm_phases: reached=3, stuck=3."""
    ph = {k: {"status": "achieved", "summary": "", "wins": [], "fails": []} for k in ("f2", "f3", "f4")}
    ph["f3"]["status"] = "failed"
    ph["f3"]["fails"] = ["Спорит вместо ответа на сомнение «это развод»", "Не разобрал страх потерять деньги",
                         "Третий провал — в выдержку не идёт"]
    ph["f4"]["status"] = "not_reached"      # иначе _norm_phases посчитает «дошли до Ф4»
    return {"overall": 6.0, "scores": {}, "strengths": ["Тёплое начало"], "weaknesses": ["Спорит с собеседником"],
            "phases": {"reached": stuck, **ph}}


def _mark(aid, outcome, code, uid, reason=""):
    set_outcome_user(aid, {"outcome": outcome, "reason_code": code, "reason": reason}, uid)


@pytest.fixture
def full_set(owner):
    """4 переписки: 2 «купил» (П1, П2), 2 «отказался» (П3 — с готовым разбором, П4 — без)."""
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    ids = {}
    for key, name in (("s1", "Аня"), ("s2", "Вика"), ("f1", "Гена"), ("f2", "Дима")):
        ids[key] = mk_chat(owner["op"], owner["uid"], client=name, lines=LINES[key])
        _mark(ids[key], "bought" if key[0] == "s" else "refused", "trust" if key[0] == "s" else "no_trust", owner["uid"])
    save_llm_qualitative(ids["f1"], "## Разбор", "m", _phases(3))
    sid = create_set("Полный", owner["uid"])
    S.add_chats(me, get_set(sid), list(ids.values()))
    assert set_item_ids(sid) == list(ids.values())
    return {"sid": sid, "ids": ids, "me": me}


AI_SET = {
    "summary": "Успешные начинаются с личной истории, в неуспешных давят.",
    "helps": [{"text": "Личная история перед предложением", "chats": ["П1", "П2", "П3"],
               "quote": "я сам так зашёл, рассказал про жену", "quote_chat": "П1"},
              {"text": "Разовое", "chats": ["П1"], "quote": "", "quote_chat": ""}],
    "hurts": [{"text": "Давит на решение", "chats": ["П3", "П4", "П9"], "quote": "ну так что, берёшь?", "quote_chat": "П3"}],
    "phases": {"f2": "Не дошли до целей", "f3": "Спорит вместо разбора сомнения", "f4": "Торопит"},
    "not_operator": [{"chat": "П4", "why": "Считает всё разводом с первых слов", "quotes": ["это развод, все вы такие"]},
                     {"chat": "П3", "why": "лишнее", "quotes": []}],
    "per_chat": [{"chat": "П1", "phase_lost": "f2", "reason": "Купил после истории", "blame": "client"},
                 {"chat": "П2", "phase_lost": "none", "reason": "Купил", "blame": "operator"},
                 {"chat": "П3", "phase_lost": "f2", "reason": "Давление", "blame": "operator"},
                 {"chat": "П4", "phase_lost": "f2", "reason": "Не верит", "blame": "client"}],
    "advice": {"do": ["Начинать с личной истории"], "dont": ["Торопить с решением"]},
}


def fake_ai_sets(monkeypatch, answer, calls=None):
    """Подмена вызова ИИ в сервисе наборов; ключ — только на время теста. Исходы (outcomes) звать нельзя."""
    from app.services import llm_usage
    from app.services import outcomes as O
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.delenv("ANTHROPIC_SET_MODEL", raising=False)

    def fake(system, user, tool, max_tokens=4000, model=None, **kw):
        if calls is not None:
            calls.append({"system": system, "user": user, "tool": tool, "model": model, "max_tokens": max_tokens, "kw": kw,
                          "purpose": llm_usage._ctx.get().get("purpose"), "stage": llm_usage._ctx.get().get("stage")})
        if isinstance(answer, Exception):
            raise answer
        return json.loads(json.dumps(answer(user) if callable(answer) else answer))

    def no_outcome_ai(*a, **k):
        raise AssertionError("исход не должен определяться ИИ в этом тесте")
    monkeypatch.setattr(S, "_call_claude_structured", fake)
    monkeypatch.setattr(O, "_call_claude_structured", no_outcome_ai)


def _answer(**over):
    d = json.loads(json.dumps(AI_SET))
    d.update(over)
    return d


def test_run_problem_thresholds(full_set, owner):
    sid, ids = full_set["sid"], full_set["ids"]
    rows = S.set_rows(sid)
    assert S.run_problem(rows) == "" and S.run_problem(rows, S._sides(rows)) == ""
    _mark(ids["s1"], "unclear", "", owner["uid"])                       # «пока не ясно» в разбор не идёт
    p = S.run_problem(S.set_rows(sid))
    assert p == errors.SET_RUN_FEW.format(need=4, n=3) and "хотя бы 4" in p
    _mark(ids["s1"], "bought", "trust", owner["uid"])
    for k in ("s1", "s2"):
        _mark(ids[k], "refused", "other", owner["uid"])
    assert S.run_problem(S.set_rows(sid)) == errors.SET_RUN_NO_SUCCESS
    for k in ("s1", "s2", "f1", "f2"):
        _mark(ids[k], "bought", "trust", owner["uid"])
    assert S.run_problem(S.set_rows(sid)) == errors.SET_RUN_NO_FAIL


def test_run_problem_no_text_running_and_volume(full_set, owner):
    from app.db import claim_outcome_running
    sid, ids = full_set["sid"], full_set["ids"]
    # Переписка без текста с ручным исходом в разбор не идёт: 4 → 3 при замене одной
    remove_set_item(sid, ids["s2"])
    empty = mk_chat(owner["op"], owner["uid"], client="Пустой", text=False)
    _mark(empty, "bought", "trust", owner["uid"])
    add_set_items(sid, [empty])
    assert S.run_problem(S.set_rows(sid)) == errors.SET_RUN_FEW.format(need=4, n=3)
    remove_set_item(sid, empty)
    add_set_items(sid, [ids["s2"]])
    # Исход ещё определяется
    pending = mk_chat(owner["op"], owner["uid"])
    add_set_items(sid, [pending])
    assert claim_outcome_running(pending)
    assert S.run_problem(S.set_rows(sid)) == errors.SET_RUN_OUTCOME_PENDING
    remove_set_item(sid, pending)
    # Больше 800 тысяч знаков текста (решение владельца: 20 переписок по ~23 тыс. должны влезать)
    assert S.TEXT_MAX == 800_000
    long = mk_chat(owner["op"], owner["uid"], client="Длинный",
                    lines=["[01.10 10:00] Оператор: " + "а" * 801_000, "[01.10 10:05] Длинный: беру"])
    _mark(long, "bought", "trust", owner["uid"])
    add_set_items(sid, [long])
    rows = S.set_rows(sid)
    assert S.run_problem(rows) == ""                                     # без текстов объём не проверяется
    p = S.run_problem(rows, S._sides(rows))
    total = sum(len(s["transcript"]) for s in S._sides(rows).values())
    assert p == errors.SET_RUN_TOO_LONG.format(now=-(-total // 1000), max=800)
    assert f"сейчас {-(-total // 1000)} тыс. знаков, можно до 800 тыс." in p and "Уберите несколько самых длинных" in p


def test_start_report_blocked_without_claim(full_set, owner, monkeypatch):
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    _mark(full_set["ids"]["s1"], "unclear", "", owner["uid"])
    res = S.start_report(full_set["me"], get_set(full_set["sid"]))
    assert res == {"report_id": None, "problem": errors.SET_RUN_FEW.format(need=4, n=3)}
    assert calls == [] and get_set_reports(full_set["sid"]) == []
    stranger = {"id": owner["uid"] + 100000, "role": "operator", "operator_id": owner["op"]}
    assert S.start_report(stranger, get_set(full_set["sid"]))["problem"] == errors.SET_NOT_FOUND
    assert S.start_report(full_set["me"], None)["problem"] == errors.SET_NOT_FOUND


def test_start_report_without_key(full_set, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    res = S.start_report(full_set["me"], get_set(full_set["sid"]))
    assert res == {"report_id": None, "problem": errors.SET_RUN_NO_KEY}
    assert get_set_reports(full_set["sid"]) == []
    ctx = {"s": get_set(full_set["sid"]), "rows": S.set_rows(full_set["sid"])}
    S.fill_report_ctx(ctx, full_set["me"])
    assert ctx["run_problem"] == errors.SET_RUN_NO_KEY


def test_build_and_clean(full_set, monkeypatch):
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    res = S.start_report(full_set["me"], get_set(full_set["sid"]))
    rid = res["report_id"]
    assert rid and res["problem"] == "" and len(calls) == 1
    c = calls[0]
    assert c["model"] == "claude-opus-5-5" == S.set_model() and c["max_tokens"] == 24000
    assert c["kw"] == {"exact_max_tokens": True, "timeout": S.SET_TIMEOUT, "retry_budget": S.SET_RETRY_BUDGET,
                       "retry_unsent_only": True}
    assert c["purpose"] == "outcome_set" and c["stage"] == 2 and c["tool"]["name"] == "analyze_set"
    u = c["user"]
    assert "=== П1" in u and "=== П4" in u and "=== П5" not in u and "купил" in u and "рассказал про жену" in u
    assert "Фаза срыва: Ф3 · возражения" in u and "Спорит с собеседником" in u     # выдержка из готового разбора П3
    assert "Что не так на этой фазе:\n- Спорит вместо ответа" in u and "Не разобрал страх" in u
    assert "Третий провал" not in u                                                 # не больше двух провалов фазы
    assert "строго по схеме (JSON)" in c["system"] and "через инструмент" not in c["system"]
    assert "f2 — Ф2 (доверие и цели), f3 — Ф3 (возражения),\nf4 — Ф4 (желание купить)" in c["system"]
    assert "Готового разбора нет" in u
    assert "ЦЕЛИ ФАЗ" in c["system"] and "per_chat" in c["system"]
    rep = get_set_reports(full_set["sid"])[0]
    assert rep["id"] == rid and rep["status"] == "done" and rep["model"] == "claude-opus-5-5"
    res, ids = rep["result"], full_set["ids"]
    assert rep["src_key"] == S.src_key(S.set_rows(full_set["sid"]), S._sides(S.set_rows(full_set["sid"])))
    # helps: только успешные (П3 неуспешная — убрана), разовое отброшено; X из Y успешных
    assert len(res["helps"]) == 1 and res["helps"][0]["chats"] == [ids["s1"], ids["s2"]] and res["helps"][0]["of"] == 2
    assert res["helps"][0]["quote"] == "я сам так зашёл, рассказал про жену" and res["helps"][0]["quote_chat"] == ids["s1"]
    assert res["helps"][0]["quote_who"] == "operator"                               # реплика оператора
    # hurts: П4 (вина собеседника) и П9 (не из набора) убраны → осталась одна переписка → пункт отброшен
    assert res["hurts"] == []
    # не по вине оператора — только П4; запись для П3 (вина оператора) отброшена
    assert [x["chat"] for x in res["not_operator"]] == [ids["f2"]]
    assert res["not_operator"][0]["quotes"] == ["это развод, все вы такие"]
    pc = {x["chat"]: x for x in res["per_chat"]}
    assert pc[ids["s1"]]["phase"] == "none" and pc[ids["s1"]]["blame"] == ""     # успешная: без фазы и вины
    assert pc[ids["s2"]]["blame"] == "" and pc[ids["s1"]]["success"] is True
    assert pc[ids["f1"]]["phase"] == "f3"                                         # из готового разбора (stuck), не f2 от ИИ
    assert pc[ids["f2"]]["phase"] == "f2"                                         # нет разбора → от ИИ
    assert pc[ids["f2"]]["blame"] == "client" and pc[ids["f1"]]["blame"] == "operator"
    assert res["counts"] == {"success": 2, "fail": 2, "client": 1}
    ph = {p["key"]: p for p in res["phases"]}
    assert (ph["f3"]["lost"], ph["f3"]["client"], ph["f3"]["reason"]) == (1, 0, "Спорит вместо разбора сомнения")
    assert (ph["f2"]["lost"], ph["f2"]["client"]) == (1, 1)
    assert ph["f4"]["lost"] == 0 and ph["f4"]["reason"] == ""                    # никто не сорвался — причины нет
    assert res["chats"][str(ids["s1"])]["client"] == "Аня" and res["chats"][str(ids["f1"])]["outcome"] == "Отказался"
    assert res["advice"] == {"do": ["Начинать с личной истории"], "dont": ["Торопить с решением"]}


def test_blame_rules_hurts_quotes_and_labels(full_set, monkeypatch):
    """both — вина оператора (идёт в «мешает»); нет строки per_chat — оператор, «—», фаза «не определить»;
    not_operator без записи — why из per_chat, без цитат; цитаты сверяются; метки в тексте → имена."""
    ids = full_set["ids"]
    ans = _answer(
        summary="В П3 давят, а П1 купила.",
        helps=[{"text": "История", "chats": ["П1", "п 2"], "quote": "такой реплики нет в тексте", "quote_chat": "П1"},
               {"text": "Тёплый тон", "chats": ["П1", "П2"], "quote": "ну так что, берёшь?", "quote_chat": "П3"}],
        hurts=[{"text": "Давит на решение", "chats": ["П3", "П4"], "quote": "Оператор: «ну так что, берёшь?»",
                "quote_chat": "П4"}],
        not_operator=[],
        per_chat=[{"chat": "П3", "phase_lost": "f4", "reason": "Давление", "blame": "both"},
                  {"chat": "П3", "phase_lost": "f2", "reason": "дубль", "blame": "client"},
                  {"chat": "П1", "phase_lost": "none", "reason": "Купил", "blame": "operator"},
                  {"chat": "П4", "phase_lost": "none", "reason": "Не верит никому", "blame": "client"}])
    fake_ai_sets(monkeypatch, ans)
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    res = get_set_reports(full_set["sid"])[0]["result"]
    assert res["summary"] == "В «Гена» давят, а «Аня» купила."
    h = {p["text"]: p for p in res["helps"]}
    assert h["История"]["chats"] == [ids["s1"], ids["s2"]] and h["История"]["quote"] == ""      # выдуманная цитата снята
    assert h["Тёплый тон"]["quote"] == "" and h["Тёплый тон"]["quote_chat"] is None             # цитата из П3 — не из chats
    # П4 — вина собеседника: «мешает» остаётся только с П3 → отброшен
    assert res["hurts"] == []
    pc = {x["chat"]: x for x in res["per_chat"]}
    assert pc[ids["f1"]]["blame"] == "both" and pc[ids["f1"]]["reason"] == "Давление"           # первая строка per_chat
    assert pc[ids["f1"]]["phase"] == "f3"                                                        # готовый разбор главнее ИИ
    assert pc[ids["f2"]]["phase"] == "unknown"                                                   # none от ИИ у неуспешной
    assert pc[ids["s2"]]["reason"] == "—" and pc[ids["s2"]]["blame"] == ""                       # нет строки, успешная
    assert res["not_operator"] == [{"chat": ids["f2"], "why": "Не верит никому", "quotes": []}]
    assert res["counts"]["client"] == 1


def test_hurts_kept_with_both_and_operator(owner, monkeypatch):
    """«Мешает» строится по неуспешным с виной operator или both; Y — их число; client не считается."""
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    names = ("Ок1", "Ок2", "Нет1", "Нет2", "Нет3")
    ids = []
    for i, n in enumerate(names):
        aid = mk_chat(owner["op"], owner["uid"], client=n,
                       lines=["[01.10 10:00] Оператор: ну так что, берёшь уже?", f"[01.10 10:05] {n}: подумаю"])
        _mark(aid, "bought" if i < 2 else ("ghosted" if i == 4 else "refused"), "trust" if i < 2 else "other", owner["uid"])
        ids.append(aid)
    sid = create_set("Мешает", owner["uid"])
    S.add_chats(me, get_set(sid), ids)
    ans = _answer(hurts=[{"text": "Торопит", "chats": ["П3", "П4", "П5"], "quote": "ну так что, берёшь уже",
                          "quote_chat": "П5"}],
                  not_operator=[{"chat": "П5", "why": "Пропал сразу", "quotes": ["подумаю"]}],
                  per_chat=[{"chat": "П3", "phase_lost": "f3", "reason": "Давил", "blame": "operator"},
                            {"chat": "П4", "phase_lost": "f4", "reason": "Оба", "blame": "both"},
                            {"chat": "П5", "phase_lost": "f2", "reason": "Пропал", "blame": "client"}])
    fake_ai_sets(monkeypatch, ans)
    S.start_report(me, get_set(sid))
    res = get_set_reports(sid)[0]["result"]
    assert len(res["hurts"]) == 1
    hp = res["hurts"][0]
    assert hp["chats"] == [ids[2], ids[3]] and hp["of"] == 2 and hp["quote"] == "" and hp["quote_chat"] is None
    assert res["not_operator"][0]["quotes"] == []                                  # «подумаю» короче 8 знаков — не цитата
    assert res["counts"] == {"success": 2, "fail": 3, "client": 1}
    ph = {p["key"]: (p["lost"], p["client"]) for p in res["phases"]}
    assert ph == {"f2": (1, 1), "f3": (1, 0), "f4": (1, 0)}


def test_phase_lost_rules():
    def side(ph):
        return {"data": {"phases": ph}}

    def st(f2, f3, f4):
        return {k: {"status": v} for k, v in (("f2", f2), ("f3", f3), ("f4", f4))}
    assert S.phase_lost(side(st("failed", "not_reached", "not_reached")), True, "f3") == "none"   # успешная — нет фазы
    assert S.phase_lost(side(st("achieved", "failed", "not_reached")), False, "f2") == "f3"       # stuck
    assert S.phase_lost(side(st("achieved", "achieved", "partial")), False, "f2") == "f4"         # Ф4 в процессе → reached
    assert S.phase_lost(side(st("achieved", "achieved", "not_reached")), False, "f4") == "f3"     # reached
    assert S.phase_lost(side(st("not_reached", "not_reached", "not_reached")), False, "f4") == "f2"  # ни одна не начата
    assert S.phase_lost(side(json.dumps(st("achieved", "partial", "not_reached"))), False, "f2") == "f3"  # старый вид — строкой
    assert S.phase_lost({"data": {"overall": 5}}, False, "f4") == "f4"                            # нет фаз → от ИИ
    assert S.phase_lost(None, False, "none") == "unknown" and S.phase_lost(None, False, "мусор") == "unknown"


def test_set_tool_schema_strict_compatible():
    from app.services.llm_analysis import _strict_schema
    schema = _strict_schema(S.SET_TOOL["input_schema"])

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(schema)


def test_set_model_from_env(full_set, monkeypatch):
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    monkeypatch.setenv("ANTHROPIC_SET_MODEL", " claude-test-model ")
    assert S.set_model() == "claude-test-model"
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    assert calls[0]["model"] == "claude-test-model" and get_set_reports(full_set["sid"])[0]["model"] == "claude-test-model"
    monkeypatch.setenv("ANTHROPIC_SET_MODEL", "")
    assert S.set_model() == "claude-opus-5-5"


def test_stale_and_no_double_run(full_set, owner, monkeypatch):
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    sid, ids = full_set["sid"], full_set["ids"]
    s = get_set(sid)
    assert not S.is_stale(sid)                                          # разборов нет — не «устарел»
    S.start_report(full_set["me"], s)
    assert not S.is_stale(sid)
    _mark(ids["s1"], "bought", "trust", owner["uid"], reason="сам попросил ссылку")   # поменялась только фраза
    assert S.is_stale(sid)
    _mark(ids["s1"], "bought", "trust", owner["uid"])
    assert not S.is_stale(sid)
    _mark(ids["s1"], "bought", "own_wish", owner["uid"])                # поменялся код причины
    assert S.is_stale(sid)
    _mark(ids["s1"], "bought", "trust", owner["uid"])
    save_llm_qualitative(ids["s2"], "## Новый разбор", "m", _phases(3))  # появился готовый разбор
    assert S.is_stale(sid)
    S.start_report(full_set["me"], s)
    assert not S.is_stale(sid) and len(calls) == 2
    extra = mk_chat(owner["op"], owner["uid"])
    _mark(extra, "refused", "other", owner["uid"])
    add_set_items(sid, [extra])                                          # состав изменился
    assert S.is_stale(sid)
    remove_set_item(sid, extra)
    assert not S.is_stale(sid)
    unclear = mk_chat(owner["op"], owner["uid"])
    _mark(unclear, "unclear", "", owner["uid"])
    add_set_items(sid, [unclear])                                        # «пока не ясно» в разбор не идёт
    assert not S.is_stale(sid)
    claim_set_report(sid, owner["uid"])                                  # идёт другой запуск
    assert S.start_report(full_set["me"], s) == {"report_id": None, "problem": errors.SET_RUN_BUSY}
    assert len(calls) == 2


def test_errors_keep_previous_report(full_set, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    sid = full_set["sid"]
    fake_ai_sets(monkeypatch, AI_SET)
    first = S.start_report(full_set["me"], get_set(sid))["report_id"]
    fake_ai_sets(monkeypatch, LLMCallError("ИИ не ответил"))
    rid = S.start_report(full_set["me"], get_set(sid))["report_id"]
    assert rid and rid != first                                           # задача стартовала, упала внутри
    reps = get_set_reports(sid)
    assert [(r["id"], r["status"]) for r in reps] == [(rid, "error"), (first, "done")]
    assert reps[0]["error"] == errors.SET_RUN_FAILED and reps[1]["result"]["summary"]   # единый текст
    fake_ai_sets(monkeypatch, RuntimeError("boom"))
    S.start_report(full_set["me"], get_set(sid))
    assert get_set_reports(sid)[0]["error"] == errors.SET_RUN_FAILED
    fake_ai_sets(monkeypatch, {"summary": "", "per_chat": [{"chat": "П77"}]})      # ответ без смысла
    S.start_report(full_set["me"], get_set(sid))
    assert get_set_reports(sid)[0]["error"] == errors.SET_RUN_FAILED
    assert [r["status"] for r in get_set_reports(sid)].count("done") == 1


def test_job_not_started_releases_claim(full_set, monkeypatch):
    from app import jobs
    sid = full_set["sid"]
    fake_ai_sets(monkeypatch, AI_SET)
    for start in (lambda *a, **k: False, lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no thread"))):
        monkeypatch.setattr(jobs, "start", start)
        assert S.start_report(full_set["me"], get_set(sid)) == {"report_id": None, "problem": errors.SET_RUN_NOT_STARTED}
        r = get_set_reports(sid)[0]
        assert r["status"] == "error" and r["error"] == errors.SET_RUN_NOT_STARTED
    assert claim_set_report(sid, None)                                    # захват снят — можно запускать снова


def test_result_saved_only_by_report_id(full_set, owner, monkeypatch):
    """Пока ИИ думал, запуск перехватили (владелец «умер»): опоздавший ответ не пишется ни в свою строку,
    ни в новый захват того же набора."""
    sid = full_set["sid"]
    taken = {}

    def answer(user):
        with get_conn() as conn:
            conn.execute("UPDATE outcome_set_reports SET owner = '0:99999999:1' WHERE set_id = ? AND status = 'running'",
                         (sid,))
        taken["rid"] = claim_set_report(sid, owner["uid"])
        return AI_SET
    fake_ai_sets(monkeypatch, answer)
    rid = S.start_report(full_set["me"], get_set(sid))["report_id"]
    reps = {r["id"]: r for r in get_set_reports(sid)}
    assert taken["rid"] and taken["rid"] != rid
    assert reps[taken["rid"]]["status"] == "running" and reps[taken["rid"]]["result"] is None
    assert reps[rid]["status"] == "error" and reps[rid]["result"] is None


def test_run_report_rechecks_set(full_set, owner, monkeypatch):
    """Состав поменялся между запуском и работой задачи: разбор не идёт, строка — с причиной словами."""
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    sid = full_set["sid"]
    rid = claim_set_report(sid, owner["uid"])
    _mark(full_set["ids"]["s1"], "unclear", "", owner["uid"])
    S.run_report(rid, sid)
    r = get_set_reports(sid)[0]
    assert calls == [] and r["status"] == "error" and r["error"] == errors.SET_RUN_FEW.format(need=4, n=3)


def test_fill_report_ctx(full_set, owner, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    sid = full_set["sid"]
    fake_ai_sets(monkeypatch, AI_SET)

    def ctx_of(**kw):
        ctx = {"s": get_set(sid), "rows": S.set_rows(sid)}
        S.fill_report_ctx(ctx, full_set["me"], **kw)
        return ctx
    ctx = ctx_of()
    assert ctx["report"] is None and ctx["attempt"] is None and ctx["history"] == []
    assert ctx["run_problem"] is None and ctx["stale"] is False and ctx["report_ready"] is True
    assert ctx["PHASE_LABEL"]["f3"] == "Ф3 · возражения" and ctx["BLAME_RU"][""] == "—"
    r1 = S.start_report(full_set["me"], get_set(sid))["report_id"]
    r2 = S.start_report(full_set["me"], get_set(sid))["report_id"]
    fake_ai_sets(monkeypatch, LLMCallError("ИИ не ответил"))
    r3 = S.start_report(full_set["me"], get_set(sid))["report_id"]
    ctx = ctx_of()
    assert ctx["report"]["id"] == r2 and ctx["latest_report"]["id"] == r2 and ctx["viewing_old"] is False
    assert ctx["attempt"]["id"] == r3 and ctx["attempt"]["status"] == "error" and ctx["attempt"]["error"] == errors.SET_RUN_FAILED
    assert [h["id"] for h in ctx["history"]] == [r1]                     # только готовые, кроме последнего
    assert ctx["stale"] is False and ctx["report"]["result"]["summary"]
    # Прошлый разбор этого набора по ?report=
    _mark(full_set["ids"]["s1"], "bought", "own_wish", owner["uid"])
    ctx = ctx_of()
    assert ctx["stale"] is True
    ctx = ctx_of(report_id=r1)
    assert ctx["report"]["id"] == r1 and ctx["viewing_old"] is True and ctx["stale"] is False
    assert ctx["latest_report"]["id"] == r2
    ctx = ctx_of(report_id=r2)                                            # последний — как обычно
    assert ctx["report"]["id"] == r2 and ctx["viewing_old"] is False and ctx["stale"] is True
    # Разбор чужого набора по ?report= не показывается
    other = create_set("Другой", owner["uid"])
    foreign = claim_set_report(other, owner["uid"])
    from app.db import save_set_report
    assert save_set_report(foreign, {"summary": "чужой"}, "m", "k")
    ctx = ctx_of(report_id=foreign)
    assert ctx["report"]["id"] == r2 and ctx["viewing_old"] is False
    # Идёт разбор — попытка running; нельзя запустить — причина словами
    claim_set_report(sid, owner["uid"])
    _mark(full_set["ids"]["s2"], "unclear", "", owner["uid"])
    ctx = ctx_of()
    assert ctx["attempt"]["status"] == "running" and ctx["report"]["id"] == r2
    assert ctx["run_problem"] == errors.SET_RUN_FEW.format(need=4, n=3)


def test_set_page_still_renders_with_report(full_set, owner, monkeypatch):
    """Страница набора с готовым разбором открывается (блок разбора рисует задача 15)."""
    fake_ai_sets(monkeypatch, AI_SET)
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    r = owner["client"].get(f"/compare/sets/{full_set['sid']}")
    assert r.status_code == 200 and "Полный" in r.text


# --- Задача 15: запуск разбора со страницы, показ результата, история ---

def _page(c, sid, q=""):
    return c.get(f"/compare/sets/{sid}{q}").text


def test_run_from_page_and_show(full_set, owner, monkeypatch):
    fake_ai_sets(monkeypatch, AI_SET)
    c, sid = owner["client"], full_set["sid"]
    page = _page(c, sid)
    assert f"/compare/sets/{sid}/run" in page and "Разобрать набор" in page
    r = _form_post(c, f"/compare/sets/{sid}/run")
    assert r.status_code == 303 and r.headers["location"] == f"/compare/sets/{sid}"
    page = _page(c, sid)
    for t in ("Успешные начинаются с личной истории", "Что помогает продать", "Личная история перед предложением",
              "встречается в 2 из 2", "На какой фазе теряем", "Спорит вместо разбора сомнения",
              "Неудачи не по вине оператора", "Считает всё разводом", "По каждой переписке",
              "Советы операторам", "Начинать с личной истории", f'href="/analysis/{full_set["ids"]["s1"]}"'):
        assert t in page, t
    assert c.get(f"/compare/sets/{sid}/status").json() == {"status": "done"}
    # Набор поменялся — пометка и «Пересоздать»
    set_outcome_user(full_set["ids"]["s2"], {"outcome": "bought", "reason_code": "goal_need", "reason": ""}, owner["uid"])
    page = _page(c, sid)
    assert "Набор изменился после разбора" in page and "Пересоздать" in page


def test_run_problem_redirects_with_error(full_set, owner, monkeypatch):
    c, sid = owner["client"], full_set["sid"]
    _mark(full_set["ids"]["s1"], "unclear", "", owner["uid"])
    fake_ai_sets(monkeypatch, AI_SET)
    r = _form_post(c, f"/compare/sets/{sid}/run")
    assert r.status_code == 303 and "error=" in r.headers["location"]
    page = c.get(r.headers["location"]).text
    assert "Для разбора нужно хотя бы 4" in page and f"/compare/sets/{sid}/run" not in page
    assert get_set_reports(sid) == []


def test_run_without_key_says_so(full_set, owner, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    c, sid = owner["client"], full_set["sid"]
    page = _page(c, sid)
    assert errors.SET_RUN_NO_KEY in page and f"/compare/sets/{sid}/run" not in page
    r = _form_post(c, f"/compare/sets/{sid}/run")
    assert "error=" in r.headers["location"] and get_set_reports(sid) == []


def test_run_error_shown_and_can_retry(full_set, owner, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    c, sid = owner["client"], full_set["sid"]
    fake_ai_sets(monkeypatch, LLMCallError("ИИ не ответил"))
    _form_post(c, f"/compare/sets/{sid}/run")
    page = _page(c, sid)
    assert errors.SET_RUN_FAILED in page and f"/compare/sets/{sid}/run" in page
    assert c.get(f"/compare/sets/{sid}/status").json() == {"status": "error"}


def test_status_and_running_state(full_set, owner, monkeypatch):
    c, sid = owner["client"], full_set["sid"]
    fake_ai_sets(monkeypatch, AI_SET)
    assert c.get(f"/compare/sets/{sid}/status").json() == {"status": "none"}
    claim_set_report(sid, owner["uid"])
    assert c.get(f"/compare/sets/{sid}/status").json() == {"status": "running"}
    page = _page(c, sid)
    assert "ИИ разбирает набор" in page and f"/compare/sets/{sid}/status" in page
    assert f'action="/compare/sets/{sid}/run"' not in page
    # Уже идёт — второй запуск не стартует, причина словами
    r = _form_post(c, f"/compare/sets/{sid}/run")
    assert "error=" in r.headers["location"] and errors.SET_RUN_BUSY in c.get(r.headers["location"]).text


def test_run_and_status_foreign(full_set, owner, monkeypatch):
    fake_ai_sets(monkeypatch, AI_SET)
    sid = full_set["sid"]
    name = _uniq("stranger")
    create_user(name, "testpass12345", role="operator", operator_id=owner["op"])
    other = login_client(TestClient(app), name, "testpass12345")
    assert _form_post(other, f"/compare/sets/{sid}/run").status_code == 404
    assert other.get(f"/compare/sets/{sid}/status").status_code == 404
    assert get_set_reports(sid) == []
    anon = TestClient(app)
    assert anon.get(f"/compare/sets/{sid}/status").status_code == 401
    # Главный админ видит набор — может и запустить
    main = _admin()
    assert _form_post(main, f"/compare/sets/{sid}/run").headers["location"] == f"/compare/sets/{sid}"
    assert main.get(f"/compare/sets/{sid}/status").json() == {"status": "done"}


def test_old_and_foreign_report_by_query(full_set, owner, monkeypatch):
    from app.db import save_set_report
    c, sid = owner["client"], full_set["sid"]
    fake_ai_sets(monkeypatch, _answer(summary="Первый разбор набора."))
    r1 = S.start_report(full_set["me"], get_set(sid))["report_id"]
    fake_ai_sets(monkeypatch, _answer(summary="Второй разбор набора."))
    S.start_report(full_set["me"], get_set(sid))
    page = _page(c, sid)
    assert "Второй разбор набора." in page and "Первый разбор набора." not in page
    assert f"?report={r1}" in page and "История разборов (1)" in page
    page = _page(c, sid, f"?report={r1}")
    assert "Первый разбор набора." in page and "Вы смотрите прошлый разбор" in page and "Открыть последний" in page
    other = create_set("Другой", owner["uid"])
    foreign = claim_set_report(other, owner["uid"])
    assert save_set_report(foreign, {"summary": "Чужой разбор"}, "m", "k")
    page = _page(c, sid, f"?report={foreign}")
    assert "Чужой разбор" not in page and "Второй разбор набора." in page and "Вы смотрите прошлый" not in page


def test_run_button_asks_confirmation(full_set, owner, monkeypatch):
    import re
    fake_ai_sets(monkeypatch, AI_SET)
    page = _page(owner["client"], full_set["sid"])
    m = re.search(rf'<form[^>]*action="/compare/sets/{full_set["sid"]}/run"[^>]*>', page)
    assert m and 'data-confirm="' in m.group(0) and "платный" in m.group(0)


def test_ai_text_escaped(full_set, owner, monkeypatch):
    """Текст ИИ на странице экранируется (сервис теги и так вычищает — пишем результат в обход него)."""
    from app.db import save_set_report
    fake_ai_sets(monkeypatch, AI_SET)
    bad = "<script>alert(1)</script>"
    aid = full_set["ids"]["s1"]
    rid = claim_set_report(full_set["sid"], owner["uid"])
    assert save_set_report(rid, {
        "summary": bad, "counts": {"success": 2, "fail": 2, "client": 0},
        "helps": [{"text": bad, "chats": [aid, full_set["ids"]["s2"]], "quote": bad, "quote_chat": aid, "of": 2}],
        "hurts": [], "phases": [{"key": "f3", "title": "Ф3", "lost": 1, "client": 0, "reason": bad}],
        "not_operator": [], "per_chat": [{"chat": aid, "outcome": "Купил", "success": True, "phase": "none",
                                          "reason": bad, "blame": ""}],
        "advice": {"do": [bad], "dont": []}, "chats": {str(aid): {"client": bad, "operator": bad, "outcome": "Купил"}},
    }, "m", "k")
    page = _page(owner["client"], full_set["sid"])
    assert "<script>alert(1)" not in page and page.count("&lt;script&gt;alert(1)") >= 6


# ── Правки по ревью задач 13–14 ──────────────────────────────────────────────

def test_set_call_no_retry_on_read_timeout(full_set, monkeypatch):
    """Разбор набора: ReadTimeout не повторяется (повтор — второй платный запрос), max_tokens ровно 24000,
    таймаут чтения 1200 с. «Запрос не ушёл» (ConnectError) повторяется."""
    import httpx
    from app.services import llm_analysis as L
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.delenv("ANTHROPIC_SET_MODEL", raising=False)
    sent = []

    class Client:
        def __init__(self, timeout=None):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent.append({"payload": json, "timeout": self.timeout})
            raise errs.pop(0)
    monkeypatch.setattr(L.httpx, "Client", Client)
    monkeypatch.setattr(L, "record_usage", lambda *a, **k: None)
    sid = full_set["sid"]

    errs = [httpx.ReadTimeout("долго")] * 5
    rid = S.start_report(full_set["me"], get_set(sid))["report_id"]
    assert len(sent) == 1                                                  # ровно один запрос
    p, t = sent[0]["payload"], sent[0]["timeout"]
    assert p["model"] == "claude-opus-5-5" and p["max_tokens"] == 24000 and "output_config" in p
    assert t.read == 1200 and t.connect == 15
    r = get_set_reports(sid)[0]
    assert r["id"] == rid and r["status"] == "error" and r["error"] == errors.SET_RUN_SLOW

    sent.clear()
    errs = [httpx.ConnectError("нет связи"), httpx.ReadTimeout("долго"), httpx.ReadTimeout("долго")]
    S.start_report(full_set["me"], get_set(sid))
    assert len(sent) == 2                                                  # connect — повтор, read — нет
    assert get_set_reports(sid)[0]["error"] == errors.SET_RUN_SLOW


def test_other_calls_keep_old_retry(monkeypatch):
    """Остальные вызовы ИИ: ReadTimeout тоже не повторяется (как у набора), max_tokens удваивается, таймаут 600 с."""
    import httpx
    from app.services import llm_analysis as L
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    sent = []

    class Client:
        def __init__(self, timeout=None):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent.append((json, self.timeout))
            raise httpx.ReadTimeout("долго")
    monkeypatch.setattr(L.httpx, "Client", Client)
    monkeypatch.setattr(L, "record_usage", lambda *a, **k: None)
    tool = {"name": "t", "input_schema": {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}}
    with pytest.raises(L.LLMCallError):
        L._call_claude_structured("s", "u", tool, max_tokens=1000, model="claude-opus-5-5")
    assert len(sent) == 1
    assert sent[0][0]["max_tokens"] == 2000 and sent[0][1].read == 600


def test_set_call_fits_stale_window():
    from app.db import LLM_STALE_MINUTES
    from app.services.llm_analysis import RETRY_AFTER_MAX
    t = S.SET_TIMEOUT
    assert (t.write, t.pool) == (60, 15)
    worst = S.SET_RETRY_BUDGET + RETRY_AFTER_MAX + t.connect + t.pool + t.write + t.read
    assert S.SET_TIMEOUT.read == 1200 and worst == S.SET_WORST_CASE_SECONDS < LLM_STALE_MINUTES * 60


def test_attempt_error_texts(full_set, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    assert S.attempt_error(errors.AI_SLOW) == errors.SET_RUN_SLOW
    assert S.attempt_error(errors.AI_REFUSED) == "Разобрать набор не получилось: " + errors.AI_REFUSED
    assert S.attempt_error(errors.AI_BUSY) == S.attempt_error("что угодно") == errors.SET_RUN_FAILED
    for t in errors.ADMIN_AI_ERRORS:                       # «сообщите администратору» — как есть
        assert S.attempt_error(t) == t and "администратору" in t
    assert S.attempt_error(errors.api_error_text(402, '{"error":{"type":"billing_error","message":"credit balance is too low"}}')) == errors.AI_NO_MONEY
    assert S.attempt_error(errors.AI_TOO_LONG_ANSWER) == errors.SET_RUN_ANSWER_CUT
    assert "ещё раз" not in errors.SET_RUN_ANSWER_CUT
    fake_ai_sets(monkeypatch, LLMCallError(errors.AI_REFUSED))
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    assert get_set_reports(full_set["sid"])[0]["error"] == S.attempt_error(errors.AI_REFUSED)


def test_phase_lost_first_failed_wins():
    """Провал ранней фазы — срыв там, даже если Ф4 «в процессе» (reached = 4)."""
    def side(f2, f3, f4):
        return {"data": {"phases": {k: {"status": v} for k, v in (("f2", f2), ("f3", f3), ("f4", f4))}}}
    assert S.phase_lost(side("failed", "partial", "partial"), False, "f4") == "f2"
    assert S.phase_lost(side("achieved", "failed", "partial"), False, "f4") == "f3"
    assert S.phase_lost(side("achieved", "partial", "partial"), False, "f2") == "f4"     # частично — не провал


def test_digest_old_md_only_report():
    md = "## Разбор\n\nОператор держит тёплый тон.\n\n" + "Длинная строка разбора. " * 200
    d = S._digest({"data": None, "md": md}, False)
    assert "Готового разбора нет" not in d and "Оператор держит тёплый тон." in d and len(d) < S.MD_EXCERPT + 200
    assert S._digest({"data": None, "md": ""}, False) == "Готового разбора нет — суди по тексту."


def test_not_operator_quotes_only_client_lines(full_set, monkeypatch):
    ids = full_set["ids"]
    assert S.client_text("Переписка: Оператор ↔ Дима\n\n[01.10 10:00] Оператор: ну так что, берёшь?\n"
                         "[01.10 10:05] Дима: это развод\nвсе вы такие") == "это развод\nвсе вы такие"
    ans = _answer(not_operator=[{"chat": "П4", "why": "Не верит", "quotes": [
        "ну так что, берёшь?",                       # реплика оператора — не цитата собеседника
        "Дима: это развод, все вы такие"]}])
    fake_ai_sets(monkeypatch, ans)
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    res = get_set_reports(full_set["sid"])[0]["result"]
    assert res["not_operator"] == [{"chat": ids["f2"], "why": "Не верит", "quotes": ["это развод, все вы такие"]}]


def test_points_limit_after_filter(full_set, monkeypatch):
    """Восемь пунктов — после фильтра: мусорные пункты в начале не вытесняют настоящие."""
    junk = [{"text": f"Разовое {i}", "chats": ["П1"], "quote": "", "quote_chat": ""} for i in range(10)]
    good = [{"text": f"Приём {i}", "chats": ["П1", "П2"], "quote": "", "quote_chat": ""} for i in range(10)]
    fake_ai_sets(monkeypatch, _answer(helps=junk + good))
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    helps = get_set_reports(full_set["sid"])[0]["result"]["helps"]
    assert [h["text"] for h in helps] == [f"Приём {i}" for i in range(8)]


def test_done_reports_survive_many_failures(full_set, owner):
    from app.db import fail_set_report, save_set_report
    sid = full_set["sid"]
    first = claim_set_report(sid, owner["uid"])
    assert save_set_report(first, {"summary": "старый"}, "m", "k")
    for _ in range(35):
        fail_set_report(claim_set_report(sid, owner["uid"]), "сбой")
    reps = get_set_reports(sid)
    assert len(reps) == 31 and reps[-1]["id"] == first and reps[-1]["status"] == "done"
    assert [r["id"] for r in get_set_reports(sid, limit=1, all_done=False)] == [reps[0]["id"]]
    ctx = {"s": get_set(sid), "rows": S.set_rows(sid)}
    S.fill_report_ctx(ctx, full_set["me"])
    assert ctx["report"]["id"] == first and ctx["attempt"]["status"] == "error"


def test_quote_who_client_and_operator(full_set, monkeypatch):
    """Цитата из реплик собеседника — quote_who="client", из реплик оператора — "operator"."""
    ans = _answer(
        helps=[{"text": "Оператор", "chats": ["П1", "П2"], "quote": "я сам так зашёл, рассказал про жену", "quote_chat": "П1"},
               {"text": "Клиент", "chats": ["П1", "П2"], "quote": "ну давай, оплачу", "quote_chat": "П1"}])
    fake_ai_sets(monkeypatch, ans)
    S.start_report(full_set["me"], get_set(full_set["sid"]))
    h = {p["text"]: p for p in get_set_reports(full_set["sid"])[0]["result"]["helps"]}
    assert h["Оператор"]["quote_who"] == "operator" and h["Клиент"]["quote_who"] == "client"
