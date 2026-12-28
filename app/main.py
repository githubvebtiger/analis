"""
Analis — FastAPI web application for strict VK/Telegram chat analysis.

Здесь только сборка приложения: middleware (CSRF + заголовки), обработчик ошибок,
старт (init_db, сброс зависших статусов ИИ, демо-сид) и подключение роутеров.
Роуты — app/routers/*, общее для них — app/web.py, фоновые задачи ИИ — app/services/ai_jobs.py.

Run (dev):
    uvicorn app.main:app --reload --host 0.0.0.0 --port 8080
"""
from __future__ import annotations

import logging
import os
import re

from dotenv import load_dotenv

# .env — до импорта модулей приложения: они читают окружение при импорте (DEMO_MODE, путь к БД)
load_dotenv()

from fastapi.exceptions import RequestValidationError
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from app import jobs  # noqa: E402
from app.config import BASE_DIR  # noqa: E402
from app.db import clear_stale_llm_running, init_db  # noqa: E402
from app.routers import admin, admin_ai, admin_feedback, agents, ai, analysis, auth, browse, compare, live, outcome_sets, reasons, sellers, upload  # noqa: E402
from app.security import csrf_ok  # noqa: E402
from app.services.agent_access import MaskKeys, mask_key  # noqa: E402
from app.services.demo_seed import _seed_accounts, _seed_demo_chats  # noqa: E402
from app import errors  # noqa: E402
from app.web import _error_page, _wants_json  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("analis")
logging.getLogger("uvicorn.access").addFilter(MaskKeys())      # ключи пропусков ИИ-агентов — не в журнал


# П.17: lifespan вместо устаревшего on_event("startup") — тот же порядок: схема БД, сброс зависших
# статусов ИИ, демо-учётки; PDF-сид в фоне, чтобы не блокировать /health.
from contextlib import asynccontextmanager  # noqa: E402


@asynccontextmanager
async def _lifespan(_app):
    init_db()
    clear_stale_llm_running()
    _seed_accounts()
    jobs.start("demo-seed", _seed_demo_chats)
    yield


app = FastAPI(title="Analis", description="Анализ переписок операторов", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    if _wants_json(request):
        # error — текст для показа на странице; стандартные английские «Not Found» не отдаём
        own = isinstance(exc.detail, str) and any("а" <= ch.lower() <= "я" for ch in exc.detail)
        text = exc.detail if own else errors.http_text(exc.status_code)[1]
        return JSONResponse({"error": text, "detail": text}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))
    if exc.status_code == 401:
        return RedirectResponse(url="/login", status_code=302)
    return _error_page(request, exc.status_code)


@app.exception_handler(RequestValidationError)
async def bad_form_handler(request: Request, exc: RequestValidationError):
    """Форма пришла не полностью или не того вида: вместо технического списка полей — понятный текст."""
    logger.warning("неверный запрос %s %s: %s", request.method, mask_key(request.url.path), exc.errors()[:3])
    # Кривой адрес (/analysis/abc) — это «страница не найдена», а не ошибка заполнения формы
    in_url = all((e.get("loc") or ("",))[0] in ("path", "query") for e in exc.errors()) and bool(exc.errors())
    code = 404 if in_url else 422
    if _wants_json(request):
        return JSONResponse({"error": errors.http_text(code)[1]}, status_code=code)
    return _error_page(request, code)


@app.exception_handler(Exception)
async def crash_handler(request: Request, exc: Exception):
    """Необработанный сбой: подробности — в журнал, пользователю — страница с понятным текстом."""
    logger.exception("сбой при обработке %s %s", request.method, mask_key(request.url.path))
    title, text = errors.http_text(500)
    if _wants_json(request):
        return JSONResponse({"error": text}, status_code=500)
    try:
        return _error_page(request, 500)
    except Exception:
        # Сломан сам шаблон страницы ошибки — отдаём простую страницу, а не пустой ответ
        logger.exception("страница ошибки не собралась")
        return HTMLResponse(f"<!doctype html><meta charset='utf-8'><title>{title}</title>"
                            f"<div style='font: 16px system-ui; max-width: 520px; margin: 80px auto'>"
                            f"<h1 style='font-size: 22px'>{title}</h1><p>{text}</p><p><a href='/'>На главную</a></p></div>",
                            status_code=500)


@app.middleware("http")
async def csrf_and_headers(request: Request, call_next):
    # Превью-прокси и curl -I шлют HEAD — отвечаем как на GET, без тела.
    as_head = request.method == "HEAD"
    if as_head:
        request.scope["method"] = "GET"
    # Живой разбор по пропуску — единственная не-GET-нода в /a/: аутентификация самим кодом,
    # csrf-мидлвэр до неё не доходит (см. agents.agent_live)
    live_agent = re.compile(r"^/a/[^/]+/live/analyze$")
    if request.method != "GET" and request.url.path.startswith("/a/"):
        if not live_agent.match(request.url.path):
            return agents.read_only_page()
    if (request.method not in ("GET", "HEAD", "OPTIONS", "TRACE")
            and request.url.path != "/health" and not live_agent.match(request.url.path)):
        # Кэшируем тело, иначе parse form в middleware съедает stream и Form() даёт 422.
        body = await request.body()

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        request = Request(request.scope, receive)
        token = request.headers.get("x-csrf-token")
        ctype = request.headers.get("content-type") or ""
        if not token and ("form-urlencoded" in ctype or "multipart/" in ctype):
            try:
                form = await request.form()
            except StarletteHTTPException as e:
                # Форму не удалось прочитать (слишком большое поле, оборванная отправка)
                logger.warning("форма не прочитана %s %s: %s", request.method, request.url.path, e.detail)
                if "application/json" in (request.headers.get("accept") or ""):
                    return JSONResponse({"error": errors.http_text(400)[1]}, status_code=400)
                return _error_page(request, 400)
            token = form.get("csrf_token") if form is not None else None
        if not csrf_ok(request, token):
            if "application/json" in (request.headers.get("accept") or ""):
                return JSONResponse({"error": errors.SESSION_EXPIRED}, status_code=403)
            return _error_page(request, 403, "Обновите страницу и повторите действие.", "Сессия устарела")
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if as_head:
        # Возвращаем метод HEAD: uvicorn тогда не ждёт тела под Content-Length
        # (иначе «Response content shorter than Content-Length» на каждый HEAD).
        request.scope["method"] = "HEAD"
        return Response(content=b"", status_code=response.status_code, headers=dict(response.headers))
    return response


# Пути разных роутеров не пересекаются, кроме одного: /sellers/reasons (reasons) — раньше /sellers/{operator_id} (sellers)
for _r in (auth, upload, analysis, ai, browse, compare, live, reasons, sellers, outcome_sets, admin, admin_ai, admin_feedback, agents):
    app.include_router(_r.router)


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port)
