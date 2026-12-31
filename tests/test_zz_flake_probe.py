"""ВРЕМЕННЫЙ diagnose-тест (удалить после прогона).

Один на весь набор — идёт после всех остальных (z-префикс в имени файла).
Тело копирует test_same_number_on_all_pages, но:
  * не чистит БД в finally — видит, что осталось от предыдущих тестов;
  * не использует assert-строки — печатает полный ответ /my и строки,
    похожие на KPI/пометки, чтобы увидеть, ЧТО именно отрендерилось.
"""
import re


def test_zz_flake_probe():
    from tests.test_features_nov import _uniq, _user
    from app.db import get_conn, delete_operator, ensure_operator, init_db, save_analysis, save_chat
    from tests.test_reply_pool import _text
    from src.reply_pool import chat_replies, pool

    init_db()
    op = ensure_operator(_uniq("pool_op"))
    u, adm = _user("operator", op), _user("admin")
    batch = _uniq("b")

    # ── Что в БД до нашего теста (печатаем всё) ──
    conn = get_conn()
    users = conn.execute("SELECT id, username, role, operator_id FROM users").fetchall()
    print("\n=== USERS before ===")
    for x in users:
        print(dict(x))
    uploads_before = conn.execute(
        "SELECT a.id, a.chat_id, a.uploaded_by, a.batch_id, a.created_at, c.operator_id, c.client_name "
        "FROM analyses a JOIN chats c ON c.id = a.chat_id").fetchall()
    print("=== ANALYSES before (count=%d) ===" % len(uploads_before))
    for x in uploads_before:
        print(dict(x))
    conn.close()

    aids = []
    for waits, med in (([5] * 9, 300), ([60], 3600), ([61], 3660), ([200, 300], None)):
        name = _uniq("Клиент")
        n = sum(w <= 120 for w in waits)
        chat_id = save_chat(op, name, f"{name}.pdf", 2, 2, {"transcript": _text(waits, name)})
        m = {"median_response_seconds": med, "min_response_seconds": med, "max_response_seconds": med, "n_response": n,
             "chars_operator": 30, "chars_client": 10, "ratio_operator_over_client": 3.0}
        aids.append(save_analysis(
            chat_id, op, 2, 2, {"median": med, "min": med, "max": med, "n": n, "chars_op": 30, "chars_cl": 10}, {}, {},
            full_analysis={"results": [{"chat": {"client_name": name}, "qualitative": {}, "metrics": m}]},
            stage=2, uploaded_by=u["id"], batch_id=batch))

    print("\n=== OUR ANALYSES ===", aids, "batch", batch, "op", op, "user", u["id"])

    # ── Наперёд: что возвращает pool по нашему батчу ──
    from app.services.reply_stats import load_replies
    reps = load_replies(None, u["id"])
    print("=== load_replies(None, u.id) keys ===", sorted(reps))
    for aid in aids:
        print("  reply[%s] =" % aid, reps.get(aid))
    print("=== pool(all) ===", pool(reps.get(aid) for aid in aids))

    # ── Страница /my как её видит тест ──
    page = " ".join(u["client"].get("/my").text.split())
    print("=== /my length ===", len(page))
    i = page.find("Медиана ответа оператора")
    print("=== around 'Медиана ответа оператора' ===")
    print(page[max(0, i - 200): i + 600] if i >= 0 else "!!! НЕ НАЙДЕНО — значит KPI вообще не отрендерился (overall.reports == 0 или нет блока)")
    print("=== все 'позже 2' вхождения ===", [m.start() for m in re.finditer("позже 2", page)])
    for m in re.finditer("позже 2", page):
        print("   …", page[max(0, m.start() - 80): m.start() + 120])
    print("=== 'все ответы позже 2 часов' ===", "все ответы позже 2 часов" in page)
    print("=== 'позже 2 ч — 15%' ===", "позже 2 ч — 15%" in page)

    # ── Кто ещё есть на /my: все client_profiles ──
    from app.db import get_analyses_for_uploader
    import json
    my = get_analyses_for_uploader(u["id"], 300)
    print("=== get_analyses_for_uploader(u.id) count ===", len(my), "ids", [a["id"] for a in my])
    print("=== batch per analysis ===")
    for a in my:
        print("  ", a["id"], "batch=", a.get("batch_id"), "client=", a.get("client_name"))

    # ── Состояние порога ──
    import src.late_replies as LR, src.turns as T
    print("=== late_replies.DEFAULT_SESSION_GAP_SECONDS ===", LR.DEFAULT_SESSION_GAP_SECONDS)
    print("=== turns.DEFAULT_SESSION_GAP_SECONDS ===", T.DEFAULT_SESSION_GAP_SECONDS)
    import os
    print("=== env SESSION_GAP_HOURS ===", repr(os.environ.get("SESSION_GAP_HOURS")))
    print("=== ANALIS_DB_PATH ===", os.environ.get("ANALIS_DB_PATH"))

    # ── После теста: осталось ли в БД (finally не чистим) ──
    conn = get_conn()
    after = conn.execute(
        "SELECT a.id, a.uploaded_by, a.batch_id, c.operator_id FROM analyses a JOIN chats c ON c.id=a.chat_id "
        "WHERE c.operator_id = ?", (op,)).fetchall()
    print("=== OUR rows still in DB (not cleaned) ===", len(after))
    conn.close()