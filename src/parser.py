from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional

from .models import RawMessage, ParsedChat

def _parse_telegram_dt(dt_str: str) -> datetime:
    """Поддержка форматов Telegram JSON: '2024-05-12T14:22:03' и с часовым поясом ('…+03:00', '…Z')."""
    return datetime.fromisoformat(dt_str.strip())


def _same_clock(dts: List[datetime]) -> List[datetime]:
    """Все времена — по одним часам и без пояса: дату с поясом нельзя вычесть из даты без него.
    С поясом — переводим в пояс первого такого сообщения; без пояса — считаем, что они уже в нём."""
    zone = next((d.tzinfo for d in dts if d.tzinfo), None)
    return [d.astimezone(zone).replace(tzinfo=None) if d.tzinfo else d for d in dts]


def _nick(s: Any) -> str:
    return str(s or "").strip().lstrip("@").casefold()


def _peer_by_id(data: Dict[str, Any], messages: List[Dict[str, Any]]):
    """Функция «сообщение от собеседника» для личного чата или None, если по файлу это не понять.
    В выгрузке личного чата наверху — id и имя собеседника, а оператор подписан своим именем, а не «Я»."""
    if data.get("type") not in (None, "personal_chat") or not data.get("id"):
        return None
    peer = f"user{data['id']}"
    ids = {str(m.get("from_id") or "") for m in messages}
    if len(ids - {peer}) <= 1 and all(i.startswith("user") for i in ids):
        return lambda m: str(m["from_id"]) == peer
    return None


def _peer_by_name(data: Dict[str, Any], messages: List[Dict[str, Any]]):
    """То же по имени собеседника — для выгрузок без id."""
    name, names = _nick(data.get("name")), {_nick(m.get("from")) for m in messages}
    if data.get("type") in (None, "personal_chat") and name and name in names and len(names) == 2:
        return lambda m: _nick(m.get("from")) == name
    return None


def _normalize_author(author_raw: str, operator_aliases: List[str]) -> str:
    """Превращает автора из экспорта в 'operator' или 'client'. Регистр и @ в нике не важны."""
    if not author_raw:
        return "unknown"
    return "operator" if _nick(author_raw) in {_nick(a) for a in operator_aliases} else "client"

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
    messages_raw = [m for m in messages_raw if isinstance(m, dict) and m.get("type") == "message"]  # служебные — мимо
    # Кто оператор: надёжнее всего id собеседника; нет его — подпись «Я»; нет и её — имя собеседника
    is_peer = _peer_by_id(data, messages_raw)
    if not is_peer and not any(_normalize_author(m.get("from") or m.get("from_id"), operator_aliases) == "operator"
                               for m in messages_raw):
        is_peer = _peer_by_name(data, messages_raw)
    times = _same_clock([_parse_telegram_dt(m.get("date", "")) for m in messages_raw])

    msgs: List[RawMessage] = []
    for idx, m in enumerate(messages_raw):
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

        dt = times[idx]

        is_fwd = bool(m.get("forwarded_from") or m.get("forwarded_from_id"))
        fwd_from = m.get("forwarded_from")

        if is_peer:
            author = "client" if is_peer(m) else "operator"
        else:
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
