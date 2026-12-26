"""Повторная загрузка того же файла: переписка не дублируется, но текст обновляется,
если сборка текста с тех пор изменилась (раньше в нём не было голосовых, фото, стикеров).
Плюс правки разбора по итогам проверки отчётов: словарь возражений и правила промпта. API ИИ не вызывается."""
import json
import sqlite3

from app.db import DB_PATH, get_analyses_for_operator, get_chat_transcript, save_llm_qualitative
from app.services import qual_prompts as Q
from tests.conftest import login_client


def _upload(c, op, path):
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    files = [("files", (path.name, path.read_bytes(), "application/json"))]
    return c.post("/analyze", files=files, headers=csrf, follow_redirects=False,
                  data={"operator_name": op["name"], "stage": "2"})


def _set_transcript(aid: int, text: str):
    with sqlite3.connect(DB_PATH) as conn:
        chat_id, raw = conn.execute("SELECT c.id, c.raw_data FROM chats c JOIN analyses a ON a.chat_id = c.id "
                                    "WHERE a.id = ?", (aid,)).fetchone()
        d = json.loads(raw)
        d["transcript"] = text
        conn.execute("UPDATE chats SET raw_data = ? WHERE id = ?", (json.dumps(d, ensure_ascii=False), chat_id))


def test_reupload_refreshes_old_transcript(client, test_operator, create_telegram_json, monkeypatch):
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    path = create_telegram_json("Повтор")
    assert _upload(c, test_operator, path).status_code == 303
    aid, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    fresh = get_chat_transcript(aid)
    # Тот же файл, текст не менялся — просто «уже загружен»
    r = _upload(c, test_operator, path)
    assert r.status_code == 303 and "error=" in r.headers["location"]
    # Текст собран старой версией (без части сообщений) — повторная загрузка его обновляет
    save_llm_qualitative(aid, "## Разбор", "m", {"overall": 7.0})
    _set_transcript(aid, fresh.split("\n[")[0])
    r = _upload(c, test_operator, path)
    loc = r.headers["location"]
    assert r.status_code == 303 and loc.startswith(f"/analysis/{aid}?") and "refreshed=1" in loc
    assert get_chat_transcript(aid) == fresh
    assert len(get_analyses_for_operator(test_operator["id"], 10)) == 1      # дубликата нет
    page = c.get(loc).text
    assert "обновлён текст переписки" in page and "Текст переписки обновлён после разбора" in page
    # После нового разбора плашка уходит
    save_llm_qualitative(aid, "## Новый разбор", "m", {"overall": 7.0})
    assert "Текст переписки обновлён после разбора" not in c.get(f"/analysis/{aid}").text


def test_late_objection_phrases_and_prompt_rules():
    from src.reply_check import OBJECTION
    for t in ("Как по мне тебе просто скажут что вот не получилось к сожалению прогорело",
              "шикарно все зашло только вот вывести не получается нужно еще дозакинуть",
              "не дадут тебе вывод", "чтобы вывести, попросят докинуть", "вывести не смог", "не смогу вывести"):
        assert OBJECTION.search(t), t
    for t in ("докинь соли в суп", "ну скажут же что-нибудь", "вывести пятно", "доплатить за доставку",
              "надо докинуть ещё", "скажут что не получил посылку", "скажут на работе что я слил проект"):
        assert not OBJECTION.search(t), t
    p = Q.system_single(2)
    assert "«Собеседник: «…»»" in p and "голую цитату" in p
    assert "Исключение — самое начало знакомства" in p
    assert "Повторить вопрос или довод" in p and "не дадут вывести" in p
    assert "собеседнику\nне приписывай" in Q.SYSTEM_GROUP_STAGE2


def test_reupload_by_other_user_does_not_touch_foreign_chat(client, test_operator, create_telegram_json, monkeypatch):
    import time
    from fastapi.testclient import TestClient
    from app.db import create_user
    from app.main import app
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    path = create_telegram_json("Чужой")
    _upload(c, test_operator, path)
    aid, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    _set_transcript(aid, "старый текст")
    other = f"u_other_{time.time_ns()}"
    create_user(other, "user-pass-12345", role="operator", operator_id=test_operator["id"])
    c2 = login_client(TestClient(app), other, "user-pass-12345")
    r = _upload(c2, test_operator, path)
    assert r.status_code == 303 and "error=" in r.headers["location"]       # пропущен, ничего не обновлено
    assert get_chat_transcript(aid) == "старый текст"


def test_ai_progress_states_and_status_payload(client, test_operator, create_telegram_json, monkeypatch):
    from app.services.report_view import ai_progress
    res = [{"analysis_id": 3, "client_name": "В", "ai_state": "done", "ai_pending": "running"},
           {"analysis_id": 1, "client_name": "А", "ai_state": "done"},
           {"analysis_id": 2, "client_name": "Б", "ai_state": "running"},
           {"analysis_id": 4, "client_name": "Г", "ai_state": "error"}]
    p = ai_progress(res, "done", "running", True)
    assert p["active"] and p["done"] == 1 and p["total"] == 4 and p["group"] == "waiting"
    assert [(c["name"], c["state"]) for c in p["chats"]] == [("А", "done"), ("Б", "running"), ("В", "queued"), ("Г", "error")]
    # Разборы готовы, идёт сводка
    p = ai_progress([{"analysis_id": 1, "ai_state": "done"}], "done", "running", True)
    assert p["active"] and p["group"] == "running"
    # Одиночный «Пересоздать разбор» — окно не нужно
    p = ai_progress([{"analysis_id": 1, "ai_state": "done", "ai_pending": "running"}, {"analysis_id": 2, "ai_state": "done"}],
                    "done", None, True)
    assert not p["active"] and p["group"] == "waiting"
    # Страница: окно на месте, опрос отдаёт прогресс
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    _upload(c, test_operator, create_telegram_json("Прогресс"))
    aid, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    assert 'id="ai-progress"' in c.get(f"/analysis/{aid}").text
    data = c.get(f"/analysis/{aid}/ai-status", headers={"X-AI-Fetch": "1"}).json()
    assert data["progress"]["active"] is False and data["progress"]["total"] == 1


def test_objection_better_copying_operator_is_dropped():
    from app.services.llm_analysis import _bad_signal
    from app.services.group_view import drop_copied_better
    reply = ("Руслан, ты видимо путаешь как работает крипта и фондовый, в крипте нет брокеров. Да и она уже "
             "легализована на государственном уровне, потому думаю и проблем с выводом не будет, плати налог и всё.")
    copy = {"quote": "риски для себя, вывод средств могут проверить", "operator_reply": reply,
            "note": "Про риск проверки переводов довода по сути нет.",
            "suggested": "Про проверки переводов понимаю, банки правда всё видят. " + reply}
    assert _bad_signal(copy, seller=True) and not _bad_signal(copy, seller=False)
    # Довод добавлен (условие информатора из пересланного) — карточка остаётся
    dovod = dict(copy, suggested="Понимаю. Но торгую я сам на бирже, которую выбрал, деньги на моём аккаунте, "
                                 "а вторые 500 только после выхода в плюс. " + reply)
    assert not _bad_signal(dovod, seller=True)
    # Набивщик: отклик + его же ответ — норма (режим B), не возражение
    b = {"quote": "у меня отец болеет", "operator_reply": "Понял, а ты сам где работаешь сейчас?",
         "note": "Нет отклика на болезнь отца.", "suggested": "Сочувствую, держитесь. Понял, а ты сам где работаешь сейчас?"}
    assert not _bad_signal(b, seller=True)
    # «Развод» как расторжение брака — не возражение
    d = {"quote": "Я после развода, тяжело одному", "operator_reply": "Понял, а ты сам где работаешь сейчас?",
         "note": "Нет отклика.", "suggested": "Сочувствую, развод это жёстко. Понял, а ты сам где работаешь сейчас?"}
    assert not _bad_signal(d, seller=True)
    # Сводка: «лучше» по возражению = фраза оператора с приставкой → убираем только «лучше»
    md = ("Пример (Денис): собеседник: «вывести не получается нужно еще дозакинуть» → оператор: «Ну если так, "
          "то полетят они со своими инсайдами куда подальше, я ни копейки не дам» → лучше: «Да, понимаю. Ну если так, "
          "то полетят они со своими инсайдами куда подальше, я ни копейки не дам»\n"
          "Пример (Аня): собеседник: «у меня отец болеет» → оператор: «Понял, а где работаешь?» → "
          "лучше: «Сочувствую. Понял, а где работаешь?»")
    out, n = drop_copied_better(md)
    lines = out.splitlines()
    assert n == 1 and "лучше" not in lines[0] and lines[0].endswith("ни копейки не дам»") and "лучше" in lines[1]
    out, n = drop_copied_better(md.splitlines()[0].replace("→ лучше:", "→ **лучше**:"))
    assert n == 1 and "лучше" not in out
    p = Q.system_single(2)
    assert "переслал(а) от" in p and "здесь не годится" in p and "здесь не годится" not in Q.system_single(1)
    assert "приставкой спереди" in Q.SYSTEM_GROUP_STAGE2


def test_self_cancelling_minus_is_dropped():
    from app.services.llm_analysis import _normalize_recs
    data = {"weaknesses": ["Несколько ответов подряд про MMA выглядят отвлечённо, но это не мешает цели",
                           "Не ответил на опасение про вывод"],
            "phases": {"items": [{"phase": "f3", "status": "partial",
                                  "fails": ["Ушёл в сторону, но не критично", "Признал опасение, но не ответил по сути"]}]}}
    out = _normalize_recs(data)
    assert out["weaknesses"] == ["Не ответил на опасение про вывод"]
    assert out["phases"]["f3"]["fails"] == ["Признал опасение, но не ответил по сути"]
    assert "не мешает цели / не влияет" in Q.system_single(2)


def test_self_cancel_keeps_real_minuses_and_phase_status():
    from app.services.llm_analysis import _normalize_recs, _self_cancel
    for t in ("Признал опасение, но не сказал, как вывести деньги", "Отмахнулся, но заверил, что это не проблема",
              "Довод про гарантии не повлиял на результат", "хотя не мешало бы спросить про семью"):
        assert not _self_cancel(t), t
    # Скепсис остался «но не критично» — фаза всё равно не достигнута
    out = _normalize_recs({"phases": {"items": [{"phase": "f3", "status": "achieved",
                                                 "fails": ["Скепсис по выводу остался, но это не критично"]}]}})
    assert out["phases"]["f3"]["status"] == "partial" and out["phases"]["f3"]["fails"]
    # Провал без единого другого объяснения — пункт остаётся
    out = _normalize_recs({"phases": {"items": [{"phase": "f2", "status": "failed",
                                                 "fails": ["Ушёл в сторону, но не критично"]}]}})
    assert out["phases"]["f2"]["fails"] == ["Ушёл в сторону, но не критично"]


def test_md_list_after_text_and_waiting_result_rule():
    from app.sanitize import render_md_safe
    h = render_md_safe("**Имя** (25.10):\n- оператор: «раз»\n- оператор: «два»\nитог")
    assert h.count("<li>") == 2 and "- оператор" not in h
    assert "«два»</li>" in h and "<p>итог</p>" in h                      # текст после списка — отдельный абзац
    assert "<ol>" not in render_md_safe("приедет на\n5. ноября он")     # не список
    from src.reply_check import checklist_block
    assert "ждёт результат" in checklist_block([{"n": 1, "ts": "01.01", "text": "не дадут вывести", "objection": True}])
    # Таблицы и вложенные строки не ломаются
    assert "<table>" in render_md_safe("| a | b |\n|---|---|\n| - 1 | 2 |")
    p = Q.system_single(2)
    assert "довод здесь — сам результат" in p and "missed_signals и fails Ф3; не пиши" not in p
    assert "ждёт результат" in Q.SYSTEM_GROUP_STAGE2 and "ни копейки\n  больше не дам" in Q.SYSTEM_QA
    assert "первая строка — прямой ответ" in Q.SYSTEM_QA
