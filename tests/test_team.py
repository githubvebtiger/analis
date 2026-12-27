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


def test_matrix_trend_arrows(monkeypatch):
    """Пункт 11: динамика по загрузкам — у продажника с 2+ загрузками у ячейки матрицы есть статус-стрелка.
    Твёрдый статус — от 6 переписок с поводом с каждой стороны (иначе «мало данных», стрелки нет)."""
    from app import db
    from app.services import seller_base as B
    ops = []
    for who, (day1, s1), (day2, s2) in ((0, ("01", "yes"), ("10", "no")),     # исправляется
                                        (1, ("01", "no"), ("10", "yes"))):    # и обратная — появилась и держится
        op = None
        # суффикс обязателен: time_ns на Windows грубый, два вызова подряд могут дать одинаковое число
        for batch, day, state in ((f"{_uniq('tt')}a", day1, s1), (f"{_uniq('tt')}b", day2, s2)):
            for i in range(6):
                aid = _seller_chat(operator_id=op, batch=batch, created_at=f"2026-12-{day}T1{i}:00:00")
                op = op or db.get_analysis_by_id(aid)["operator_id"]
                _done_tag(db, aid, e_legend=state)
        ops.append(op)
    _only(monkeypatch, set(ops))
    m = B.team_matrix()
    r = next(x for x in m["rows"]["error"] if x["code"] == "e_legend")
    by_op = {c["operator_id"]: c for c in r["cells"]}
    assert by_op[ops[0]]["trend"]["tone"] == "win" and by_op[ops[0]]["trend"]["label"]
    assert by_op[ops[1]]["trend"]["tone"] == "lose"


def test_alert_needs_one_on_one(monkeypatch):
    """Пункт 12: твёрдое ухудшение по загрузкам — алерт «Нужна встреча 1-на-1».
    Отображение плашки временно скрыто, но данные алёрта в build_list считаются."""
    from app import db
    from app.services import seller_base as B
    from app.services import seller_taxonomy as T
    op = None
    for batch, day, state in ((f"{_uniq('al')}a", "01", "no"), (f"{_uniq('al')}b", "10", "yes")):
        for i in range(6):                                 # ошибка появилась во второй загрузке и держится
            aid = _seller_chat(operator_id=op, batch=batch, created_at=f"2026-12-{day}T1{i}:00:00")
            op = op or db.get_analysis_by_id(aid)["operator_id"]
            _done_tag(db, aid, e_goals=state)
    _only(monkeypatch, {op})
    s = next(x for x in B.build_list() if x["operator_id"] == op)
    assert s["alert"] and s["alert"]["item"] == T.BY_CODE["e_goals"]["title"]
    assert s["alert"]["label"]
    t = _admin()["client"].get("/sellers").text
    # Плашку скрыли по просьбе («пока»): данные алёрта считаются, но на странице не показываются
    assert "Нужна встреча 1-на-1" not in t


def test_personal_plan_goal_check_and_limit(monkeypatch):
    """Пункт 14: личный план — цель «исправить ошибку» со статусом авто-проверки, лимит двух пунктов, снятие."""
    from app import db
    from app.services import seller_base as B
    op = None
    batches = []
    for batch, day, state in ((f"{_uniq('pl')}a", "01", "yes"), (f"{_uniq('pl')}b", "10", "no")):
        batches.append(batch)
        for i in range(6):
            aid = _seller_chat(operator_id=op, batch=batch, created_at=f"2026-12-{day}T1{i}:00:00")
            op = op or db.get_analysis_by_id(aid)["operator_id"]
            _done_tag(db, aid, e_goals=state)
    _only(monkeypatch, {op})
    db.set_seller_goal(op, "e_goals", batches[0])            # цель поставили на загрузку 1
    page = B.build_page(op, viewer=None, with_team=False)
    g = page["goals"][0]
    assert g["code"] == "e_goals" and g["base_num"] == 1
    assert g["status"]["code"] == "better" and g["status"]["label"] == "цель достигнута"
    assert g["now"]["yes"] == 0 and g["now"]["applicable"] == 6
    assert page["goals_full"] is False
    # в выборке нет уже поставленной цели; пункты, ни разу не сработавшие, не предлагаются (quiet)
    assert not any(o["code"] == "e_goals" for o in page["goal_options"])
    # страница: блок «Личный план» со статусом; GET и POST — одна сессия (иначе CSRF-кука чужая)
    main = _admin()["client"]
    t = main.get(f"/sellers/{op}?b={batches[1]}").text
    assert "Личный план" in t and "цель достигнута" in t and 'id="plan"' in t
    # вторая цель ставится, третья — отказ
    tok = extract_csrf(t)
    r = main.post(f"/sellers/{op}/goals", data={"csrf_token": tok, "code": "e_legend", "act": "add",
                                                "back": f"/sellers/{op}?b={batches[1]}"}, follow_redirects=False)
    assert r.status_code == 303
    r = main.post(f"/sellers/{op}/goals", data={"csrf_token": tok, "code": "e_reminders", "act": "add",
                                                "back": f"/sellers/{op}?b={batches[1]}"})
    assert r.status_code == 403
    assert len(db.get_seller_goals(op)) == 2
    # снятие
    t2 = main.get(f"/sellers/{op}?b={batches[1]}").text
    r = main.post(f"/sellers/{op}/goals", data={"csrf_token": extract_csrf(t2), "code": "e_goals",
                                                "act": "remove", "back": f"/sellers/{op}?b={batches[1]}"},
                  follow_redirects=False)
    assert r.status_code == 303 and [x["code"] for x in db.get_seller_goals(op)] == ["e_legend"]


def test_plays_library_examples(monkeypatch):
    """Пункт 15: библиотека лучших приёмов — по каждой сработавшей сильной стороне топ примеров с цитатой."""
    from app import db
    from app.services import seller_base as B
    op = None
    batch = f"{_uniq('pa')}x"
    ids = []
    for i in range(3):
        aid = _seller_chat(operator_id=op, batch=batch, created_at=f"2026-12-0{i + 1}T10:00:00")
        op = op or db.get_analysis_by_id(aid)["operator_id"]
        _done_tag(db, aid, **({"s_warm": "yes"} if i < 2 else {}))
        ids.append(aid)
    _only(monkeypatch, {op})
    page = B.build_page(op, viewer=None, with_team=False)
    pl = next((x for x in page["plays"] if x["code"] == "s_warm"), None)
    assert pl and pl["n"] == 2 and len(pl["examples"]) == 2
    assert {e["id"] for e in pl["examples"]} == set(ids[:2])
    assert all(e["quote"] == "цитата s_warm" for e in pl["examples"])
    # страница: блок с примерами и цитатой
    t = _admin()["client"].get(f"/sellers/{op}").text
    assert "Лучшие приёмы" in t and 'id="plays"' in t and "цитата s_warm" in t


def test_sellers_compare(monkeypatch):
    """Сравнение приёмов между продажниками: два продажника, их лучшие переписки по одному
    пункту рядом — с цитатами, счётчиками и вкладкой на странице."""
    from app import db
    from app.services import seller_base as B
    ops, ids = [], []
    for k in range(2):
        op, batch = None, f"{_uniq('cv')}k"
        for i in range(2):
            aid = _seller_chat(operator_id=op, batch=batch, created_at=f"2026-12-0{k * 2 + i + 1}T10:00:00")
            op = op or db.get_analysis_by_id(aid)["operator_id"]
            _done_tag(db, aid, s_warm="yes")
            ids.append(aid)
        ops.append(op)
    _only(monkeypatch, set(ops))
    assert {o["operator_id"] for o in B.compare_operators()} == set(ops)
    vs = B.compare_plays(ops[0], ops[1])
    assert vs and vs["item"]["code"] == "s_warm"
    assert [s["n"] for s in vs["sides"]] == [2, 2]
    assert {e["id"] for e in vs["sides"][0]["examples"]} == set(ids[:2])
    assert all(e["quote"] == "цитата s_warm" for s in vs["sides"] for e in s["examples"])
    # страница: вкладка активна, оба продажника, цитаты; ссылка из «Лучших приёмов» ведёт сюда
    main = _admin()["client"]
    t = main.get(f"/sellers/compare?a={ops[0]}&b={ops[1]}").text
    assert "Сравнение приёмов" in t and 'href="/sellers/compare" aria-current="page"' in t
    assert "цитата s_warm" in t and f"/sellers/{ops[0]}" in t and f"/sellers/{ops[1]}" in t
    p = main.get(f"/sellers/{ops[0]}").text
    assert f'/sellers/compare?a={ops[0]}' in p


def test_others_gap_and_month_errors(monkeypatch):
    """«Как у лучших»: где другие продажники впереди — строка с примером лидера и ссылкой
    на сравнение; «Топ-ошибки за месяц» — за 30 дней, с прошлым месяцем для сравнения."""
    from app import db
    from datetime import datetime, timedelta
    from app.services import seller_base as B
    now = datetime.now()
    ops = []
    for k, n_warm in enumerate((1, 2)):
        op = None
        # свежая загрузка (этот месяц) + у ops[0] ещё и месячной давности — для сравнения периодов
        batches = [(_uniq("og"), (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S"))]
        if k == 0:
            batches.append((_uniq("old"), (now - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%S")))
        for bix, (batch, at) in enumerate(batches):
            for i in range(2):
                aid = _seller_chat(operator_id=op, batch=batch, created_at=at)
                op = op or db.get_analysis_by_id(aid)["operator_id"]
                # в свежей загрузке — s_warm (для отставания); у ops[0] ещё e_legend:
                # один раз в свежей (этот месяц) и дважды в давней (прошлый месяц)
                kw = {}
                if bix == 0:
                    if i < n_warm:
                        kw["s_warm"] = "yes"
                    if k == 0 and i == 1:
                        kw["e_legend"] = "yes"
                elif k == 0:
                    kw["e_legend"] = "yes"
                _done_tag(db, aid, **kw)
        ops.append(op)
    _only(monkeypatch, set(ops))
    gap = B.others_gap(ops[0], viewer=None)
    assert gap, gap
    r0 = gap[0]
    assert r0["code"] == "s_warm" and r0["n_me"] == 1 and r0["n_top"] == 2
    assert r0["top_op"] == ops[1] and r0["example"]["quote"] == "цитата s_warm"
    assert r0["example"]["can_open"] is False            # viewer=None — открывать нельзя
    assert B.others_gap(ops[1], viewer=None) == []      # ops[1] — лидер, отставать не от чего
    # «Топ-ошибки за месяц»: e_legend — 1 раз из 2 в свежей загрузке, в прошлый месяц было 2 из 2
    page = B.build_page(ops[0], viewer=None, with_team=False)
    me = next((x for x in page["month_errors"] if x["code"] == "e_legend"), None)
    assert me and me["yes"] == 1 and me["of"] == 2 and me["prev_yes"] == 2 and me["prev_of"] == 2
    main = _admin()["client"]
    t = main.get(f"/sellers/{ops[0]}").text
    assert "Как у лучших" in t and 'id="others"' in t and "Топ-ошибки за месяц" in t
    assert f"/sellers/compare?a={ops[0]}&b={ops[1]}&code=s_warm" in t
    assert "Как у лучших" not in main.get(f"/sellers/{ops[1]}").text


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
