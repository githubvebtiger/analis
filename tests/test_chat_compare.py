"""Сравнение двух переписок: выбор пары, права, запуск ИИ, сохранённый результат, таблица данных."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.db import (create_user, ensure_operator, get_comparison, get_conn, save_analysis, save_chat,
                    save_llm_qualitative, get_user_by_username)
from app.main import app
from app.services import chat_compare as C
from tests.conftest import extract_csrf, login_client

_N = [0]


def _uniq(p):
    _N[0] += 1
    return f"{p}_{int(time.time() * 1000)}_{_N[0]}"


def _user(role="operator", op_id=None):
    name = _uniq("cmp_user")
    uid = create_user(name, "testpass12345", role=role, operator_id=op_id)
    return {"id": uid, "client": login_client(TestClient(app), name, "testpass12345")}


def _chat(op, uploader, client, lines, stage=2, data=None, batch=None):
    text = f"Переписка: Оператор ↔ {client}\n\n" + "\n".join(lines)
    chat_id = save_chat(op, client, f"{client}.pdf", len(lines), 2, {"transcript": text})
    full = {"results": [{"chat": {"client_name": client}, "qualitative": {}, "original_filename": f"{client}.pdf",
                         "metrics": {"median_response_seconds": 120, "min_response_seconds": 10, "max_response_seconds": 900,
                                     "n_response": 2, "chars_operator": 300, "chars_client": 100,
                                     "ratio_operator_over_client": 3.0}}]}
    aid = save_analysis(chat_id, op, len(lines), len(lines), {}, {}, {}, full_analysis=full, stage=stage,
                        uploaded_by=uploader, batch_id=batch or _uniq("b"))
    if data:
        save_llm_qualitative(aid, "## Разбор\n\n| Критерий | Балл |", "test-model", data)
    return aid


def _data(overall, sale, f3="achieved"):
    ph = {k: {"status": "achieved", "summary": "", "wins": [], "fails": []} for k in ("f2", "f3", "f4")}
    ph["f3"]["status"] = f3
    return {"overall": overall, "continuation_chance": 5, "client_type": "Контактный", "scale": 2,
            "scores": {"emotion": 8, "human": 8, "reactions": 7, "balance": 8, "finale": 8, "sale": sale},
            "strengths": [], "weaknesses": [], "recommendations": [], "missed_signals": [],
            "phases": {"reached": 4, **ph}}


A_LINES = ["[01.10 10:00] Оператор: привет, как сам?", "[01.10 10:05] Иван: норм, а что за тема?",
           "[01.10 10:06] Оператор: сам проверял по графикам, всё сошлось", "[02.10 09:00] Иван: звучит интересно"]
B_LINES = ["[03.10 10:00] Оператор: привет", "[03.10 10:05] Пётр: это развод какой-то",
           "[03.10 10:06] Оператор: ну так что, берёшь?", "[03.10 11:00] Пётр: отстань"]

AI_ANSWER = {
    "verdict": "В А оператор отвечает на сомнение доводом, в Б давит.", "stronger": "a",
    "a": {"strengths": [{"text": "Даёт довод по сути", "quote": "сам проверял по графикам, всё сошлось"},
                        {"text": "Без цитаты", "quote": ""}],
          "weaknesses": [{"text": "Выдуманная цитата снимается", "quote": "этого в переписке не было"}]},
    "b": {"strengths": [], "weaknesses": [{"text": "Давит на решение", "quote": "ну так что, берёшь?"},
                                           {"text": "Цитата из чужой переписки", "quote": "сам проверял по графикам, всё сошлось"}]},
    "differences": [{"aspect": "Ответ на сомнение", "a": "Довод", "b": "Давление", "better": "a"},
                    {"aspect": "", "a": "x", "b": "y", "better": "b"}],
    "learn_a": [], "learn_b": ["Отвечать доводом, а не торопить"],
}


@pytest.fixture
def pair():
    op1, op2 = ensure_operator(_uniq("cmp_op")), ensure_operator(_uniq("cmp_op"))
    u = _user()
    a = _chat(op1, u["id"], _uniq("Иван"), A_LINES, data=_data(8.0, 9))
    b = _chat(op2, u["id"], _uniq("Пётр"), B_LINES, data=_data(6.0, 4, f3="failed"))
    return {"u": u, "a": a, "b": b, "op1": op1, "op2": op2}


def _run(client, a, b, monkeypatch, force=None, answer=AI_ANSWER, calls=None):
    """POST /compare/run с подменённым ИИ; фоновая задача выполняется сразу."""
    from app import jobs
    from app.routers import compare as R
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def fake(system, user, tool, max_tokens=4000):
        if calls is not None:
            calls.append({"system": system, "user": user, "tool": tool})
        if isinstance(answer, Exception):
            raise answer
        return json.loads(json.dumps(answer))
    monkeypatch.setattr(C, "_call_claude_structured", fake)
    monkeypatch.setattr(jobs, "start", lambda key, fn, *args, **kw: (fn(*args, **kw), True)[1])
    token = extract_csrf(client.get("/compare").text)
    data = {"csrf_token": token, "a": str(a), "b": str(b)}
    if force:
        data["force"] = "1"
    return client.post("/compare/run", data=data, follow_redirects=False)


def test_compare_runs_ai_once_and_shows_result(pair, monkeypatch):
    c, a, b = pair["u"]["client"], pair["a"], pair["b"]
    calls = []
    r = _run(c, a, b, monkeypatch, calls=calls)
    assert r.status_code == 303 and r.headers["location"] == f"/compare?a={a}&b={b}"
    assert len(calls) == 1
    # ИИ получил оба текста, оба разбора и правила продажника; схема строгая
    assert "ПЕРЕПИСКА А" in calls[0]["user"] and "ПЕРЕПИСКА Б" in calls[0]["user"]
    assert "сам проверял по графикам" in calls[0]["user"] and "ну так что, берёшь?" in calls[0]["user"]
    assert "готовый разбор переписки А" in calls[0]["user"] and "## Разбор" in calls[0]["user"]
    assert "Сравни работу оператора" in calls[0]["system"] and "ЭТАП ПРОДАЖНИКА" in calls[0]["system"]
    assert calls[0]["tool"]["name"] == "compare_dialogues"
    cmp = get_comparison(b, a)
    assert cmp["status"] == "done" and cmp["result"]["a_id"] == a and cmp["model"]
    res = cmp["result"]
    # Цитаты проверены по тексту своей переписки: выдуманная и чужая сняты, пункты остались
    assert [p["quote"] for p in res["a"]["strengths"]] == ["сам проверял по графикам, всё сошлось", ""]
    assert res["a"]["strengths"][0]["who"] == "operator"
    assert res["a"]["weaknesses"] == [{"text": "Выдуманная цитата снимается", "quote": "", "who": ""}]
    assert [p["quote"] for p in res["b"]["weaknesses"]] == ["ну так что, берёшь?", ""]
    assert len(res["differences"]) == 1   # различие без названия темы отброшено
    page = c.get(r.headers["location"]).text
    assert "В А оператор отвечает на сомнение доводом" in page and page.count('cmp-win-tag a"') == 1 and "cmp-win-tag b" not in page
    assert "Достоинства" in page and "Недостатки" in page and "Даёт довод по сути" in page
    assert "Ключевые различия" in page and "Что перенять из другой переписки" in page and "Отвечать доводом" in page
    assert "Все данные рядом" in page and "Оценка ИИ" in page and "8.0 / 10" in page and "Продажа" in page
    # Повторный запуск той же пары (в любом порядке) без force ИИ не зовёт
    _run(c, b, a, monkeypatch, calls=calls)
    assert len(calls) == 1
    _run(c, a, b, monkeypatch, force=True, calls=calls)
    assert len(calls) == 2


def test_pair_opened_in_reverse_order_goes_to_the_order_it_was_compared_in(pair, monkeypatch):
    # ИИ пишет «в А», «в Б» прямо в тексте — готовое сравнение всегда показываем в порядке запуска
    c, a, b = pair["u"]["client"], pair["a"], pair["b"]
    calls = []
    _run(c, a, b, monkeypatch, calls=calls)
    r = c.get(f"/compare?a={b}&b={a}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/compare?a={a}&b={b}"
    page = c.get(f"/compare?a={b}&b={a}").text
    assert page.index("Даёт довод по сути") < page.index("Давит на решение") and "В А оператор отвечает" in page
    # Запуск той же пары наоборот из формы выбора: открывается готовое, ИИ не зовём
    r = _run(c, b, a, monkeypatch, calls=calls)
    assert len(calls) == 1 and c.get(r.headers["location"], follow_redirects=False).status_code == 303
    # Явное «Пересоздать» из перевёрнутого порядка берёт новый порядок
    _run(c, b, a, monkeypatch, force=True, calls=calls)
    assert len(calls) == 2 and get_comparison(a, b)["result"]["a_id"] == b
    assert c.get(f"/compare?a={b}&b={a}", follow_redirects=False).status_code == 200


def test_pair_rows_mark_the_better_value(pair):
    a, b = C.load_side(pair["a"]), C.load_side(pair["b"])
    rows = {r["label"]: r for r in C.pair_rows(a, b)}
    assert (rows["Оценка ИИ"]["a"], rows["Оценка ИИ"]["b"], rows["Оценка ИИ"]["better"]) == ("8.0 / 10", "6.0 / 10", "a")
    assert rows["Продажа"]["better"] == "a" and rows["Эмоциональность"]["better"] == ""
    assert (rows["Ф3 · возражения"]["a"], rows["Ф3 · возражения"]["b"], rows["Ф3 · возражения"]["better"]) == ("пройдена", "провал", "a")
    assert rows["Медиана времени ответа"]["a"] == "2 мин · мало данных" and rows["Медиана времени ответа"]["better"] == "" and rows["Сообщений"]["better"] == ""
    assert rows["Дней в переписке"]["a"] == "2" and rows["Дней в переписке"]["b"] == "1"
    assert C.src_key(a, b) == C.src_key(b, a) and C.src_key(a, b) != C.src_key({**a, "interim": True}, b)
    # Разница не видна в показанных числах — отметки нет; «не дошли» с провалом не сравниваем
    a2 = {**a, "data": {**a["data"], "overall": 7.04, "phases": {**a["data"]["phases"], "f3": {"status": "not_reached"}}}}
    b2 = {**b, "data": {**b["data"], "overall": 7.01}}
    rows2 = {r["label"]: r for r in C.pair_rows(a2, b2)}
    assert rows2["Оценка ИИ"]["a"] == rows2["Оценка ИИ"]["b"] == "7.0 / 10" and rows2["Оценка ИИ"]["better"] == ""
    assert (rows2["Ф3 · возражения"]["a"], rows2["Ф3 · возражения"]["b"], rows2["Ф3 · возражения"]["better"]) == ("не дошли", "провал", "")
    # Один разбор по новой шкале, другой по прежней — об этом предупреждаем
    b["data"] = {**b["data"], "scale": None}
    assert "по прежней, более мягкой шкале" in C.scale_note(a, b) and C.scale_note(a, a) == ""
    # строгая шкала продажника против прежней — тоже предупреждение, и про более мягкий разбор
    b["data"] = {**b["data"], "scale": 4}
    assert f"«{a['client']}»" in C.scale_note(a, b) and f"«{a['client']}»" in C.scale_note(b, a)


def test_access_and_pair_rules(pair, monkeypatch):
    c, a, b = pair["u"]["client"], pair["a"], pair["b"]
    # Чужая переписка: в списке выбора её нет, сравнить нельзя, статус не отдаётся
    other = _user()
    foreign = _chat(pair["op1"], other["id"], _uniq("Чужой"), A_LINES)
    page = c.get("/compare").text
    assert f'"id": {a}' in page and f'"id": {foreign}' not in page
    calls = []
    r = _run(c, a, foreign, monkeypatch, calls=calls)
    assert r.status_code == 303 and not calls and get_comparison(a, foreign) is None
    assert "не найдена" in c.get(r.headers["location"]).text
    assert c.get(f"/compare/status?a={a}&b={foreign}").status_code == 404
    # Разные роли и одна и та же переписка — понятный отказ, ИИ не зовём
    nab = _chat(pair["op1"], pair["u"]["id"], _uniq("Набив"), A_LINES, stage=1)
    r = _run(c, a, nab, monkeypatch, calls=calls)
    assert "только переписки одной роли" in c.get(r.headers["location"]).text and not calls
    r = _run(c, a, a, monkeypatch, calls=calls)
    assert "одна и та же переписка" in c.get(r.headers["location"]).text and not calls
    # Главный админ видит всё
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    adm = login_client(TestClient(app), "admin", "admin-test-password-ok")
    assert f'"id": {foreign}' in adm.get("/compare").text
    assert adm.get(f"/compare?a={a}&b={foreign}").status_code == 200
    # Без входа
    anon = TestClient(app)
    assert anon.get("/compare", follow_redirects=False).status_code == 302
    assert anon.get(f"/compare/status?a={a}&b={b}").status_code == 401


def test_errors_are_readable_and_previous_result_stays(pair, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    c, a, b = pair["u"]["client"], pair["a"], pair["b"]
    r = _run(c, a, b, monkeypatch, answer=LLMCallError("Сервис ИИ сейчас перегружен или недоступен — подождите несколько минут и повторите."))
    page = c.get(r.headers["location"]).text
    assert "Сравнение не получилось. Сервис ИИ сейчас перегружен" in page and "Попробовать ещё раз" in page
    assert c.get(f"/compare/status?a={a}&b={b}").json() == {"status": "error"}
    _run(c, a, b, monkeypatch, force=True)
    # Сбой при пересоздании: прошлый результат остаётся на странице
    _run(c, a, b, monkeypatch, force=True, answer=RuntimeError("boom"))
    page = c.get(f"/compare?a={a}&b={b}").text
    assert "На сервере произошёл сбой" in page and "Показано прошлое сравнение" in page and "boom" not in page
    assert "В А оператор отвечает на сомнение доводом" in page
    # Нет ключа ИИ — сообщение, а не запуск
    monkeypatch.setattr(C, "_call_claude_structured", lambda *a_, **k: pytest.fail("ИИ не должен вызываться"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    token = extract_csrf(c.get("/compare").text)
    a2 = _chat(pair["op1"], pair["u"]["id"], _uniq("Ещё"), A_LINES)
    r = c.post("/compare/run", data={"csrf_token": token, "a": str(a2), "b": str(b)}, follow_redirects=False)
    assert r.headers["location"].endswith("notice=no_key") and "ИИ не подключён" in c.get(r.headers["location"]).text


def test_stale_running_and_changed_text(pair, monkeypatch):
    from app.db import claim_comparison, fail_comparison, update_chat_transcript
    c, a, b = pair["u"]["client"], pair["a"], pair["b"]
    assert claim_comparison(a, b, 2, pair["u"]["id"]) and not claim_comparison(b, a, 2, pair["u"]["id"])
    assert "ИИ читает обе переписки" in c.get(f"/compare?a={a}&b={b}").text
    conn = get_conn()
    conn.execute("UPDATE chat_comparisons SET started_at = '2026-01-01T00:00:00' WHERE lo_id = ? AND hi_id = ?", tuple(sorted((a, b))))
    conn.commit()
    conn.close()
    cmp = get_comparison(a, b)
    assert cmp["status"] == "error" and "прервался" in cmp["error"]
    assert claim_comparison(a, b, 2, pair["u"]["id"])   # зависший запуск можно перезапустить
    calls = []
    _run(c, a, b, monkeypatch, force=True, calls=calls)
    assert not calls and get_comparison(a, b)["status"] == "running"   # пока идёт — второй запуск не стартует
    fail_comparison(a, b, "сбой")
    _run(c, a, b, monkeypatch, force=True, calls=calls)
    assert len(calls) == 1 and get_comparison(a, b)["status"] == "done"
    assert "поменялся" not in c.get(f"/compare?a={a}&b={b}").text
    chat_id = get_conn().execute("SELECT chat_id FROM analyses WHERE id = ?", (a,)).fetchone()[0]
    update_chat_transcript(chat_id, "Переписка: Оператор ↔ Иван\n\n[01.10 10:00] Оператор: другой текст")
    assert "текст или разбор одной из переписок поменялся" in c.get(f"/compare?a={a}&b={b}").text


def test_nav_and_report_link(pair):
    c, a = pair["u"]["client"], pair["a"]
    page = c.get(f"/analysis/{a}").text
    assert f'href="/compare?a={a}"' in page and 'href="/compare"' in page
    picker = c.get(f"/compare?a={a}").text
    assert f'id="cmp-a" value="{a}"' in picker and "Переписка Б" in picker and "Анализ ИИ платный" in picker


def test_quotes_who_said_it_and_prompt_for_stage1(pair):
    a, b = C.load_side(pair["a"]), C.load_side(pair["b"])
    raw = {"verdict": "x", "stronger": "equal", "differences": [], "learn_a": [], "learn_b": [],
           "a": {"strengths": [{"text": "Собеседник сам заинтересовался", "quote": "Собеседник: «звучит интересно»"},
                               {"text": "Знаки и регистр не мешают", "quote": "Сам проверял по графикам — всё сошлось!"},
                               {"text": "Слишком короткая цитата", "quote": "норм"}], "weaknesses": []},
           "b": "мусор вместо объекта"}
    res = C._clean(raw, a, b)
    assert res["a"]["strengths"][0] == {"text": "Собеседник сам заинтересовался", "quote": "звучит интересно", "who": "client"}
    assert res["a"]["strengths"][1]["quote"] and res["a"]["strengths"][1]["who"] == "operator"
    assert res["a"]["strengths"][2]["quote"] == "" and res["b"] == {"strengths": [], "weaknesses": []}
    # Набивщик: те же правила, что в его разборах, — служебные куски скрипта в оценку не идут
    s1, s2 = C.system_compare(1), C.system_compare(2)
    assert "НЕ учитывай реплики, помеченные" in s1 and "Оценивай ВЕСЬ диалог целиком" not in s1 and "набивщика" in s1
    assert "ЭТАП ПРОДАЖНИКА" in s2 and "ЭТАП ПРОДАЖНИКА" not in s1 and "но здесь это и так есть" in s2


def test_history_lists_saved_comparisons_for_those_who_may_open_them(pair, monkeypatch):
    from app.db import delete_analysis
    from app.services.llm_analysis import LLMCallError
    c, a, b, uid = pair["u"]["client"], pair["a"], pair["b"], pair["u"]["id"]
    assert "Сравнений пока нет" in c.get("/compare").text and C.history(uid) == []
    # Пару сравнили в порядке «Б, А» — история ведёт на тот же порядок, без переадресации
    _run(c, b, a, monkeypatch)
    h = C.history(uid)
    assert [(x["a"]["id"], x["b"]["id"], x["state"], x["stronger"]) for x in h] == [(b, a, "done", "a")]
    page = c.get("/compare").text
    assert "История сравнений" in page and f'href="/compare?a={b}&b={a}"' in page and "Сильнее А" in page
    assert c.get(f"/compare?a={b}&b={a}", follow_redirects=False).status_code == 200
    # На странице самой пары строка помечена как открытая
    assert "открыто сейчас" in c.get(f"/compare?a={b}&b={a}").text and "открыто сейчас" not in page
    # Неудачная попытка без результата тоже видна — к ней можно вернуться и повторить
    a2 = _chat(pair["op1"], uid, _uniq("Сбой"), A_LINES)
    _run(c, a2, b, monkeypatch, answer=LLMCallError("Сервис ИИ сейчас перегружен."))
    states = {frozenset((x["a"]["id"], x["b"]["id"])): x["state"] for x in C.history(uid)}
    assert states[frozenset((a2, b))] == "error" and "Не получилось" in c.get("/compare").text
    # Сбой при пересоздании готового сравнения: в истории оно остаётся готовым
    _run(c, b, a, monkeypatch, force=True, answer=RuntimeError("boom"))
    assert {(x["a"]["id"], x["b"]["id"]): x["state"] for x in C.history(uid)}[(b, a)] == "done"
    # Чужие сравнения не показываем; главный админ видит все
    other = _user()
    assert C.history(other["id"]) == [] and "Сравнений пока нет" in other["client"].get("/compare").text
    assert any(x["a"]["id"] == b and x["b"]["id"] == a for x in C.history(None))
    # Пара из своей и чужой переписки (её мог сравнить только главный админ) — не видна ни одному из двоих
    from app.db import claim_comparison, get_conn
    mine, theirs = _chat(pair["op1"], uid, _uniq("Моя"), A_LINES), _chat(pair["op1"], other["id"], _uniq("Его"), B_LINES)
    assert claim_comparison(mine, theirs, 2, None)
    mixed = {mine, theirs}
    assert all({x["a"]["id"], x["b"]["id"]} != mixed for x in C.history(uid) + C.history(other["id"]))
    assert any({x["a"]["id"], x["b"]["id"]} == mixed for x in C.history(None))
    # Запуск, процесс которого давно умер, не висит в истории как «идёт»
    with get_conn() as conn:
        conn.execute("UPDATE chat_comparisons SET started_at = '2000-01-01T00:00:00' WHERE lo_id = ? AND hi_id = ?",
                     (min(mixed), max(mixed)))
    assert [x["state"] for x in C.history(None) if {x["a"]["id"], x["b"]["id"]} == mixed] == ["error"]
    # Свежие сверху
    ats = [x["at"] for x in C.history(uid)]
    assert ats == sorted(ats, reverse=True)
    # Удалили переписку — её сравнения из истории уходят
    assert delete_analysis(a)
    assert [{x["a"]["id"], x["b"]["id"]} for x in C.history(uid)] == [{a2, b}]
