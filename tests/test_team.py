"""Вкладка «Команда»: пункт × продажник по «недавно» каждого и вывод ИИ «что тренировать команде» (ИИ не зовётся)."""
from tests.test_features_nov import _uniq, _user      # первым: импорт приложения создаёт тестовую БД
from tests.test_seller_pages import _admin
from tests.test_seller_pages_more import _done_tag
from tests.test_seller_tags import _seller_chat
from tests.conftest import extract_csrf


def _only(monkeypatch, ops):
    """В общей тестовой БД есть продажники других тестов — команда здесь только из ops."""
    from app.services import seller_base as B
    orig = B._load
    monkeypatch.setattr(B, "_load", lambda op=None: [c for c in orig(op) if op is not None or c["operator_id"] in ops])
    monkeypatch.setattr(B, "_matrix_cache", {})                     # кэш общий на процесс — у каждого теста свой


def _team(monkeypatch, legend_by_seller=(2, 1, 0), dates=None):
    """Три продажника по 3 переписки; у каждого e_legend в первых N переписках."""
    from app import db
    ops = []
    for k, n_yes in enumerate(legend_by_seller):
        op, batch = None, _uniq("tb")
        for m in range(3):                         # одна загрузка на продажника — все три переписки в его «недавно»
            aid = _seller_chat(operator_id=op, batch=batch, created_at=(dates or {}).get(k, "2026-12-01T10:00:00"))
            op = op or db.get_analysis_by_id(aid)["operator_id"]
            _done_tag(db, aid, s_warm="yes", **({"e_legend": "yes"} if m < n_yes else {}))
        ops.append(op)
    _only(monkeypatch, set(ops))
    return ops


def test_matrix_groups_common_and_some(monkeypatch):
    from app.services import seller_base as B
    ops = _team(monkeypatch)
    m = B.team_matrix()
    assert m["n_ops"] == 3 and m["n_chats"] == 9 and {o["operator_id"] for o in m["ops"]} == set(ops)
    r = next(x for x in m["rows"]["error"] if x["code"] == "e_legend")
    assert r["n_with"] == 2 and r["team"]["yes"] == 3 and r["team"]["applicable"] == 9
    assert r["group"] == "common" and r["critical"]                 # у 2 из 3 — общая
    assert m["rows"]["error"][0]["code"] == "e_legend"              # сначала то, что у большего числа продажников
    assert next(x for x in m["rows"]["error"] if x["code"] == "e_goals")["group"] == "none"


def test_matrix_skips_hidden_and_stale(monkeypatch):
    from app import db
    from app.services import seller_base as B
    ops = _team(monkeypatch, dates={2: "2026-08-01T10:00:00"})      # третий не загружал больше 60 дней
    m = B.team_matrix()
    assert m["n_ops"] == 2 and len(m["old"]) == 1
    r = next(x for x in m["rows"]["error"] if x["code"] == "e_legend")
    assert r["group"] == "common" and r["n_with"] == 2              # у 2 из 2
    conn = db.get_conn()
    conn.execute("UPDATE operators SET hidden = 1 WHERE id = ?", (ops[0],))
    conn.commit()
    conn.close()
    B._matrix_cache.clear()
    assert B.team_matrix()["n_ops"] == 1


def test_page_and_note(monkeypatch):
    from app.services import seller_base as B
    from app.services import team_notes as TN
    _team(monkeypatch)
    main = _admin()["client"]
    t = main.get("/sellers/team").text
    for s in ("Команда", "Общие — у половины команды и больше", "Вся команда", "У скольких", "Написать вывод",
              'id="row-e_legend"', ">критично<", "Вывода пока нет"):
        assert s in t, s
    calls = []
    monkeypatch.setattr(TN.jobs, "start", lambda key, fn, *a, **k: fn(*a, **k) or True)
    monkeypatch.setattr(TN, "_ask", lambda p: calls.append(p) or {
        "summary": "Легенду ломают у двух из трёх продажников.",
        "train": [{"code": "e_legend", "problem": "Ломают легенду.", "practice": "Разобрать на планёрке."},
                  {"code": "s_warm", "problem": "не ошибка", "practice": "-"},
                  {"code": "e_legend", "problem": "повтор", "practice": "-"}, {"code": "xx", "problem": "чужой код", "practice": "-"}],
        "keep": [{"code": "s_warm", "text": "Держать тёплый тон."}, {"code": "e_goals", "text": "не сильная сторона"}]})
    r = main.post("/sellers/team/note", data={"csrf_token": extract_csrf(t)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/sellers/team?tn=started"
    body = calls[0]["messages"][0]["content"]
    assert "e_legend" in body and "у 2 из 3 продажников" in body and "[критичная]" in body
    from app.db import get_team_note
    import json
    res = json.loads(get_team_note()["result_json"])
    assert [x["code"] for x in res["train"]] == ["e_legend"] and [x["code"] for x in res["keep"]] == ["s_warm"]
    t = main.get("/sellers/team").text
    assert "Легенду ломают у двух из трёх продажников." in t and "Разобрать на планёрке." in t
    assert "Написать заново" in t and "Цифры изменились" not in t
    monkeypatch.setattr(B, "team_matrix", lambda orig=B.team_matrix: dict(orig(), src="другие цифры"))
    assert "Цифры изменились" in main.get("/sellers/team").text


def test_note_nothing_with_one_seller(monkeypatch):
    from app import db
    from app.services import team_notes as TN
    aid = _seller_chat()
    _done_tag(db, aid, e_legend="yes")
    _only(monkeypatch, {db.get_analysis_by_id(aid)["operator_id"]})
    monkeypatch.setattr(TN, "_ask", lambda p: (_ for _ in ()).throw(AssertionError("не должен звать ИИ")))
    assert TN.start() == "nothing"
    assert "Сравнивать пока не с кем" in _admin()["client"].get("/sellers/team").text


def test_team_page_needs_seller_base_access():
    from app.db import ensure_operator
    op = _user("operator", ensure_operator(_uniq("op")))["client"]
    assert op.get("/sellers/team").status_code == 403
    assert op.post("/sellers/team/note", data={}).status_code in (403, 400)


def test_untagged_seller_not_counted_and_critical_never_few(monkeypatch):
    """Продажник без разметки в «недавно» — не в знаменателе; критичная с редким поводом — не «мало данных»."""
    from app import db
    from app.services import seller_base as B
    ops = []
    for k in range(2):                                               # по одной переписке: повод у команды — в 2
        aid = _seller_chat(created_at="2026-12-01T10:00:00")
        _done_tag(db, aid, e_legend="yes", e_goals="yes")
        ops.append(db.get_analysis_by_id(aid)["operator_id"])
    raw = _seller_chat(created_at="2026-12-01T10:00:00")              # без разметки
    ops.append(db.get_analysis_by_id(raw)["operator_id"])
    _only(monkeypatch, set(ops))
    m = B.team_matrix()
    assert m["n_ops"] == 2 and len(m["untagged"]) == 1
    leg = next(x for x in m["rows"]["error"] if x["code"] == "e_legend")
    goals = next(x for x in m["rows"]["error"] if x["code"] == "e_goals")
    assert not leg["few"] and leg["group"] == "common" and leg["n_app"] == 2      # критичная: важен каждый случай
    assert goals["few"] and goals["group"] == "some"


def test_clean_drops_codes_nobody_had():
    from app.services import team_notes as TN
    m = {"rows": {"error": [{"code": "e_legend", "kind": "error", "n_with": 2, "few": False},
                            {"code": "e_goals", "kind": "error", "n_with": 0, "few": False},
                            {"code": "e_pushes", "kind": "error", "n_with": 1, "few": True}],
                  "strength": [{"code": "s_warm", "kind": "strength", "n_with": 3, "few": False},
                               {"code": "s_story", "kind": "strength", "n_with": 0, "few": False}]}}
    out = TN.clean({"summary": "x", "train": [{"code": c, "problem": "t", "practice": "p"} for c in ("e_goals", "e_pushes", "e_legend")],
                    "keep": [{"code": c, "text": "t"} for c in ("s_story", "s_warm")]}, m)
    assert [x["code"] for x in out["train"]] == ["e_legend"] and [x["code"] for x in out["keep"]] == ["s_warm"]
