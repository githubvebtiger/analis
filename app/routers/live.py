"""Живой разбор для браузерного расширения VK (extension/vk-live-assist).

Два входа, оба отвечают одним JSON: фаза, состояние, сигналы, варианты ответа.
- POST /live/analyze — по cookie сессии сайта (csrf-мидлвэр требует x-csrf-token);
- POST /a/<код>/live/analyze — по коду пропуска (админка → /admin/agents): когда продажник
  не залогинен на сайте в этом браузере. Код проверяется как у пропусков ИИ-агентов
  (хэш, срок, отзыв); пропуск обязан быть привязан к оператору.
Тело запроса в обоих случаях — JSON {text: текст диалога} + необязательный chat_id: по нему
сервер помнит между вызовами, до какой фазы дошли и что уже советовалось (таблица live_state).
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


async def analyze_request(request: Request):
    """Общая часть: тело запроса, лимиты, вызов ИИ. Аутентификация — у вызывающего роутера."""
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
    avoid = body.get("avoid")
    if isinstance(avoid, list):
        avoid = [str(a).strip()[:400] for a in avoid if str(a).strip()][:5] or None
    regen = body.get("regen")
    regen = regen if isinstance(regen, int) and 0 <= regen < 3 else None
    chat_id = body.get("chat_id")                    # память чата; нет — разбор как раньше, без памяти
    chat_id = chat_id.strip()[:200] if isinstance(chat_id, str) and chat_id.strip() else None
    try:
        result = await run_in_threadpool(LA.analyze_dialog, text, avoid=avoid, regen=regen, chat_id=chat_id)
    except LLMCallError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    except Exception:
        logger.exception("live analysis failed")
        return JSONResponse({"error": errors.AI_INTERNAL}, status_code=500)
    return JSONResponse(result)


@router.post("/live/analyze")
async def live_analyze(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    return await analyze_request(request)
