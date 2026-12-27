"""Волна «Загрузка» (план, п.21–26): алиасы оператора из формы, уникальные имена загрузок,
предупреждение о старых переписках, счётчик вложений, переразбор метрик без файлов,
бейдж похожего клиента и превью разбора до подтверждения. API ИИ не вызывается."""
import json
import time
from pathlib import Path

import pytest

from app.db import (ensure_operator, get_analysis_by_id, get_analyses_for_operator, get_batch_titles,
                    save_analysis, save_chat)
from app.main import app
from app.services.analysis_service import _load_chat
from app.services import reprocess
from tests.conftest import login_client


def _uniq(p):
    return f"{p}_{time.time_ns()}"


def _csrf(client):
    return {"X-CSRF-Token": client.cookies.get("csrf_token")}


def _tg_json(path: Path, client_name: str, operator_name: str, dates=None, texts=None):
    """Telegram JSON: сообщения, два автора, даты по умолчанию — один день."""
    texts = texts or ["Привет, что по SOL?", "Здравствуйте, сейчас скину",
                      "Дорого, денег нет", "Понял, до связи"]
    dates = dates or [f"2026-01-10T{10 + i // 60:02d}:{i % 60:02d}:00" for i in range(len(texts))]
    msgs = [
        {"id": i + 1, "type": "message", "from": (client_name if i % 2 == 0 else operator_name),
         "date": dates[i], "text": texts[i]} for i in range(len(texts))
    ]
    data = {"name": f"Чат с {client_name}", "type": "personal_chat", "messages": msgs}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_operator_aliases_from_form(tmp_path):
    """П.21: оператор распознаётся по имени из формы, а не только по захардкоженным «Я»/«Me»."""
    p = _tg_json(tmp_path / "chat.json", "Пётр Клиентов", "Иван Продажников")
    chat = _load_chat(p, "chat.json", "Пётр Клиентов", ["Иван Продажников"])
    authors = {m.author for m in chat.messages}
    assert "operator" in authors and "client" in authors
    # Без алиаса именованный оператор уходит в собеседника (прежние дефолты «Я»/«Me» не сработали бы)
    chat2 = _load_chat(p, "chat.json", "Пётр Клиентов", None)
    assert "operator" not in {m.author for m in chat2.messages}


def test_upload_auto_names_and_old_warning(client, test_operator, tmp_path, monkeypatch):
    """П.24 + п.25: загрузка без имени получает уникальное автоимя; переписка длиннее
    двух лет помечается в ссылке отчёта (old=1) — «круги по дням» её не считают."""
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    p = _tg_json(tmp_path / "old.json", "Пётр Клиентов", test_operator["name"],
                 dates=["2023-01-10T10:00:00", "2023-01-10T10:01:00",
                        "2026-01-10T10:00:00", "2026-01-10T10:01:00"])
    r = c.post("/analyze", files=[("files", (p.name, p.read_bytes(), "application/json"))],
               headers=_csrf(c), follow_redirects=False,
               data={"operator_name": test_operator["name"], "stage": "2"})
    assert r.status_code == 303 and "old=1" in r.headers["location"], r.headers["location"]
    rows = get_analyses_for_operator(test_operator["id"], 10)
    aid, = [a["id"] for a in rows]
    title = get_batch_titles([rows[0]["batch_id"]]).get(rows[0]["batch_id"]) or ""
    assert test_operator["name"] in title and "№" in title      # автоимя: оператор · дата · №
    # Отчёт открывается и показывает предупреждение о возрасте
    page = c.get(r.headers["location"]).text
    assert "длиннее двух лет" in page


def test_reprocess_from_transcript(tmp_path):
    """П.26: метрики пересчитываются по сохранённому транскрипту — без файла и без ИИ.
    Год в транскрипте не записан: декабрь→январь поднимает год; «×N» — N вложений."""
    transcript = ("Переписка: Оператор ↔ Клиент РП\n\n"
                  "[31.12 23:00] Оператор: Привет, как дела?\n"
                  "[01.01 10:00] Клиент РП: Нормально, спасибо\n"
                  "[01.01 10:05] Оператор: [вложение без текста ×2]\n"
                  "[02.01 09:00] Оператор (переслал(а) от «Иван»): Смотри сам\n")
    msgs, client, truncated = reprocess.messages_from_transcript(transcript)
    assert client == "Клиент РП" and not truncated
    assert len(msgs) == 4
    assert msgs[0].dt.year == 2000 and msgs[1].dt.year == 2001     # год поднялся на декабрь→январь
    assert msgs[2].text == "" and len(msgs[2].raw["attachments"]) == 2
    assert msgs[3].is_forward and msgs[3].forwarded_from == "Иван"
    assert reprocess.messages_from_transcript(
        "Переписка: Оператор ↔ X\n\n[01.01 10:00] Оператор: а\n\n[...середина переписки опущена из-за объёма...]\n\n"
        "[02.01 10:00] X: б")[2]


def test_reprocess_updates_row_and_report_metrics():
    op = ensure_operator(_uniq("rp_op"))
    try:
        transcript = ("Переписка: Оператор ↔ Клиент РП\n\n"
                      "[01.01 10:00] Оператор: Привет, что по SOL?\n"
                      "[01.01 10:05] Клиент РП: Дорого, денег нет\n"
                      "[01.01 10:08] Оператор: Понял, до связи\n")
        chat_id = save_chat(op, "Клиент РП", "c.pdf", 3, 2, {"transcript": transcript})
        aid = save_analysis(chat_id, op, 3, 3, {"median": 999}, {}, {},
                            full_analysis={"results": [{"chat": {"client_name": "Клиент РП"}, "metrics": {}}]})
        res = reprocess.recompute_metrics(aid)
        assert res and res["n_messages"] == 3 and res["median"] == 180   # ответ оператора через 3 мин
        row = get_analysis_by_id(aid)
        mj = json.loads(row["metrics_json"])
        assert mj["n"] == 1 and mj["median"] == 180 and mj["chars_op"] > 0 and mj["chars_cl"] > 0
        fa = json.loads(row["full_analysis_json"])
        assert fa["results"][0]["metrics"]["n_response"] == 1
        # Нет транскрипта — нечего переразматывать
        chat_id2 = save_chat(op, "Клиент БТ", "d.pdf", 2, 1, {"turns": 1})
        aid2 = save_analysis(chat_id2, op, 2, 2, {}, {}, {})
        assert reprocess.recompute_metrics(aid2) is None
        assert reprocess.recompute_metrics(999999) is None
    finally:
        from app.db import delete_operator
        delete_operator(op)


def test_similar_client_badge():
    """П.23: вариант написания того же имени — бейдж «похоже на …» (профиль распался на два)."""
    from app.routers.analysis import _attach_similar_clients
    op = ensure_operator(_uniq("sim_op"))
    try:
        save_chat(op, "Валерия Ливадарь", "a.pdf", 1, 1, {"transcript": "x"})
        save_chat(op, "Иван Петров", "b.pdf", 1, 1, {"transcript": "x"})
        results = [{"chat": {"client_name": "Валерий Ливадарь"}}]
        _attach_similar_clients(results, op)
        assert results[0]["similar_client"] == "Валерия Ливадарь"
        # Тот же клиент под своим именем — не «похожий»; совсем другое имя — тоже
        same = [{"chat": {"client_name": "Иван Петров"}}]
        _attach_similar_clients(same, op)
        assert same[0]["similar_client"] is None
        other = [{"chat": {"client_name": "Юлий Цезарь"}}]
        _attach_similar_clients(other, op)
        assert other[0]["similar_client"] is None
        # Общие имена — мимо сопоставления
        generic = [{"chat": {"client_name": "Неизвестный клиент"}}]
        _attach_similar_clients(generic, op)
        assert generic[0]["similar_client"] is None
    finally:
        from app.db import delete_operator
        delete_operator(op)


def test_attachment_counter():
    """П.27: вложения без текста считаются — «объём текста» их не показывает."""
    from datetime import datetime
    from src.models import ParsedChat, RawMessage
    from src.metrics import compute_chat_metrics
    msgs = [
        RawMessage(msg_id=1, dt=datetime(2026, 1, 1, 10, 0), author="operator", text="Привет"),
        RawMessage(msg_id=2, dt=datetime(2026, 1, 1, 10, 1), author="client", text="",
                   raw={"attachment_only": True}),
        RawMessage(msg_id=3, dt=datetime(2026, 1, 1, 10, 2), author="operator", text="",
                   raw={"attachments": ["[фото]", "[стикер]"]}),
        RawMessage(msg_id=4, dt=datetime(2026, 1, 1, 10, 3), author="client", text="",
                   raw={"attachment": "аудио, голосовое"}),
    ]
    chat = ParsedChat(chat_id="t:1", client_name="К", operator_account="Я", messages=msgs)
    m = compute_chat_metrics(chat)
    assert m.n_attachments == 4          # 1 attachment_only + 2 в vk-web + 1 tg-pdf
    assert m.n_voice == 1                # голосовое


def test_preview_endpoint(client, test_operator, temp_pdf_file, monkeypatch):
    """П.22: превью разбирает файлы, но ничего не сохраняет; без файлов — отказ."""
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    pdf = temp_pdf_file()
    r = c.post("/upload/preview", files=[("files", (pdf.name, pdf.read_bytes(), "application/pdf"))],
               headers=_csrf(c),
               data={"operator_name": test_operator["name"], "stage": "2"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["operator_exists"] and d["operator"] == test_operator["name"]
    f0 = d["files"][0]
    assert f0["name"] == pdf.name and f0["status"] in ("ok", "error")
    # Ничего не записано в базу
    assert get_analyses_for_operator(test_operator["id"], 10) == []
    # Без файлов и без входа — отказы
    r2 = c.post("/upload/preview", headers=_csrf(c), data={"operator_name": test_operator["name"]})
    assert r2.status_code == 400
    from fastapi.testclient import TestClient
    guest = TestClient(app)                       # не залогинен; CSRF-cookie получает через GET /login
    guest.get("/login")
    r3 = guest.post("/upload/preview", files=[("files", ("x.pdf", b"%PDF-1.4", "application/pdf"))],
                    headers={"X-CSRF-Token": guest.cookies.get("csrf_token")})
    assert r3.status_code == 401

def test_preview_overlap_between_uploads(client, test_operator, tmp_path, monkeypatch):
    """Тот же диалог из другого экспорта (другой файл → другой хэш) — превью помечает
    перекрытие до сохранения: иначе переписка считается дважды в базе и динамике."""
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    p = _tg_json(tmp_path / "chat.json", "Пётр Клиентов", test_operator["name"])
    r = c.post("/analyze", files=[("files", (p.name, p.read_bytes(), "application/json"))],
               headers=_csrf(c), follow_redirects=False,
               data={"operator_name": test_operator["name"], "stage": "2", "client_names": "Пётр Клиентов"})
    assert r.status_code == 303
    # Другой экспорт того же диалога (контент слегка иной → другой хэш файла):
    # все прежние сообщения + два новых — перекрытие должно пойматься
    p2 = _tg_json(tmp_path / "novyi_export.json", "Пётр Клиентов", test_operator["name"],
                  texts=["Привет, что по SOL?", "Здравствуйте, сейчас скину", "Дорого, денег нет",
                         "Понял, до связи", "Хорошо, тогда я подумаю", "Давайте на связи в среду"])
    r2 = c.post("/upload/preview", files=[("files", (p2.name, p2.read_bytes(), "application/json"))],
                headers=_csrf(c),
                data={"operator_name": test_operator["name"], "stage": "2", "client_names": "Пётр Клиентов"})
    assert r2.status_code == 200, r2.text
    item = r2.json()["files"][0]
    assert item["duplicate"] is False          # контент другой — файл не «тот же самый»
    assert item["overlap"], item
    assert item["overlap"]["ratio"] == 0.67    # 4 из 6 совпавших сообщений
    assert "Пётр Клиентов" in item["overlap"]["label"]
    # Другой диалог — другого клиента — перекрытия нет
    p3 = _tg_json(tmp_path / "other.json", "Сидор Сидоров", test_operator["name"],
                  texts=["Ещё вопрос по договорённости", "Да, уточню детали позже",
                         "Спасибо большое за помощь", "Обращайтесь всегда"])
    r3 = c.post("/upload/preview", files=[("files", ("other.json", p3.read_bytes(), "application/json"))],
                headers=_csrf(c),
                data={"operator_name": test_operator["name"], "stage": "2", "client_names": "Сидор Сидоров"})
    assert r3.status_code == 200, r3.text
    assert r3.json()["files"][0]["overlap"] is None


def test_upload_progress_indicator(client, test_operator):
    """П.28: на странице загрузки есть плашка хода разбора и текст «Разбор идёт»."""
    c = login_client(client, test_operator["name"], test_operator["password"])
    page = c.get("/upload").text
    assert 'id="upload-progress"' in page
    assert "Разбор идёт" in page and "не закрывайте вкладку" in page
