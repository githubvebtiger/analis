from __future__ import annotations
import logging
import math
import os
from datetime import datetime, timedelta
from typing import List, Tuple, Optional

from .models import RawMessage, Turn, ParsedChat

logger = logging.getLogger("analis.turns")


def _gap_hours(raw: Optional[str], default: float = 2.0) -> float:
    """SESSION_GAP_HOURS из .env: «2», «2.5», «2,5». Опечатка не роняет сайт — берём 2 часа и пишем в журнал."""
    if raw is None or not raw.strip():
        return default
    try:
        v = float(raw.strip().replace(",", "."))
    except ValueError:
        v = math.nan
    if not math.isfinite(v):
        logger.warning("SESSION_GAP_HOURS=%r — не число, беру %s ч", raw, default)
        return default
    return v


# Порог сессии: паузы дольше него — это не «время ответа», а промежуток между
# сессиями переписки (клиент молчал днями). Такие интервалы искажают медиану/
# макс (напр. 439 ч ≈ 18 дней) и по методичке исключаются из расчёта времени
# ответа. Значение настраивается через env SESSION_GAP_HOURS (0 — не фильтровать).
# Каноническое значение методички — 2 часа.
DEFAULT_SESSION_GAP_SECONDS = _gap_hours(os.environ.get("SESSION_GAP_HOURS")) * 3600

def group_into_turns(messages: List[RawMessage]) -> List[Turn]:
    """Группирует сообщения в тёрны. Строго по автору подряд.

    Вложения без текста (фото, стикер, голосовое) — полноценные сообщения:
    они входят в тёрн (для времени ответа и счётчика), но не добавляют
    символов в объём текста.
    """
    if not messages:
        return []

    turns: List[Turn] = []
    current_author = None
    current_msgs: List[RawMessage] = []

    for m in messages:
        if current_author is None:
            current_author = m.author
            current_msgs = [m]
            continue

        if m.author == current_author:
            current_msgs.append(m)
        else:
            turn = _make_turn(current_msgs, len(turns))
            if turn.msg_count > 0:
                turns.append(turn)
            current_author = m.author
            current_msgs = [m]

    if current_msgs:
        turn = _make_turn(current_msgs, len(turns))
        if turn.msg_count > 0:
            turns.append(turn)

    return turns

def _make_turn(msgs: List[RawMessage], idx: int) -> Turn:
    start = msgs[0].dt
    end = msgs[-1].dt
    text = "\n".join(m.text for m in msgs if m.text).strip()
    char_count = sum(len(m.text) for m in msgs)
    # Своя речь автора без влитых пересылок (для блока 3)
    own_parts = [m.raw.get("own_text", m.text) for m in msgs]
    own_text = "\n".join(p for p in own_parts if p).strip()
    own_char_count = sum(len(m.raw.get("own_text", m.text) or "") for m in msgs)
    forwarded_char_count = sum(m.raw.get("forwarded_chars", 0) for m in msgs)
    return Turn(
        turn_index=idx,
        author=msgs[0].author,
        start_dt=start,
        end_dt=end,
        text=text,
        char_count=char_count,
        msg_count=len(msgs),
        message_indices=[m.msg_id for m in msgs],
        own_text=own_text,
        own_char_count=own_char_count,
        forwarded_char_count=forwarded_char_count,
    )

def attach_turns_to_chat(chat: ParsedChat) -> ParsedChat:
    """Добавляет turns / operator_turns / client_turns + простые агрегаты."""
    turns = group_into_turns(chat.messages)
    chat.turns = turns

    op_turns = [t for t in turns if t.author == "operator"]
    cl_turns = [t for t in turns if t.author == "client"]

    chat.operator_turns = op_turns
    chat.client_turns = cl_turns

    chat.num_turns_operator = len(op_turns)
    chat.num_turns_client = len(cl_turns)

    chat.total_chars_operator = sum(t.char_count for t in op_turns)
    chat.total_chars_client = sum(t.char_count for t in cl_turns)

    return chat

def compute_response_times(chat: ParsedChat, session_gap_seconds: Optional[float] = None,
                           dropped: Optional[dict] = None) -> List[Tuple[int, int, float]]:
    """
    Возвращает список (turn_idx_operator, turn_idx_client_prev, seconds)
    Только для ответов оператора клиенту.
    Время = start оператора - end клиента (предыдущий тёрн)

    Интервалы дольше порога сессии (session_gap_seconds) исключаются как паузы
    между сессиями, а не время ответа. None → порог по умолчанию
    (DEFAULT_SESSION_GAP_SECONDS); 0 или отрицательное → без фильтра.

    Отброшенное считается, а не тихо теряется: если дан словарь dropped,
    в него пишутся счётчики dropped_negative (кривые часы, delta < 0) и
    dropped_gap (паузы дольше порога сессии).
    """
    if session_gap_seconds is None:
        session_gap_seconds = DEFAULT_SESSION_GAP_SECONDS
    samples: List[Tuple[int, int, float]] = []
    neg = 0
    gap = 0
    turns = chat.turns
    for i in range(1, len(turns)):
        prev = turns[i-1]
        curr = turns[i]
        if prev.author == "client" and curr.author == "operator":
            delta = (curr.start_dt - prev.end_dt).total_seconds()
            if delta < 0:  # защита от кривых часов
                neg += 1
                continue
            if session_gap_seconds and session_gap_seconds > 0 and delta > session_gap_seconds:
                gap += 1  # межсессионная пауза — не считаем временем ответа
                continue
            samples.append((curr.turn_index, prev.turn_index, delta))
    if dropped is not None:
        dropped["dropped_negative"] = neg
        dropped["dropped_gap"] = gap
    return samples
