"""Очередь 1 (средние находки ревью): M1 rate-limit входа + dummy verify,
M3 размер до чтения в превью, M5 own_text/forwarded_chars для Telegram-пересылок,
M6 битая дата не роняет загрузку, L7 msg_id=None → индекс."""
import pytest

from src.parser import load_telegram_json
from src.turns import attach_turns_to_chat
from app.routers import auth
from tests.conftest import login_client


# ---------- M1: ограничение частоты входа ----------

@pytest.fixture
def clean_limiter():
    auth._login_attempts.clear()
    yield
    auth._login_attempts.clear()


def _csrf_headers(client):
    """CSRF-прослойка требует токен на каждом POST: берём cookie после GET /login."""
    client.get("/login")
    return {"X-CSRF-Token": client.cookies.get("csrf_token") or ""}


def test_login_rate_limit_429_after_10_attempts(client, clean_limiter):
    """10 попыток / 5 мин по IP: одиннадцатая — 429."""
    headers = _csrf_headers(client)
    for _ in range(10):
        r = client.post("/login", data={"username": "ghost_user", "password": "wrong"},
                        headers=headers)
        assert r.status_code == 200          # страница с ошибкой, не блок
    r = client.post("/login", data={"username": "ghost_user", "password": "wrong"},
                    headers=headers)
    assert r.status_code == 429


def test_legit_login_passes_limiter(client, test_operator, clean_limiter):
    """Легитимный вход проходит через лимитер."""
    headers = _csrf_headers(client)
    r = client.post("/login", data={"username": test_operator["name"],
                                    "password": test_operator["password"]},
                    headers=headers, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] in ("/my", "/admin")


def test_dummy_verify_for_unknown_user(client, clean_limiter, monkeypatch):
    """Несуществующий пользователь всё равно проходит PBKDF2-verify (фиктивный хэш),
    чтобы время ответа не выдавало существование логина."""
    calls = []

    def fake_verify(plain, hashed):
        calls.append((plain, hashed))
        return False

    monkeypatch.setattr(auth, "verify_password", fake_verify)
    headers = _csrf_headers(client)
    client.post("/login", data={"username": "definitely_no_such_user", "password": "whatever"},
                headers=headers)
    assert len(calls) == 1
    assert calls[0][1].startswith("pbkdf2$")   # фиктивный хэш — настоящий PBKDF2


# ---------- M3: размер до полного чтения в /upload/preview ----------

def test_preview_oversized_rejected_without_full_read(client, test_operator, monkeypatch):
    """Oversized-файл отклоняется по размеру ДО полного read()."""
    from app.routers import upload
    from starlette.datastructures import UploadFile

    monkeypatch.setattr(upload, "MAX_UPLOAD_SIZE", 100)
    read_calls = []
    orig_read = UploadFile.read

    async def counting_read(self):
        data = await orig_read(self)
        read_calls.append(len(data))
        return data

    monkeypatch.setattr(UploadFile, "read", counting_read)
    c = login_client(client, test_operator["name"], test_operator["password"])
    r = c.post("/upload/preview",
               files=[("files", ("big.json", b"x" * 500, "application/json"))],
               headers={"X-CSRF-Token": c.cookies.get("csrf_token")},
               data={"operator_name": test_operator["name"], "stage": "2"})
    assert r.status_code == 200, r.text
    item = r.json()["files"][0]
    assert item["status"] == "error" and item["reason"]
    assert read_calls == []            # Large-файл не читался целиком


# ---------- M5: Telegram-пересылки помечаются own_text/forwarded_chars ----------

def test_telegram_forward_marked_as_forward(create_telegram_json):
    p = create_telegram_json(messages=[
        {"id": 1, "type": "message", "from": "ТестКлиент", "date": "2025-01-10T10:00:00",
         "text": "Слышал про инсайды?"},
        {"id": 2, "type": "message", "from": "Я", "date": "2025-01-10T10:01:00",
         "text": "Брат, вчера сам зашёл. Инсайд.", "forwarded_from": "Некий канал"},
    ])
    chat = load_telegram_json(p, "ch1", "ТестКлиент", "Я", ["Я"])
    fwd = [m for m in chat.messages if m.is_forward]
    assert len(fwd) == 1
    assert fwd[0].raw["own_text"] == ""                       # пересланное — не своя речь
    assert fwd[0].raw["forwarded_chars"] == len(fwd[0].text)  # объём учтён как пересылка

    attach_turns_to_chat(chat)
    t = [t for t in chat.turns if t.author == "operator" and t.msg_count == 1][0]
    assert t.own_char_count == 0
    assert t.forwarded_char_count == len(fwd[0].text)


# ---------- M6: одна битая дата не роняет загрузку ----------

def test_broken_date_skipped_chat_loads(create_telegram_json):
    p = create_telegram_json(messages=[
        {"id": 1, "type": "message", "from": "ТестКлиент", "date": "2025-01-10T10:00:00",
         "text": "первое"},
        {"id": 2, "type": "message", "from": "Я", "date": "", "text": "битая дата"},
        {"id": 3, "type": "message", "from": "ТестКлиент", "date": "2025-01-10T10:02:00",
         "text": "третье"},
    ])
    chat = load_telegram_json(p, "ch2", "ТестКлиент", "Я", ["Я"])
    assert len(chat.messages) == 2                  # битое сообщение пропущено
    assert [m.text for m in chat.messages] == ["первое", "третье"]


# ---------- L7: id=None → индекс, а не None ----------

def test_null_id_falls_back_to_index(create_telegram_json):
    p = create_telegram_json(messages=[
        {"id": None, "type": "message", "from": "ТестКлиент", "date": "2025-01-10T10:00:00",
         "text": "а"},
        {"id": 7, "type": "message", "from": "Я", "date": "2025-01-10T10:01:00", "text": "б"},
    ])
    chat = load_telegram_json(p, "ch3", "ТестКлиент", "Я", ["Я"])
    assert chat.messages[0].msg_id == 0    # None-ключ → idx
    assert chat.messages[1].msg_id == 7