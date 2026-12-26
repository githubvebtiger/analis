"""Верхнее меню: в строке — ежедневная работа, Админка и Методичка — в меню профиля."""
import time

from fastapi.testclient import TestClient

from app.db import create_user, ensure_operator
from app.main import app
from tests.conftest import login_client


def _login(role, op=None):
    name = f"menu_{role}_{time.time_ns()}"
    create_user(name, "testpass12345", role=role, operator_id=op)
    return login_client(TestClient(app), name, "testpass12345")


def _parts(html):
    row = html.split("<!-- Nav Links -->")[1].split("<!-- User Menu -->")[0]
    prof = html.split('class="user-dropdown')[1].split('id="mobile-nav"')[0]
    return row, prof


def test_admin_menu():
    row, prof = _parts(_login("admin").get("/analyses").text)
    for t in ("Все анализы", "Внимание", "Сравнение", "Статистика"):
        assert f"<span>{t}</span>" in row
    for t in ("Админка", "Методичка", "Мой кабинет", "<span>Поиск</span>", "<span>Загрузить</span>"):
        assert t not in row
    for t in ("Админка", "Настройки", "Методичка", "Выйти"):
        assert t in prof


def test_operator_menu():
    op = ensure_operator(f"menu_op_{time.time_ns()}")
    row, prof = _parts(_login("operator", op).get("/my").text)
    for t in ("Мой кабинет", "Внимание", "Сравнение"):
        assert f"<span>{t}</span>" in row
    for t in ("Статистика", "Все анализы", "Админка", "Методичка"):
        assert t not in row
    assert "Админка" not in prof and "Методичка" in prof


def test_search_and_upload_buttons():
    html = _login("admin").get("/analyses").text
    tail = html.split("<!-- User Menu -->")[1]
    assert 'href="/search"' in tail and 'aria-label="Поиск"' in tail
    assert 'href="/upload"' in tail and "Загрузить" in tail
