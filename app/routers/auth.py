"""Вход, выход, первичная настройка, смена своего пароля, /health."""
from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.config import DEMO_MODE
from app.db import count_users, create_user, get_user_by_username, rehash_user_password, update_user_password, verify_password
from app.security import clear_session_cookie, csrf_from_request, set_csrf_cookie, set_session_cookie
from app.web import _render, get_current_user

logger = logging.getLogger("analis")

router = APIRouter()


def _users_exist() -> bool:
    try:
        return count_users() > 0
    except Exception:
        return False


@router.get("/", response_class=HTMLResponse)
async def home(request: Request):
    if not _users_exist() and not DEMO_MODE:
        return RedirectResponse(url="/setup", status_code=302)
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") == "operator":
        return RedirectResponse(url="/my", status_code=302)
    return RedirectResponse(url="/admin", status_code=302)


@router.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    if _users_exist():
        return RedirectResponse(url="/login", status_code=302)
    return _render("setup.html", {"request": request, "error": None, "current_user": None})


@router.post("/setup", response_class=HTMLResponse)
async def setup_create(request: Request, username: str = Form("admin"), password: str = Form(...), password2: str = Form("")):
    if _users_exist():
        return RedirectResponse(url="/login", status_code=302)
    username = (username or "admin").strip() or "admin"
    if len(password) < 10:
        return _render("setup.html", {"request": request, "error": "Пароль не короче 10 символов", "current_user": None})
    if password2 and password != password2:
        return _render("setup.html", {"request": request, "error": "Пароли не совпадают", "current_user": None})
    uid = create_user(username, password, role="admin")
    resp = RedirectResponse(url="/admin", status_code=303)
    set_session_cookie(resp, uid)
    return resp


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    return _render("settings.html", {
        "request": request, "current_user": current_user,
        "error": request.query_params.get("error"),
        "ok": request.query_params.get("ok"),
    })


@router.post("/settings/password")
async def change_password(request: Request, current: str = Form(...), new: str = Form(...), new2: str = Form(...)):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    if len(new) < 10:
        return RedirectResponse(url="/settings?error=" + quote("Пароль не короче 10 символов"), status_code=303)
    if new != new2:
        return RedirectResponse(url="/settings?error=" + quote("Пароли не совпадают"), status_code=303)
    if not verify_password(current, user["hashed_password"]):
        return RedirectResponse(url="/settings?error=" + quote("Текущий пароль неверен"), status_code=303)
    update_user_password(user["id"], new)
    return RedirectResponse(url="/settings?ok=1", status_code=303)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str = None):
    if not _users_exist() and not DEMO_MODE:
        return RedirectResponse(url="/setup", status_code=302)
    if not error and request.query_params.get("expired"):
        error = "Сессия закончилась — войдите заново. Файлы не загрузились: после входа добавьте их ещё раз."
    return _render("login.html", {"request": request, "error": error, "current_user": None})


@router.post("/login", response_class=HTMLResponse)
async def login(request: Request, username: str = Form(...), password: str = Form(...)):
    user = get_user_by_username(username)
    if not user or not verify_password(password, user["hashed_password"]):
        return _render("login.html", {"request": request, "error": "Неверный логин или пароль", "current_user": None})
    try:
        rehash_user_password(user["id"], password)
    except Exception:
        logger.exception("password rehash failed")
    redirect_to = "/my" if user.get("role") == "operator" else "/admin"
    resp = RedirectResponse(url=redirect_to, status_code=302)
    set_session_cookie(resp, user["id"])
    set_csrf_cookie(resp, csrf_from_request(request))
    return resp


@router.get("/logout")
async def logout():
    resp = RedirectResponse(url="/login", status_code=302)
    clear_session_cookie(resp)
    return resp


@router.get("/health")
async def health():
    return JSONResponse({"status": "ok", "service": "analis"})
