"""Время ответа оператора по перепискам из базы: одна цифра на всех страницах (правила — src/reply_pool)."""
from __future__ import annotations

import logging
from datetime import date
from typing import Dict, Optional

from src.reply_pool import chat_replies

logger = logging.getLogger("analis")


def ref_day(created_at, text_updated_at=None) -> Optional[date]:
    """День, по которому восстанавливается год дат переписки: загрузка или обновление текста — что позже."""
    try:
        return date.fromisoformat(max(str(created_at or ""), str(text_updated_at or ""))[:10])
    except ValueError:
        return None


def safe_chat_replies(transcript, ref, n, median, analysis_id=None) -> dict:
    """chat_replies; сбой счёта по тексту страницу не роняет — остаётся сохранённая медиана."""
    try:
        return chat_replies(transcript, ref, n, median)
    except Exception:
        logger.exception("reply times failed for analysis %s", analysis_id)
        return chat_replies(None, None, n, median)


def load_replies(operator_id: Optional[int] = None, uploaded_by: Optional[int] = None) -> Dict[int, dict]:
    """id анализа → {times, n, median, late, operator_id}. uploaded_by задан → только загрузки этого пользователя."""
    from app.db import get_reply_rows
    out = {}
    for r in get_reply_rows(operator_id, uploaded_by):
        c = safe_chat_replies(r["transcript"], ref_day(r["created_at"], r["text_updated_at"]), r["n"], r["median"], r["id"])
        c["operator_id"] = r["operator_id"]
        out[r["id"]] = c
    return out
