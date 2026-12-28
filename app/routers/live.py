"""Живой разбор для браузерного расширения VK (extension/vk-live-assist): POST /live/analyze.

Расширение шлёт JSON {text: текст диалога} с cookie сессии и заголовком x-csrf-token (csrf-мидлвэр
проверяет их для любого не-GET). Ответ — тот же JSON: фаза, состояние, сигналы, варианты ответа.
"""
from __future__ import annotations

import logging
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app import errors
from app.services import live_assist as LA
from app.services.llm_analysis import LLMCallError
from app.web import get_current_user

logger = logging.getLogger("analis")

router = APIRouter()


@router.post("/live/analyze")
async def live_analyze(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Некорректный запрос: нужен JSON с полем text."}, status_code=400)
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or len(text.strip()) < 20:
        return JSONResponse({"error": "Текст диалога пустой — передайте переписку."}, status_code=400)
    if len(text) > LA.MAX_TEXT:
        text = text[-LA.MAX_TEXT:]                    # хвост важнее: свежие сообщения
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return JSONResponse({"error": errors.AI_NO_KEY}, status_code=400)
    try:
        result = await run_in_threadpool(LA.analyze_dialog, text)
    except LLMCallError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    except Exception:
        logger.exception("live analysis failed")
        return JSONResponse({"error": errors.AI_INTERNAL}, status_code=500)
    return JSONResponse(result)
