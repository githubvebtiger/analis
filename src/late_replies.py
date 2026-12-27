"""Ответы оператора позже порога сессии (2 часа): в медиану времени ответа они не входят (src/turns.py),
поэтому отчёт показывает их число рядом с медианой. Сюда попадают и ночи, и перерывы на несколько дней.
Считаем по сохранённому тексту — работает и для переписок, загруженных раньше.
Строка «[вложение без текста ×N]» — несколько сообщений с временем первого: когда пришло последнее, неизвестно,
поэтому долгое ожидание после такой строки собеседника не считаем вовсе."""
from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional, Tuple

from .empty_mark import is_empty_mark
from .timeline import CUT_MARK, timeline
from .turns import DEFAULT_SESSION_GAP_SECONDS


def reply_waits(transcript: Optional[str], ref: Optional[date] = None,
                gap_seconds: Optional[float] = None) -> Optional[Tuple[List[float], int]]:
    """(времена ответов в пределах порога в секундах, число ответов позже порога) или None: в тексте нет меток времени.
    Порог 0 — фильтр выключен: все ответы в пределах."""
    gap = DEFAULT_SESSION_GAP_SECONDS if gap_seconds is None else gap_seconds
    seq = timeline(transcript, ref)
    if seq is None:
        return None
    times, late = [], 0
    prev = None                                 # (когда, оператор ли, время неточное) прошлого сообщения
    for at, is_op, text in seq:
        if prev and is_op and not prev[1]:
            wait = (at - prev[0]).total_seconds()
            if gap > 0 and wait > gap:
                late += not prev[2]
            elif wait >= 0:
                times.append(wait)
        prev = None if CUT_MARK in text else (at, is_op, is_empty_mark(text) and "×" in text)
    return times, late


def late_replies(transcript: Optional[str], ref: Optional[date] = None, n_response: Optional[int] = None,
                 gap_seconds: Optional[float] = None) -> Optional[Dict]:
    """{n: ответов позже порога, total: всех ответов, approx} или None: нет меток времени либо порог выключен (0).
    n_response — ответов в пределах порога по самому файлу. approx — в тексте их другое число: он неполный
    (вырезана середина, старые тексты без вложений), и число поздних приблизительное."""
    gap = DEFAULT_SESSION_GAP_SECONDS if gap_seconds is None else gap_seconds
    waits = reply_waits(transcript, ref, gap) if gap > 0 else None
    if waits is None:
        return None
    in_time, n = len(waits[0]), waits[1]
    known = in_time if n_response is None else n_response
    return {"n": n, "total": n + known, "approx": known != in_time}
