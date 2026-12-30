"""Поиск по перепискам (/search) и данные графика «Динамика» на странице оператора."""
import time

import pytest
from fastapi.testclient import TestClient

from app.db import (get_conn, create_user, ensure_operator, get_user_by_username, save_chat, save_analysis,
                    save_group_summary, get_search_corpus)
from app.main import app
from app.services.chat_search import search_chats, norm, parse_messages
from app.services.dynamics import dynamics_points
from tests.conftest import login_client


def _transcript(client: str, lines: list) -> str:
    return "\n".join([f"Переписка: Оператор ↔ {client}", ""] + lines)


def _row(client: str, lines: list, aid: int = 1, stage: int = 1) -> dict:
    return {"analysis_id": aid, "client_name": client, "operator_name": "Оп", "stage": stage,
            "created_at": "2026-11-01T10:00:00", "transcript": _transcript(client, lines)}


# ── Поиск: чистая функция ────────────────────────────────────────────────────

def test_norm_keeps_length_and_folds_yo():
    s = "ЁЛКА Ёж ещё"
    assert norm(s) == "елка еж еще"
    assert len(norm(s)) == len(s)


def test_search_cyrillic_case_insensitive():
    row = _row("Иван", ["[01.11 10:00] Иван: ПРИВЕТ, как дела?", "[01.11 10:01] Оператор: Привет!"])
    res = search_chats([row], "привет")
    assert res["total"] == 2 and res["chats"] == 1
    html = [str(m["html"]) for m in res["groups"][0]["matches"]]
    assert "<mark>ПРИВЕТ</mark>" in html[0]
    assert "<mark>Привет</mark>" in html[1]


def test_search_yo_e_both_ways():
    row = _row("Пётр", ["[01.11 10:00] Пётр: Ещё не решил", "[01.11 10:01] Оператор: еще подумаешь"])
    assert search_chats([row], "ещё")["total"] == 2
    assert search_chats([row], "ЕЩЕ")["total"] == 2


def test_search_speaker_filter_and_name_not_matched():
    row = _row("Анна", ["[01.11 10:00] Анна: люблю кофе", "[01.11 10:01] Оператор: и я кофе",
                        "[01.11 10:02] Оператор: Анна, а чай?"])
    assert search_chats([row], "кофе", who="client")["total"] == 1
    ops = search_chats([row], "кофе", who="operator")
    assert ops["total"] == 1 and ops["groups"][0]["matches"][0]["role"] == "operator"
    # Имя говорящего не ищется, только текст: «Анна» есть лишь в тексте реплики оператора
    assert search_chats([row], "анна")["total"] == 1


def test_search_context_and_multiline_message():
    msgs = parse_messages(_transcript("Ия", ["[01.11 10:00] Ия: первая", "вторая строка",
                                             "[01.11 10:01] Оператор: ответ"]))
    assert [m["text"] for m in msgs] == ["первая\nвторая строка", "ответ"]
    res = search_chats([_row("Ия", ["[01.11 10:00] Ия: раз", "[01.11 10:01] Оператор: два слово",
                                    "[01.11 10:02] Ия: три"])], "слово")
    m = res["groups"][0]["matches"][0]
    assert m["before"]["text"] == "раз" and m["after"]["text"] == "три"


def test_search_escapes_html():
    row = _row("Хакер", ["[01.11 10:00] Хакер: <script>alert(1)</script> привет"])
    m = search_chats([row], "script")["groups"][0]["matches"][0]
    html = str(m["html"])
    assert "<script>" not in html
    assert "&lt;<mark>script</mark>&gt;" in html


def test_search_cap_and_short_query():
    row = _row("Б", [f"[01.11 10:{i:02d}] Б: да да" for i in range(30)])
    res = search_chats([row] * 10, "да", limit=200)
    assert res["total"] == 300 and res["shown"] == 200 and res["capped"]
    assert search_chats([row], "д")["total"] == 0


# ── Поиск: страница и модель доступа ─────────────────────────────────────────

@pytest.fixture
def two_uploaders():
    ts = time.time()
    op_id = ensure_operator(f"srch_op_{ts}")
    users = {}
    for nm in ("a", "b"):
        uname = f"srch_{nm}_{ts}"
        create_user(uname, "testpass12345", role="operator", operator_id=op_id)
        users[nm] = get_user_by_username(uname)
    mine = save_chat(op_id, f"Свой_{ts}", "a.pdf", 2, 1,
                     {"transcript": _transcript("Свой", ["[01.11 10:00] Свой: уникальныйзапрос мой"])})
    save_analysis(mine, op_id, 2, 2, {}, {}, {}, stage=1, uploaded_by=users["a"]["id"])
    other = save_chat(op_id, f"Чужой_{ts}", "b.pdf", 2, 1,
                      {"transcript": _transcript("Чужой", ["[01.11 10:00] Чужой: уникальныйзапрос чужой <b>x</b>"])})
    save_analysis(other, op_id, 2, 2, {}, {}, {}, stage=2, uploaded_by=users["b"]["id"])
    return users


def test_search_page_access_model(client: TestClient, two_uploaders):
    login_client(client, two_uploaders["a"]["username"], "testpass12345")
    r = client.get("/search", params={"q": "УникальныйЗапрос"})
    assert r.status_code == 200
    assert "мой" in r.text and "чужой" not in r.text
    assert "Найдено 1 совпадение в 1 переписке" in r.text
    # Оператору фильтр по оператору не показываем
    assert 'name="op"' not in r.text


def test_search_corpus_respects_uploader(two_uploaders):
    rows = get_search_corpus(uploaded_by=two_uploaders["b"]["id"])
    assert rows and all(r["uploaded_by"] == two_uploaders["b"]["id"] for r in rows)
    assert any("чужой" in r["transcript"] for r in rows)


def test_search_page_admin_sees_all_and_escapes(client: TestClient, two_uploaders):
    if not get_user_by_username("srch_admin"):
        create_user("srch_admin", "admin-test-password-ok", role="admin")
    login_client(client, "srch_admin", "admin-test-password-ok")
    r = client.get("/search", params={"q": "уникальныйзапрос"})
    assert r.status_code == 200
    assert "мой" in r.text and "чужой" in r.text
    assert "<b>x</b>" not in r.text and "&lt;b&gt;x&lt;/b&gt;" in r.text
    assert 'name="op"' in r.text
    r = client.get("/search", params={"q": "уникальныйзапрос", "stage": "2"})
    assert "чужой" in r.text and "мой</span>" not in r.text
    r = client.get("/search", params={"q": "нетакогослова"})
    assert "Ничего не нашлось" in r.text


def test_search_requires_login(client: TestClient):
    r = client.get("/search", follow_redirects=False)
    assert r.status_code == 302 and "/login" in r.headers["location"]


# ── Динамика ─────────────────────────────────────────────────────────────────

_S2 = """## Сводка по группе (7 диалогов)

**Общий уровень группы: {lvl} / 10**

### Таблица оценок

| № | Собеседник | Тип собеседника | Оценка | Дошли до фазы | Ф2 | Ф3 | Ф4 | Коротко |
|---|---|---|---|---|---|---|---|---|
| 1 | А | Контактный | 7.0 | Ф4 | ✅ | ◐ | ✅ | Хорошо. Шанс 6/10 |
| 2 | Б | Контактный | 7.0 | Ф3 | ✅ | ◐ | — | Так себе. Шанс 4/10 |

### Фазы продажника

{f4}
"""


def test_dynamics_stage2_level_f4_chance():
    hist = [
        {"content_md": _S2.format(lvl="6.5", f4="**Ф4 · желание купить** — дошли 3 из 7, достигнута в 1."),
         "n": 7, "created_at": "2026-11-01T10:00:00"},
        {"content_md": _S2.format(lvl="7.2", f4="**Ф4 (желание купить).** Дошли 4, достигнута ни в одном."),
         "n": 7, "created_at": "2026-11-02T10:00:00"},
    ]
    d = dynamics_points(list(reversed(hist)), None, 2)
    assert d["enough"]
    assert [p["level"] for p in d["points"]] == [6.5, 7.2]  # старые первыми
    assert [(p["f4_reached"], p["f4_achieved"]) for p in d["points"]] == [(3, 1), (4, 0)]
    assert d["points"][0]["chance"] == 5.0
    assert d["chart"]["labels"] == ["01.11 10:00", "02.11 10:00"]
    assert d["chart"]["chance"] == [5.0, 5.0]


def test_dynamics_f4_fallback_to_table_and_partial_chance():
    md = _S2.format(lvl="7.0", f4="").replace("Шанс 4/10", "")
    p = dynamics_points([{"content_md": md, "n": 2, "created_at": "2026-11-01T10:00:00"}], None, 2)["points"][0]
    assert (p["f4_reached"], p["f4_achieved"]) == (1, 1)
    assert p["chance"] is None  # шанс не у всех строк — не считаем


def test_dynamics_current_merged_dedup_and_single_point():
    md1 = "**Общий уровень группы: 5.0 / 10**"
    md2 = "**Общий уровень группы: 6.0 / 10.** Текст"
    # Текущая уже в истории — не дублируется
    d = dynamics_points([{"content_md": md1, "n": 3, "created_at": "2026-11-01T10:00:00"}],
                        {"content_md": md1, "n": 3, "created_at": "2026-11-05T10:00:00", "status": "running"}, 1)
    assert len(d["points"]) == 1 and not d["enough"]
    # Старая сводка без истории — берём из текущей
    d = dynamics_points([{"content_md": md2, "n": 4, "created_at": "2026-11-02T10:00:00"}],
                        {"content_md": md1, "n": 3, "created_at": "2026-08-01T10:00:00"}, 1)
    assert [p["level"] for p in d["points"]] == [5.0, 6.0] and d["enough"]
    assert "f4_reached" not in d["points"][0] and d["chart"]["chance"] is None
    # Сводка без строки уровня в график не попадает
    assert dynamics_points([{"content_md": "без уровня", "n": 1, "created_at": "x"}], None, 1)["points"] == []


def _upload(op_id: int, uid: int, stage: int, at: str, level: str = None, n: int = 3) -> str:
    """Загрузка из одной переписки (её хватает для списка загрузок) со сводкой уровня level. → scope."""
    bid = f"dyn{time.time_ns()}"
    chat = save_chat(op_id, f"Кл_{bid}", f"{bid}.pdf", 2, 1, {"transcript": "[10:00] Кл: привет"})
    aid = save_analysis(chat, op_id, 2, 2, {}, {}, {}, stage=stage, uploaded_by=uid, batch_id=bid)
    conn = get_conn()
    conn.execute("UPDATE analyses SET created_at = ? WHERE id = ?", (at, aid))
    conn.commit()
    conn.close()
    scope = f"u{uid}.{bid}"
    if level:
        save_group_summary(op_id, stage, scope, f"**Общий уровень группы: {level} / 10**", "m", n)
    return scope


def test_admin_operator_page_shows_dynamics(client: TestClient):
    if not get_user_by_username("dyn_admin"):
        create_user("dyn_admin", "admin-test-password-ok", role="admin")
    admin = get_user_by_username("dyn_admin")
    op_id = ensure_operator(f"dyn_op_{time.time()}")
    first = _upload(op_id, admin["id"], 1, "2026-10-01T10:00:00", "5.0")
    login_client(client, "dyn_admin", "admin-test-password-ok")
    r = client.get(f"/admin/operator/{op_id}")
    assert r.status_code == 200
    assert "Динамика появится после второй сводки" in r.text
    # Пересборка сводки той же загрузки — не новая точка
    save_group_summary(op_id, 1, first, "**Общий уровень группы: 5.5 / 10**", "m", 3)
    assert "Динамика появится после второй сводки" in client.get(f"/admin/operator/{op_id}").text
    # Вторая загрузка со сводкой — вторая точка; загрузка без сводки точкой не становится
    _upload(op_id, admin["id"], 1, "2026-10-08T10:00:00", "6.5", n=4)
    _upload(op_id, admin["id"], 1, "2026-10-15T10:00:00")
    r = client.get(f"/admin/operator/{op_id}")
    assert 'id="dyn-chart-1"' in r.text and "после второй сводки" not in r.text
    assert ">6.5</span>" in r.text and "было 5.5" in r.text and "2 сводки" in r.text


# ── Доработки после ревью ────────────────────────────────────────────────────

def test_parse_messages_without_timestamp():
    msgs = parse_messages(_transcript("Иван (В)", ["Оператор: привет", "Иван (В): ну: да", "дальше",
                                                   "Просто фраза: не сообщение"]))
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("operator", "привет"), ("client", "ну: да\nдальше\nПросто фраза: не сообщение")]


@pytest.mark.parametrize("cell,expected", [
    ("Ф4", 1),
    ("Ф3", 0),                  # дошла лишь до Ф3 — «дошли до Ф4» нет
    ("не дошла до Ф4", 0),      # M7: отрицание в «Дошли до фазы» — не «дошли»
    ("не до Ф4", 0),
    ("—", 0),
])
def test_dynamics_table_reached_ignores_negations(cell, expected):
    # Строки фазы Ф4 нет в разделе фаз — цифры берутся из таблицы оценок
    md = _S2.format(lvl="7.0", f4="").replace("| 7.0 | Ф4 |", "| 7.0 | %s |" % cell)
    p = dynamics_points([{"content_md": md, "n": 2, "created_at": "2026-11-01T10:00:00"}],
                        None, 2)["points"][0]
    assert p["f4_reached"] == expected


@pytest.mark.parametrize("line,expected", [
    ("**Ф4 · желание купить** — дошли 5 из 7, достигнута в 2.", (5, 2)),
    ("**Ф4** — дошли до Ф4 3 из 7, достигнута: 2.", (3, 2)),
    ("**Ф4** — дошли до неё: 4, не достигнута ни разу.", (4, 0)),
    ("**Ф4** — дошли 3, достигнута ни в одном.", (3, 0)),
    ("**Ф4** — до Ф4 не дошёл ни один диалог.", (0, 0)),
    # «достигнута» не распозналась — берём ✅ из таблицы (одна строка с ✅ в Ф4)
    ("**Ф4** — дошли 2 из 7, частично в 2.", (2, 1)),
])
def test_dynamics_f4_phrasings(line, expected):
    p = dynamics_points([{"content_md": _S2.format(lvl="7.0", f4=line), "n": 7,
                          "created_at": "2026-11-01T10:00:00"}], None, 2)["points"][0]
    assert (p["f4_reached"], p["f4_achieved"]) == expected


def _admin(name: str, operator_id: int = None) -> dict:
    if not get_user_by_username(name):
        create_user(name, "admin-test-password-ok", role="admin", operator_id=operator_id)
    return get_user_by_username(name)


def test_dynamics_main_admin_sees_all_uploads_bound_admin_own(client: TestClient):
    main = _admin("dyn_main_admin")
    op_id = ensure_operator(f"dyn_scope_op_{time.time()}")
    bound = _admin(f"dyn_bound_{time.time()}", operator_id=op_id)
    _upload(op_id, main["id"], 2, "2026-10-01T10:00:00", "3.0")
    _upload(op_id, bound["id"], 2, "2026-10-08T10:00:00", "6.0")
    _upload(op_id, main["id"], 2, "2026-10-15T10:00:00", "8.5")
    # Старая общая сводка (scope без загрузки) — архив, в динамику не идёт
    save_group_summary(op_id, 2, f"u{main['id']}", "**Общий уровень группы: 1.0 / 10**", "m", 9)
    login_client(client, "dyn_main_admin", "admin-test-password-ok")
    r = client.get(f"/admin/operator/{op_id}")
    # Главный админ: загрузки всех авторов по времени загрузки; продажник — строкой, график — в базе продажника
    assert ">8.5</span>" in r.text and "было 6.0" in r.text and "1.0 / 10" not in r.text
    assert 'id="dyn-chart-2"' not in r.text and "в базе продажника" in r.text
    r = client.get(f"/sellers/{op_id}")
    assert "3 сводки" in r.text and 'id="dyn-chart-2"' in r.text and "1.0 / 10" not in r.text
    # Привязанный админ без доступа к базе — график продажника у него остаётся здесь, только свои загрузки: одна точка
    c2 = login_client(TestClient(app), bound["username"], "admin-test-password-ok")
    r = c2.get(f"/admin/operator/{op_id}")
    assert "Динамика</h2>" in r.text and ">6.0</span>" in r.text and ">8.5</span>" not in r.text
    assert "Динамика появится после второй сводки" in r.text


def test_dynamics_failure_does_not_break_page(client: TestClient, monkeypatch):
    from app.services import dynamics as dyn_service
    _admin("dyn_main_admin")
    op_id = ensure_operator(f"dyn_fail_op_{time.time()}")
    _upload(op_id, _admin("dyn_main_admin")["id"], 1, "2026-10-01T10:00:00", "5.0")

    def boom(*a, **k):
        raise ValueError("broken summary")
    monkeypatch.setattr(dyn_service, "dynamics_points", boom)
    login_client(client, "dyn_main_admin", "admin-test-password-ok")
    r = client.get(f"/admin/operator/{op_id}")
    assert r.status_code == 200 and "Динамика</h2>" not in r.text


def test_search_without_query_skips_transcripts(client: TestClient, two_uploaders, monkeypatch):
    from app.routers import browse

    def boom(*a, **k):
        raise AssertionError("транскрипты без запроса не грузим")
    monkeypatch.setattr(browse, "get_search_corpus", boom)
    login_client(client, two_uploaders["a"]["username"], "testpass12345")
    assert client.get("/search").status_code == 200


def test_search_op_param_ignored_for_operator(client: TestClient, two_uploaders):
    login_client(client, two_uploaders["a"]["username"], "testpass12345")
    other_op = ensure_operator(f"srch_other_op_{time.time()}")
    r = client.get("/search", params={"q": "уникальныйзапрос", "op": str(other_op)})
    assert "мой" in r.text and "чужой" not in r.text


def test_search_bound_admin_sees_only_own_uploads(client: TestClient, two_uploaders):
    ts = time.time()
    own_op = ensure_operator(f"srch_bound_op_{ts}")
    bound = _admin(f"srch_bound_{ts}", operator_id=own_op)
    chat = save_chat(own_op, f"Админский_{ts}", "c.pdf", 2, 1,
                     {"transcript": _transcript("Админский", ["[01.11 10:00] Админский: уникальныйзапрос админа"])})
    save_analysis(chat, own_op, 2, 2, {}, {}, {}, stage=2, uploaded_by=bound["id"])
    login_client(client, bound["username"], "admin-test-password-ok")
    r = client.get("/search", params={"q": "уникальныйзапрос"})
    assert "админа" in r.text and "мой" not in r.text and "чужой" not in r.text
    # Фильтр «Оператор» есть, но только с операторами своих загрузок
    assert 'name="op"' in r.text and f"srch_bound_op_{ts}" in r.text and "srch_op_" not in r.text
    r = client.get("/search", params={"q": "уникальныйзапрос", "op": str(own_op), "stage": "1"})
    assert "Ничего не нашлось" in r.text


def test_seller_dynamics_moved_to_seller_base(client: TestClient):
    """Продажник: график — на странице базы продажника; в админке — строка с цифрами и ссылкой."""
    if not get_user_by_username("dyn_admin"):
        create_user("dyn_admin", "admin-test-password-ok", role="admin")
    admin = get_user_by_username("dyn_admin")
    op_id = ensure_operator(f"dyn_sell_{time.time()}")
    _upload(op_id, admin["id"], 2, "2026-10-01T10:00:00", "7.2")
    _upload(op_id, admin["id"], 2, "2026-10-08T10:00:00", "8.1", n=5)
    login_client(client, "dyn_admin", "admin-test-password-ok")
    r = client.get(f"/admin/operator/{op_id}")
    assert r.status_code == 200
    assert 'id="dyn-chart-2"' not in r.text and "в базе продажника" in r.text
    assert ">8.1</span>" in r.text and "было 7.2" in r.text
    r = client.get(f"/sellers/{op_id}")
    assert r.status_code == 200
    assert 'id="dyn-chart-2"' in r.text and "Уровень группы по итогам ИИ" in r.text and "было 7.2" in r.text



def test_seller_dynamics_for_base_admin_counts_all_authors(client: TestClient, monkeypatch):
    """Админ с галочкой базы (не главный): строка в админке и график на базе — по загрузкам всех авторов;
    сбой разбора итогов не роняет страницу базы."""
    main = _admin("dyn_main_admin")
    op_id = ensure_operator(f"dyn_base_op_{time.time()}")
    base = _admin(f"dyn_base_{time.time()}", operator_id=ensure_operator(f"dyn_base_own_{time.time()}"))
    conn = get_conn()
    conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (base["id"],))
    conn.commit()
    conn.close()
    _upload(op_id, main["id"], 2, "2026-10-01T10:00:00", "6.0")
    _upload(op_id, main["id"], 2, "2026-10-08T10:00:00", "8.5")
    c = login_client(TestClient(app), base["username"], "admin-test-password-ok")
    assert 'id="dyn-chart-2"' in c.get(f"/sellers/{op_id}").text
    from app.services import dynamics as dyn_service

    def boom(*a, **k):
        raise ValueError("broken summary")
    monkeypatch.setattr(dyn_service, "dynamics_points", boom)
    r = c.get(f"/sellers/{op_id}")
    assert r.status_code == 200 and "Уровень группы по итогам ИИ" not in r.text
