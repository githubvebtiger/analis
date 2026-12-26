from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional

from .models import RawMessage, ParsedChat

def _parse_telegram_dt(dt_str: str) -> datetime:
    """Поддержка форматов Telegram JSON: '2024-05-12T14:22:03' и '2024-05-12T14:22:03+00:00'."""
    if dt_str.endswith('Z'):
        dt_str = dt_str.replace('Z', '+00:00')
    # Try common formats
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.fromisoformat(dt_str) if '+' in dt_str or fmt == "%Y-%m-%dT%H:%M:%S%z" else datetime.strptime(dt_str, fmt)
        except Exception:
            continue
    # Fallback
    return datetime.fromisoformat(dt_str.replace('Z', ''))

def _normalize_author(author_raw: str, operator_aliases: List[str]) -> str:
    """Превращает автора из экспорта в 'operator' или 'client'."""
    if not author_raw:
        return "unknown"
    a = author_raw.strip()
    for alias in operator_aliases:
        if a.lower() == alias.lower() or a == alias:
            return "operator"
    return "client"

def load_telegram_json(
    path: Path,
    chat_id: str,
    client_name: str,
    operator_account: str,
    operator_aliases: List[str]
) -> ParsedChat:
    """Загружает стандартный экспорт Telegram (личный чат)."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    messages_raw = data.get("messages", [])
    if not isinstance(messages_raw, list):
        messages_raw = []

    msgs: List[RawMessage] = []
    for idx, m in enumerate(messages_raw):
        if m.get("type") != "message":
            continue  # skip service messages

        from_field = m.get("from", "") or m.get("from_id", "")
        text = m.get("text", "")
        # Telegram может хранить text как list (с entities)
        if isinstance(text, list):
            # Собираем только текстовые части
            text_parts = []
            for part in text:
                if isinstance(part, str):
                    text_parts.append(part)
                elif isinstance(part, dict):
                    text_parts.append(part.get("text", ""))
            text = "".join(text_parts)
        text = str(text or "")

        dt = _parse_telegram_dt(m.get("date", ""))

        is_fwd = bool(m.get("forwarded_from") or m.get("forwarded_from_id"))
        fwd_from = m.get("forwarded_from")

        author = _normalize_author(from_field, operator_aliases)

        msgs.append(RawMessage(
            msg_id=m.get("id", idx),
            dt=dt,
            author=author,
            text=text,
            is_forward=is_fwd,
            forwarded_from=fwd_from,
            raw=m
        ))

    return ParsedChat(
        chat_id=chat_id,
        client_name=client_name,
        operator_account=operator_account,
        messages=msgs
    )

def load_chat_auto(
    path: Path,
    chat_id: str,
    client_name: str,
    operator_account: str,
    operator_aliases: List[str]
) -> ParsedChat:
    """Авто-определение формата (пока только Telegram JSON)."""
    if path.suffix.lower() == ".json":
        return load_telegram_json(path, chat_id, client_name, operator_account, operator_aliases)
    raise ValueError(f"Unsupported chat format: {path.suffix} for {path}")
