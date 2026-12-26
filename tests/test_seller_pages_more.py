"""Страницы базы продажника, дополнение: права на POST, ИИ не зовётся на GET, «back», суммы, вывод при лимите."""
import re

import pytest

from tests.test_features_nov import _uniq, _user      # первым: импорт приложения создаёт тестовую БД
from tests.test_seller_pages import _admin
from tests.test_seller_tags import _seller_chat
from tests.conftest import extract_csrf


def _boom(*a, **k):
    raise AssertionError("не должен звать ИИ и не должен запускать разметку")


def _no_ai(monkeypatch):
    from app.services import llm_analysis
    from app.services import seller_notes as N
    from app.services import seller_tags as S
    for mod, name in ((S, "start_tags"), (S, "_ask_tag"), (S, "_ask_check"), (N, "maybe_start"), (N, "_ask_note"),
                      (llm_analysis, "_call_json_output")):
        monkeypatch.setattr(mod, name, _boom)


def _over(monkeypatch):
    from app.services import budget
    monkeypatch.setattr(budget, "status", lambda now=None: {"level": "over", "spent": 12.5, "limit": 10.0,
                                                            "pct": 125.0, "bar": 100})


def _done_tag(db, aid, **states):
    from app.services import seller_taxonomy as T
    a = db.get_analysis_by_id(aid)
    res = {c: {"state": "no", "v": T.BY_CODE[c]["v"]} for c in T.AI_CODES}
    for c, s in states.items():
        res[c] = {"state": s, "v": T.BY_CODE[c]["v"], "quote": f"цитата {c}"}
    db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": res, "raw": {}, "phases": {"reached": 3},
                                   "model": "m"})


def test_post_403_without_access(monkeypatch):
    """Админ без галочки и оператор: все POST базы — 403, ничего не запускается и не пишется."""
    from app.db import ensure_operator, get_analysis_by_id, get_seller_overrides
    _no_ai(monkeypatch)
    aid = _seller_chat()
    a = get_analysis_by_id(aid)
    op, batch = a["operator_id"], a["batch_id"]
    bound = _admin(ensure_operator(_uniq("p403a")))
    operator = _user("operator", ensure_operator(_uniq("p403o")))
    for u in (bound, operator):
        c = u["client"]
        tok = extract_csrf(c.get("/").text)
        assert tok
        for url, data in ((f"/sellers/tag/{aid}/override", {"code": "e_goals", "state": "yes", "back": f"/sellers/{op}"}),
                          (f"/sellers/{op}/tag", {"ids": str(aid), "back": f"/sellers/{op}"}),
                          (f"/sellers/{op}/note/{batch}", {"back": f"/sellers/{op}"}),
                          ("/sellers/backfill", {})):
            r = c.post(url, data=dict(data, csrf_token=tok), follow_redirects=False)
            assert r.status_code == 403, (u["name"], url, r.status_code)
    assert get_seller_overrides([aid]).get(aid) in (None, {})


def test_get_pages_do_not_call_ai(monkeypatch):
    from app.db import get_analysis_by_id
    _no_ai(monkeypatch)
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    c = _admin()["client"]
    for url in ("/sellers", f"/sellers/{op}", f"/sellers/{op}/status"):
        assert c.get(url).status_code == 200, url


def test_back_to_other_site_goes_to_sellers(monkeypatch):
    from app.db import get_analysis_by_id
    _no_ai(monkeypatch)
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    c = _admin()["client"]
    tok = extract_csrf(c.get(f"/sellers/{op}").text)
    for back in ("//evil.com", "https://evil.com/sellers", "/sellers//evil.com", "/\\evil.com"):
        r = c.post(f"/sellers/tag/{aid}/override", data={"code": "e_goals", "state": "no", "back": back, "csrf_token": tok},
                   follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/sellers", back
    r = c.post(f"/sellers/{op}/tag", data={"ids": "999999999", "back": "//evil.com", "csrf_token": tok},
               follow_redirects=False)
    assert r.headers["location"] == "/sellers?tg=nothing"


def test_with_keeps_fragment_last():
    from app.routers.sellers import _with
    assert _with("/sellers/5?a=1&code=e_goals#drill", tg="started") == "/sellers/5?a=1&code=e_goals&tg=started#drill"
    assert _with("/sellers/5#drill", nt="busy") == "/sellers/5?nt=busy#drill"
    assert _with("/sellers/5?a=1", tg="x") == "/sellers/5?a=1&tg=x"


def test_no_dollars_for_admin_with_access(monkeypatch):
    """Админ с галочкой (не главный): в подтверждениях платных кнопок нет сумм — ни цены, ни бюджета."""
    from app.db import ensure_operator, get_analysis_by_id
    _over(monkeypatch)
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    t = _admin(ensure_operator(_uniq("nd")), seller_base=1)["client"].get(f"/sellers/{op}").text
    confirms = re.findall(r'data-confirm="([^"]*)"', t)
    assert len(confirms) >= 3                                         # «Всё равно разметить», «Написать вывод», «Разметить N»
    assert all("$" not in s for s in confirms), confirms
    assert any("Бюджет месяца на ИИ превышен." in s for s in confirms)
    main = _admin()["client"].get(f"/sellers/{op}").text            # главному — с суммами
    assert any("$" in s for s in re.findall(r'data-confirm="([^"]*)"', main))


def test_note_force_ignores_budget(monkeypatch):
    """«Написать / Обновить вывод» после подтверждения пишет и при превышенном лимите; сам (без кнопки) — нет."""
    from app import db
    from app.services import seller_notes as N
    _over(monkeypatch)
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.jobs, "start", lambda key, fn, *a, **k: fn(*a, **k) or True)
    aid = _seller_chat()
    a = db.get_analysis_by_id(aid)
    op, batch = a["operator_id"], a["batch_id"]
    _done_tag(db, aid, e_goals="yes")
    assert N.maybe_start(op, batch) == "budget" and calls == []
    c = _admin()["client"]
    tok = extract_csrf(c.get(f"/sellers/{op}").text)
    r = c.post(f"/sellers/{op}/note/{batch}", data={"back": f"/sellers/{op}?a={batch}#note", "csrf_token": tok},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/sellers/{op}?a={batch}&nt=started#note"
    assert len(calls) == 1 and db.get_seller_notes(op)[batch]["status"] == "done"


@pytest.mark.parametrize("nt, text_name", [("busy", "SELLER_NOTE_BUSY"), ("budget", "SELLER_NOTE_BUDGET"),
                                           ("nothing", "SELLER_NOTE_NOTHING")])
def test_note_messages_are_about_note(nt, text_name):
    from app import errors
    from app.db import get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    t = _admin()["client"].get(f"/sellers/{op}?nt={nt}").text
    assert getattr(errors, text_name) in t
    assert errors.SELLER_BUSY not in t and errors.SELLER_BUDGET_OVER not in t and errors.SELLER_NOTHING not in t


def test_notes_removed_from_address():
    from app.db import get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    t = _admin()["client"].get(f"/sellers/{op}?tg=started").text
    assert "history.replaceState" in t


def test_list_states_and_scale_note():
    """Список: «разбор пересоздан после разметки» — «разметка устарела», не «готово»; без сообщений — не «не размечено»;
    разные шкалы — подпись вместо пустоты."""
    from app import db, errors
    a1 = _seller_chat(created_at="2026-09-01T10:00:00")
    op = db.get_analysis_by_id(a1)["operator_id"]
    a2 = _seller_chat(operator_id=op, created_at="2026-09-02T10:00:00")
    _done_tag(db, a1)
    _done_tag(db, a2)
    db.save_llm_qualitative(a1, "md", "m", data={"phases": {"reached": 3}, "scale": 2, "overall": 7.0,
                                                  "scores": {"emotion": 7}})
    db.save_llm_qualitative(a2, "md", "m", data={"phases": {"reached": 4}, "overall": 6.0,     # старая шкала
                                                  "scores": {"emotion": 6}})
    a3 = _seller_chat(operator_id=op, batch=db.get_analysis_by_id(a2)["batch_id"], created_at="2026-09-02T10:00:00")
    db.claim_seller_tag(a3)
    db.fail_seller_tag(a3, errors.SELLER_NO_MESSAGES, None)
    t = _admin()["client"].get("/sellers").text
    row = t[t.index(f'href="/sellers/{op}"'):]
    row = row[:row.index("</article>")]
    assert "разметка устарела" in row and "размечено<" not in row and "не размечено" not in row
    assert "шкала сменилась" not in row and "с 7.0" not in row      # разные шкалы — оценки не сравниваем вовсе


def test_page_head_drill_and_single_upload():
    """Шапка «база от», раскрытие после ручной правки — «ИИ: …» и подпись цитаты; одна загрузка — без «Статус»;
    «Мало данных» без единого повода не ставится."""
    from app import db
    aid = _seller_chat(created_at="2026-09-05T10:00:00")
    a = db.get_analysis_by_id(aid)
    op, batch = a["operator_id"], a["batch_id"]
    _done_tag(db, aid, e_goals="yes")
    db.set_seller_override(aid, "e_goals", "no", None)
    c = _admin()["client"]
    t = c.get(f"/sellers/{op}?code=e_goals&cell={batch}").text
    assert "база от " in t
    assert "отмечено вручную" in t and "ИИ: есть" in t and "Цитата из переписки" in t   # автора не нашли — без имени
    assert ">Вывод<" not in t and "→" not in t.split("Ошибки", 1)[1].split("Критерии", 1)[0]
    a2 = _seller_chat(operator_id=op, created_at="2026-09-06T10:00:00")
    _done_tag(db, a2)
    t = c.get(f"/sellers/{op}").text
    from app.services import seller_taxonomy as T
    tbl = t.split("<h2>Ошибки</h2>", 1)[1].split("<h2>Сильные стороны</h2>", 1)[0]
    assert "<colgroup>" in tbl and ">Вывод<" in tbl

    def row(code):
        r = tbl[tbl.index(T.BY_CODE[code]["title"]):]
        return r[:r.index("</tr>")]
    assert "Мало данных" in row("e_goals")                              # повод был, но мало
    quiet = tbl.split("Ни разу не встретились", 1)[1]                  # до Ф4 не дошли ни разу — повода не было:
    assert T.BY_CODE["e_direct_offer"]["title"] in quiet                # пункт свёрнут, без «Мало данных»
    assert '<tr id="row-e_direct_offer"' not in tbl
