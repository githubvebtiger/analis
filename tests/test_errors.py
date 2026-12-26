"""Ошибки показываются словами: что случилось и что делать — без кодов проверок и сырых ответов сервисов."""
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from app import errors
from app.main import app
from src.validation import ValidationError
from tests.conftest import extract_csrf, login_client

@pytest.fixture
def admin_client():
    from app.db import create_user, get_user_by_username
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    return login_client(TestClient(app), "admin", "admin-test-password-ok")


TECH = ("check12", "check9", "tg:", "vk:", "Traceback", "Exception", "status_code", "{\"type\"", "overloaded_error", "расхождение")


def _clean(text: str) -> bool:
    return not any(t in text for t in TECH)


def test_upload_reason_is_human_for_every_kind_of_failure():
    e12 = ValidationError("[tg:x] check12: распознано 14 сообщений, в файле заявлено 67 (расхождение 79.1% > 5%)",
                          parsed=14, declared=67)
    assert (e12.check, e12.info) == ("12", {"parsed": 14, "declared": 67})
    t = errors.upload_reason(e12)
    assert "в файле 67 сообщений, а прочитать удалось 14" in t and _clean(t)
    assert "не по порядку времени" in errors.upload_reason(ValidationError("[x] check4: time went backwards at msg 5"))
    assert "больше двух участников" in errors.upload_reason(ValidationError("[x] check9: unexpected authors {'x'}"))
    assert "не сошлась внутренняя сверка" in errors.upload_reason(ValidationError("[x] check6: op chars mismatch 1 vs 2"))
    assert "нет сообщений оператора" in errors.upload_reason(errors.NoMessagesError("operator"))
    assert "не нашлось сообщений" in errors.upload_reason(errors.NoMessagesError("none"))
    import json
    try:
        json.loads("{не json")
    except json.JSONDecodeError as e:
        assert "не читается как выгрузка Telegram" in errors.upload_reason(e)
    assert "не удалось разобрать" in errors.upload_reason(RuntimeError("boom at 0x7f"))
    for exc in (e12, errors.NoMessagesError("none"), RuntimeError("boom at 0x7f"), KeyError("messages")):
        assert _clean(errors.upload_reason(exc)) and "boom" not in errors.upload_reason(exc)
    full = str(errors.UploadFileError("Андрей_2026-11-07.pdf", errors.upload_reason(e12)))
    assert full.startswith("Файл «Андрей_2026-11-07.pdf» не загружен: в файле 67 сообщений")


@pytest.mark.parametrize("status,body,expect", [
    (529, '{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}', "перегружен"),
    (500, "Internal Server Error", "перегружен"),
    (429, '{"error":{"type":"rate_limit_error","message":"slow down"}}', "Слишком много запросов"),
    (401, '{"error":{"type":"authentication_error","message":"invalid x-api-key"}}', "не принял ключ"),
    (400, '{"error":{"type":"invalid_request_error","message":"Your credit balance is too low to access the API"}}', "закончились деньги"),
    (400, '{"error":{"type":"invalid_request_error","message":"prompt is too long: 250000 tokens > 200000"}}', "слишком длинная"),
    (404, '{"error":{"type":"not_found_error","message":"model: claude-x"}}', "Модель ИИ"),
    (400, '{"error":{"type":"invalid_request_error","message":"tools.0.custom.input_schema: bad"}}', "отклонил запрос"),
])
def test_ai_service_errors_are_translated(status, body, expect):
    t = errors.api_error_text(status, body)
    assert expect in t and _clean(t) and str(status) not in t and "Overloaded" not in t and "input_schema" not in t


def test_ai_call_raises_human_text_not_raw_response(monkeypatch):
    import httpx
    from app.services import llm_analysis as L
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    resp = httpx.Response(400, text='{"type":"error","error":{"type":"invalid_request_error","message":"tools.0: bad schema"}}')
    monkeypatch.setattr(L, "_send", lambda payload, timeout=None: resp)
    with pytest.raises(L.LLMCallError) as ei:
        L._call_claude("s", "u")
    assert "отклонил запрос" in str(ei.value) and "bad schema" not in str(ei.value) and "400" not in str(ei.value)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(L.LLMConfigError, match="не задан ключ доступа"):
        L._api_key()


def test_upload_of_unreadable_file_names_the_file_and_the_reason(client: TestClient, test_operator):
    login_client(client, test_operator["name"], test_operator["password"])
    token = extract_csrf(client.get("/upload").text)
    files = [("files", ("VK Иван Петров 2026-10-01 10-00.pdf", b"%PDF-1.4 not really a pdf", "application/pdf"))]
    r = client.post("/analyze", files=files, follow_redirects=False,
                    data={"csrf_token": token, "operator_name": test_operator["name"], "stage": "2"})
    assert r.status_code == 303 and "/upload?error=" in r.headers["location"]
    msg = unquote(r.headers["location"].split("error=", 1)[1].split("&")[0])
    assert msg.startswith("Файл «VK Иван Петров 2026-10-01 10-00.pdf» не загружен: ") and _clean(msg)
    assert "Внутренняя ошибка" not in msg and "Проверка не пройдена" not in msg
    page = client.get(r.headers["location"]).text
    assert "не загружен" in page


def test_script_requests_get_words_instead_of_codes(client: TestClient, test_operator):
    # Без входа: скрипту страницы — понятный текст, а не «auth»
    r = client.get("/analysis/1/ai-status", headers={"Accept": "application/json"})
    assert r.status_code == 401 and r.json()["error"] == errors.LOGIN_AGAIN
    login_client(client, test_operator["name"], test_operator["password"])
    # Устаревший токен формы: не «csrf»
    r = client.post("/analysis/1/ask", data={"question": "почему так?"}, headers={"Accept": "application/json", "X-CSRF-Token": "bad"})
    assert r.status_code == 403 and r.json()["error"] == errors.SESSION_EXPIRED
    # Чужой или несуществующий отчёт
    r = client.get("/analysis/999999/ask/1", headers={"Accept": "application/json"})
    assert r.status_code == 403 and "Нет доступа" in r.json()["error"]
    for body in (r.json()["error"],):
        assert body not in ("auth", "forbidden", "not_found", "csrf", "bad_id")


def test_crash_and_missing_page_show_readable_page(test_operator):
    from app.routers import browse
    c = TestClient(app, raise_server_exceptions=False)
    login_client(c, test_operator["name"], test_operator["password"])
    r = c.get("/net-takoy-stranicy")
    assert r.status_code == 404 and "Страница не найдена" in r.text and "Ошибка 404" not in r.text and "Not Found" not in r.text
    # Сбой внутри обработчика → страница с объяснением, а не «Internal Server Error»
    orig = browse._render
    browse._render = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        r = c.get("/analyses")
    finally:
        browse._render = orig
    assert r.status_code == 500 and "Что-то сломалось" in r.text and "boom" not in r.text and "Internal Server Error" not in r.text
    r = c.get("/analysis/1/ai-status-nope", headers={"Accept": "application/json"})
    assert r.status_code == 404 and "Not Found" not in r.text and "нет" in r.json()["error"].lower()


def test_sentence_filter_and_flash_messages(client: TestClient, test_operator, admin_client: TestClient):
    from app.web import _sentence
    assert _sentence("сбой API") == "Сбой API." and _sentence("Готово.") == "Готово." and _sentence("") == ""
    assert _sentence("ИИ отвечал слишком долго — попробуйте ещё раз.") == "ИИ отвечал слишком долго — попробуйте ещё раз."
    login_client(client, test_operator["name"], test_operator["password"])
    assert "Не удалось удалить загрузку" in admin_client.get("/analyses?error=delete_failed").text
    ops = admin_client.get("/admin/operators?error=short_password").text
    assert "пароль должен быть не короче 10 символов" in ops
    assert "укажите имя" in admin_client.get("/admin/operators?error=empty").text
    page = client.get("/upload").text
    assert 'id="file-err"' in page and "за одну загрузку проходит до 28 МБ" in page


def test_review_fixes_password_pdf_json_and_long_names():
    # Библиотека PDF прячет «неверный пароль» внутрь общей ошибки — причину достаём из цепочки
    class PDFPasswordIncorrect(Exception):
        pass

    class PdfminerException(Exception):
        pass
    PdfminerException.__module__ = "pdfplumber.utils.exceptions"
    wrapped = PdfminerException(PDFPasswordIncorrect())
    assert "защищён паролем" in errors.upload_reason(wrapped, "a.pdf")
    assert "не открывается как PDF" in errors.upload_reason(PdfminerException(""), "a.pdf")
    # JSON из Telegram: оператора не отличить — советуем PDF, а не виним выгрузку
    t = errors.upload_reason(errors.NoMessagesError("operator"), "result.json")
    assert "не удалось отличить сообщения оператора" in t and "в PDF" in t
    assert "ещё не писал" in errors.upload_reason(errors.NoMessagesError("operator"), "VK Иван.pdf")
    assert "пустой (0 байт)" in errors.upload_reason(errors.NoMessagesError("empty"), "a.pdf")
    # Длинное имя файла в сообщении укорачивается: текст едет в адресе страницы
    msg = str(errors.UploadFileError("я" * 200 + ".pdf", "он пустой."))
    assert len(msg) < 140 and "…" in msg and msg.endswith("он пустой.")
    # Причины без подлежащего: перед ними на странице уже стоит «Разбор не получился.»
    assert not errors.AI_INTERNAL.startswith(("Разбор", "Сводка")) and "ANTHROPIC" not in errors.AI_NO_KEY


def test_review_fixes_pages(client: TestClient, test_operator, admin_client: TestClient):
    from app.web import _sentence
    assert _sentence("причина:") == "Причина." and _sentence("нажмите «Повторить.»") == "Нажмите «Повторить.»"
    # Кривой адрес — «страница не найдена», а не «форма заполнена с ошибкой»
    r = admin_client.get("/admin/operator/abc")
    assert r.status_code == 404 and "Страница не найдена" in r.text and "Форма заполнена" not in r.text
    # Имя уже занято: не «успешно создан»
    token = extract_csrf(admin_client.get("/admin/operators").text)
    r = admin_client.post("/admin/operators", data={"name": test_operator["name"], "password": "abcdefghij1", "csrf_token": token},
                          follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("error=exists")
    assert "уже есть — новый не создан" in admin_client.get(r.headers["location"]).text
    # Сессия закончилась во время загрузки — страница входа объясняет, что файлы не ушли
    anon = TestClient(app)
    tok = extract_csrf(anon.get("/login").text)
    r = anon.post("/analyze", data={"csrf_token": tok, "stage": "2"}, files=[("files", ("a.pdf", b"x", "application/pdf"))],
                  follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login?expired=1"
    assert "Файлы не загрузились" in anon.get("/login?expired=1").text
    page = client.get("/upload") if False else admin_client.get("/upload").text
    assert "PDF из VK или Telegram" in page and "JSON из Telegram" not in page and "несколькими частями" in page
