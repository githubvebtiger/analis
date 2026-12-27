"""Страницы базы продажника: доступ, ручная правка, кнопки (ИИ не зовётся)."""
import re

from tests.test_features_nov import _uniq, _user      # первым: импорт приложения создаёт тестовую БД
from tests.test_seller_tags import _seller_chat
from tests.conftest import extract_csrf


def _admin(operator_id=None, seller_base=0):
    from app.db import get_conn
    u = _user("admin", operator_id)
    if seller_base:
        conn = get_conn()
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (u["id"],))
        conn.commit()
        conn.close()
    return u


def test_access_matrix():
    from app.db import ensure_operator, get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    main = _admin()
    bound = _admin(ensure_operator(_uniq("bound")))
    bound_on = _admin(ensure_operator(_uniq("bound_on")), seller_base=1)
    operator = _user("operator", ensure_operator(_uniq("opx")))
    for u, ok in ((main, True), (bound, False), (bound_on, True), (operator, False)):
        for url in ("/sellers", f"/sellers/{op}"):
            r = u["client"].get(url)
            assert (r.status_code == 200) == ok, (url, ok, r.status_code)
            if not ok:
                assert r.status_code == 403


def test_override_and_backfill_rights(monkeypatch):
    from app.db import ensure_operator, get_analysis_by_id, get_seller_overrides
    from app.services import seller_tags as S
    monkeypatch.setattr(S, "start_tags", lambda ids, **k: len(ids))
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    bound_on = _admin(ensure_operator(_uniq("bo")), seller_base=1)
    c = bound_on["client"]
    tok = extract_csrf(c.get(f"/sellers/{op}").text)
    r = c.post(f"/sellers/tag/{aid}/override", data={"code": "e_goals", "state": "yes", "back": f"/sellers/{op}",
                                                       "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303 and get_seller_overrides([aid])[aid] == {"e_goals": "yes"}
    r = c.post("/sellers/backfill", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 403                                  # разовая сборка — только главный админ
    main = _admin()
    tok = extract_csrf(main["client"].get("/sellers").text)
    r = main["client"].post("/sellers/backfill", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303


def test_status_json():
    from app.db import get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    d = _admin()["client"].get(f"/sellers/{op}/status").json()
    assert set(d) >= {"state", "total", "done", "failed", "left", "pct"}


def test_page_while_tagging_runs():
    from app.db import claim_seller_tag, get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    claim_seller_tag(aid)                                   # переписка в очереди разметки
    r = _admin()["client"].get(f"/sellers/{op}")
    assert r.status_code == 200 and "Идёт разметка переписок" in r.text


def test_page_renders_all_blocks():
    """Две загрузки: размеченная, с ошибкой разметки, вывод ИИ, раскрытая ячейка — страница целиком, без 500."""
    from app import db
    from app.services import seller_taxonomy as T
    op_aid = _seller_chat(created_at="2026-10-01T10:00:00")
    op = db.get_analysis_by_id(op_aid)["operator_id"]
    b1, b2 = _uniq("b1"), _uniq("b2")
    olds = [_seller_chat(operator_id=op, batch=b1, created_at="2026-10-02T10:00:00") for _ in range(6)]
    news = [_seller_chat(operator_id=op, batch=b2, created_at="2026-11-02T10:00:00") for _ in range(6)]
    for k, aid in enumerate(olds + news):
        a = db.get_analysis_by_id(aid)
        res = {c: {"state": "no", "v": T.BY_CODE[c]["v"]} for c in T.AI_CODES}
        res["e_goals"] = {"state": "yes" if aid in olds else "no", "v": T.BY_CODE["e_goals"]["v"], "quote": f"цитата {k}"}
        db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": res, "raw": {}, "phases": {"reached": 3},
                                       "model": "m"})
    db.claim_seller_tag(news[0])
    db.fail_seller_tag(news[0], "ИИ не ответил — нажмите «Повторить».", None)
    tok = db.claim_seller_note(op, b2)
    db.save_seller_note(op, b2, tok, "src", b1, {"summary": "Цели клиента теперь выясняет.",
                                                   "work_on": [{"code": "e_goals", "text": "дальше так"}], "praise": []}, "m")
    main = _admin()["client"]
    r = main.get(f"/sellers/{op}?a={b1}&b={b2}&code=e_goals&cell={b1}")
    assert r.status_code == 200, r.text[:500]
    t = r.text
    for s in ("Что изменилось — вывод ИИ", "Цели клиента теперь выясняет.", "Обновить вывод", "Критерии и фазы",
              "Загрузки", "Повторить", "цитата 0", "Исправлено", ">Вывод<", "Состояние на",
              'id="drill"', f'href="/analysis/{olds[0]}"'):
        assert s in t, s
    assert 'class="sb-ba-last"' not in t                           # две загрузки: «стало» и есть последняя
    r = main.get(f"/sellers/{op}?b={b1}")                         # у выбранной загрузки вывода нет
    assert r.status_code == 200 and "Написать вывод" in r.text
    lst = main.get("/sellers")
    assert lst.status_code == 200 and f'href="/sellers/{op}"' in lst.text
    other = _admin(db.ensure_operator(_uniq("bo2")), seller_base=1)["client"]
    t = other.get(f"/sellers/{op}?a={b1}&b={b2}&code=e_goals&cell={b1}").text
    assert "цитата 0" in t and f'href="/analysis/{olds[0]}"' not in t   # цитата видна, чужой разбор — без ссылки


def test_upload_columns_pool_early_uploads():
    """Столбец на загрузку; с шести загрузок ранние складываются в один столбец «Загрузки 1–k»."""
    from app import db
    from app.services import seller_taxonomy as T
    op = db.get_analysis_by_id(_seller_chat(created_at="2026-09-01T10:00:00"))["operator_id"]
    yes_by_upload = (3, 3, 3, 0, 1)                                # ошибка «e_goals» по загрузкам, из 3 переписок
    for k, n_yes in enumerate(yes_by_upload):
        b = _uniq(f"pl{k}")
        for m in range(3):
            aid = _seller_chat(operator_id=op, batch=b, created_at=f"2026-10-{k * 3 + m + 1:02d}T10:00:00")
            a = db.get_analysis_by_id(aid)
            res = {c: {"state": "no", "v": T.BY_CODE[c]["v"]} for c in T.AI_CODES}
            res["e_goals"] = {"state": "yes" if m < n_yes else "no", "v": T.BY_CODE["e_goals"]["v"]}
            db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": res, "raw": {}, "phases": {"reached": 3},
                                           "model": "m"})
    t = _admin()["client"].get(f"/sellers/{op}").text
    tbl = t.split('id="row-e_goals"', 1)[1].split("</tr>", 1)[0]
    # первая (без разметки) и вторая — одним столбцом, под ним даты
    assert re.search(r">Загрузки 1–2<span>01\.09–\d\d\.10</span>", t)
    assert 'title="Загрузки 1–2 вместе: в 3 из 3"' in tbl
    assert tbl.count('class="sb-hc ') == 5 and ">1 из 3</a>" in tbl and ">0 из 3</a>" in tbl


def test_one_upload_has_no_comparison_words():
    """Одна загрузка: ни пояснения про стрелки, ни таблицы из одного столбца."""
    from app import db
    op = db.get_analysis_by_id(_seller_chat(created_at="2026-09-01T10:00:00"))["operator_id"]
    client = _admin()["client"]
    t = client.get(f"/sellers/{op}").text
    assert "Загрузка 1 — более ранних нет, сравнивать пока не с чем." in t
    assert "Стрелка —" not in t and "Все загрузки таблицей" not in t
    _seller_chat(operator_id=op, batch=_uniq("two"), created_at="2026-09-05T10:00:00")
    t = client.get(f"/sellers/{op}").text
    assert "Стрелка —" in t and "Все загрузки таблицей" in t and "более ранних нет" not in t


def test_few_chats_said_once():
    """По переписке в загрузке: «мало» — одной строкой, а не на каждой плитке и в каждой строке карточки."""
    from app import db
    op = db.get_analysis_by_id(_seller_chat(created_at="2026-09-01T10:00:00"))["operator_id"]
    _seller_chat(operator_id=op, batch=_uniq("few"), created_at="2026-09-05T10:00:00")
    client, line = _admin()["client"], "Переписок пока мало, чтобы уверенно сказать, стало лучше или хуже."
    t = client.get(f"/sellers/{op}").text
    assert t.count(line) == 1 and ">Мало переписок<" not in t
    lst = client.get("/sellers").text
    card = next(c for c in lst.split('<article class="sl-card">')[1:] if f'href="/sellers/{op}"' in c)
    assert card.count(line) == 1 and "переписок&nbsp;мало" not in card and "до&nbsp;этого" in card


def test_toggle_seller_base_only_main_admin():
    from app.db import ensure_operator, get_user_by_id
    target = _admin(ensure_operator(_uniq("tg")))
    main = _admin()
    tok = extract_csrf(main["client"].get("/admin/operators").text)
    r = main["client"].post(f"/admin/users/{target['id']}/seller-base", data={"on": "1", "csrf_token": tok},
                            follow_redirects=False)
    assert r.status_code == 303 and get_user_by_id(target["id"])["seller_base"] == 1
    other = _admin(ensure_operator(_uniq("tg2")), seller_base=1)
    tok2 = extract_csrf(other["client"].get("/sellers").text)
    r = other["client"].post(f"/admin/users/{target['id']}/seller-base", data={"on": "0", "csrf_token": tok2},
                             follow_redirects=False)
    assert r.status_code == 403 and get_user_by_id(target["id"])["seller_base"] == 1
    op_user = _user("operator", ensure_operator(_uniq("tgo")))
    r = main["client"].post(f"/admin/users/{op_user['id']}/seller-base", data={"on": "1", "csrf_token": tok},
                            follow_redirects=False)
    assert get_user_by_id(op_user["id"])["seller_base"] in (0, None)      # оператору галочку не ставим


def test_page_shows_reference_points_team_and_critical():
    """Одни точки отсчёта («недавно», «до этого»), колонка «У команды» и критичная ошибка поштучно."""
    from app import db
    from tests.test_seller_pages_more import _done_tag
    a1 = _seller_chat(created_at="2026-09-01T10:00:00")
    op = db.get_analysis_by_id(a1)["operator_id"]
    a2 = _seller_chat(operator_id=op, created_at="2026-09-08T10:00:00")
    _done_tag(db, a1)
    _done_tag(db, a2, e_legend="yes")
    for _ in range(2):                              # в команде — хотя бы двое других продажников
        _done_tag(db, _seller_chat(created_at="2026-09-05T10:00:00"))
    main = _admin()["client"]
    t = main.get(f"/sellers/{op}").text
    for s in ("Крупно — Загрузка 2", "Сравнение: загрузка 2 против «до этого» (загрузка 1).", "<dt>Команда</dt>", ">Команда</span></th>",
              ">критично<", "1 случай в загрузке 2", "Недавно — загрузка 2"):
        assert s in t, s
    assert "чем в первой загрузке" not in t and "прошлой загрузке" not in t
    lst = main.get("/sellers").text
    # Ищем карточку после сетки: сверху могут идти алерт-плашки («Нужна встреча 1-на-1») с той же ссылкой
    card = lst[lst.index('class="sl-grid"'):]
    card = card[card.index(f'href="/sellers/{op}"'):]
    card = card[:card.index("</article>")]
    assert "прошлой загрузке" not in card
    assert ">Критично · 1&nbsp;из&nbsp;1</span>" in card and "· 1 случай в загрузке 2. Критичная ошибка" in card
