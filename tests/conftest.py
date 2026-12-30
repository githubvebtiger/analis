"""Pytest fixtures for Analis project."""
from __future__ import annotations

import os
from pathlib import Path

# Изолированная БД и ключ — ДО импорта приложения.
# Свой файл на процесс: параллельные прогоны pytest не затирают друг другу БД
import tempfile

_TEST_DB = Path(tempfile.gettempdir()) / f"analis_pytest_{os.getpid()}.db"
if os.environ.get("ANALIS_TEST_DB"):
    _TEST_DB = Path(os.environ["ANALIS_TEST_DB"])
if _TEST_DB.exists():
    try:
        _TEST_DB.unlink()
    except OSError:
        pass
for _suffix in ("-wal", "-shm"):
    _sidecar = _TEST_DB.parent / (_TEST_DB.name + _suffix)
    if _sidecar.exists():
        try:
            _sidecar.unlink()
        except OSError:
            pass
os.environ["ANALIS_DB_PATH"] = str(_TEST_DB)
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-not-for-production-use"
os.environ["DEMO_MODE"] = "0"
os.environ.pop("ADMIN_PASSWORD", None)
os.environ["ANTHROPIC_API_KEY"] = ""   # не pop: load_dotenv() в app.main вернул бы ключ из .env
os.environ["AI_AUTO_BLOCKS"] = "0"



def tbatch(op_id, uploader, stage: int = 2) -> str:
    """batch_id для тестов: все переписки (оператор, кто загрузил, этап) — одна загрузка, то есть один отчёт."""
    return f"g{op_id}x{uploader}x{stage}"


def tscope(op_id, uploader, stage: int = 2) -> str:
    """scope сводки/вопросов/споров этой тестовой загрузки (формат app/groups.py)."""
    return f"u{uploader or 0}.{tbatch(op_id, uploader, stage)}"


from datetime import datetime, timedelta
from typing import Dict, List
import re

import pytest
from fastapi.testclient import TestClient

from app.db import init_db, ensure_operator, create_user, delete_operator
from app.main import app
from src.models import RawMessage, ParsedChat


def _make_msg(msg_id: int, dt: datetime, author: str, text: str, fwd: bool = False) -> Dict:
    """Сообщение в формате экспорта Telegram (JSON) для синтетических переписок."""
    return {
        "id": msg_id,
        "type": "message",
        "date": dt.isoformat(timespec="seconds"),
        "from": author,
        "text": text,
        "forwarded_from": "Some Channel" if fwd else None,
    }


def extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf-token" content="([^"]*)"', html or "")
    if m:
        return m.group(1)
    m = re.search(r'name="csrf_token" value="([^"]*)"', html or "")
    return m.group(1) if m else ""


@pytest.fixture(scope="session", autouse=True)
def setup_test_db():
    init_db()
    yield
    # Windows: WinError 32 — файл ещё держит соединение (anyio-портал TestClient живёт в
    # пуле потоков и закрывается позже). Сначала гасим наши соединения и ретраимся.
    import gc
    import sqlite3
    import time
    from app.db.connection import get_conn

    try:
        conn = get_conn()          # гасим WAL/SHM и проверяем доступность файла
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    except sqlite3.Error:
        pass
    gc.collect()
    last: OSError | None = None
    for _ in range(10):
        try:
            _TEST_DB.unlink(missing_ok=True)
            for extra in (_TEST_DB.with_suffix(".db-wal"), _TEST_DB.with_suffix(".db-shm")):
                extra.unlink(missing_ok=True)
            return
        except PermissionError as exc:      # WinError 32
            last = exc
            time.sleep(0.2)
    if last:
        raise last


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch):
    """Повторы запросов к API в тестах не ждут паузу."""
    import app.services.llm_analysis as L
    monkeypatch.setattr(L, "_sleep", lambda s: None)


@pytest.fixture(autouse=True)
def _clean_login_limiter():
    """Изоляция M1 rate-limit входа между тестами.

    Счётчик попыток входа — общий на процесс (in-memory по IP). В проде это 10/5мин,
    но в тестах все клиенты делят один IP, и попытки копятся по всей сессии, из-за чего
    поздние тесты ловят 429 и падают не по своей логике. Сбрасываем счётчик перед каждым
    тестом, чтобы каждый начинал с чистого лимита. Собственный тест лимита
    (test_review_a1) делает свои 11 попыток внутри одного теста — сброс перед ним не мешает.
    """
    from app.routers import auth
    auth._login_attempts.clear()
    yield
    auth._login_attempts.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def test_operator():
    name = f"test_op_{datetime.now().timestamp()}"
    oid = ensure_operator(name)
    create_user(name, "testpass12345", role="operator", operator_id=oid)
    yield {"id": oid, "name": name, "password": "testpass12345"}
    delete_operator(oid)


def login_client(client: TestClient, username: str, password: str) -> TestClient:
    page = client.get("/login")
    token = extract_csrf(page.text)
    client.post("/login", data={"username": username, "password": password, "csrf_token": token})
    return client


@pytest.fixture
def sample_parsed_chat() -> ParsedChat:
    base = datetime(2025, 1, 10, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "Привет, расскажи про инсайды"),
        RawMessage(2, base + timedelta(minutes=2), "operator", "Брат, вчера сам зашёл. Инсайд от человека из проекта."),
        RawMessage(3, base + timedelta(minutes=3), "operator", "Уже третий раз беру, всегда +40-70%."),
        RawMessage(4, base + timedelta(minutes=8), "client", "Сколько держать?"),
        RawMessage(5, base + timedelta(minutes=9), "operator", "Держать до цели. Стоп 10%."),
    ]
    chat = ParsedChat(
        chat_id="test:client1:chat1",
        client_name="ТестКлиент",
        operator_account="Я",
        messages=msgs,
    )
    return chat


@pytest.fixture
def sample_turns_chat(sample_parsed_chat: ParsedChat) -> ParsedChat:
    from src.turns import attach_turns_to_chat
    return attach_turns_to_chat(sample_parsed_chat)


@pytest.fixture
def create_telegram_json(tmp_path: Path):
    def _create(client_name: str = "ТестКлиент", messages: List[dict] | None = None) -> Path:
        if messages is None:
            base = datetime(2025, 1, 10, 10, 0)
            messages = [
                _make_msg(1, base, client_name, "Слышал про инсайды?"),
                _make_msg(2, base + timedelta(minutes=1), "Я", "Да, реально. Скину."),
                _make_msg(3, base + timedelta(minutes=3), client_name, "Объём и когда?"),
                _make_msg(4, base + timedelta(minutes=4), "Я", "Брат, вчера сам зашёл. Инсайд."),
            ]

        data = {
            "name": f"Чат с {client_name}",
            "type": "personal_chat",
            "messages": messages
        }
        file_path = tmp_path / f"{client_name}_chat.json"
        file_path.write_text(__import__("json").dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return file_path

    return _create


@pytest.fixture
def temp_pdf_file(tmp_path: Path):
    import fitz

    def _create(content_lines: List[str] | None = None) -> Path:
        if content_lines is None:
            content_lines = [
                "Сообщений: 5",
                "13.01.2025",
                "10:15 · Клиент Тест",
                "Привет, что по SOL?",
                "10:18 · Я",
                "Брат, вчера сам зашёл. Инсайд от источника.",
                "10:20 · Я",
                "Всегда +40%. Скину скрины.",
                "10:25 · Клиент Тест",
                "Сколько держать примерно?",
            ]

        doc = fitz.open()
        page = doc.new_page()
        text = "\n".join(content_lines)
        page.insert_text((50, 50), text, fontsize=11)
        pdf_path = tmp_path / "test_vk_export.pdf"
        doc.save(str(pdf_path))
        doc.close()
        return pdf_path

    return _create
