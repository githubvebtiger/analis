"""Сообщения переписки по порядку с полной датой и временем — из сохранённого текста («[ДД.ММ ЧЧ:ММ] Автор: текст»)."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import List, Optional, Tuple

from .daily_rounds import MAX_SPAN_DAYS, _dates, _is_operator
from .transcript_msgs import parse_messages

_TS = re.compile(r"^(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})$")
# Метка пропуска середины длинной переписки (app/services/llm_analysis.py): parse_messages клеит её
# к тексту предыдущего сообщения; через пропуск промежутки не считаем
CUT_MARK = "[...середина переписки опущена"


def timeline(transcript: Optional[str], ref: Optional[date] = None) -> Optional[List[Tuple[datetime, bool, str]]]:
    """[(когда, оператор ли, текст)] или None, если в тексте нет меток времени (или даты мусорные).
    ref — день загрузки: по нему восстанавливается год (как в daily_rounds)."""
    raw = []
    for ts, author, text in parse_messages(transcript or ""):
        m = _TS.match(ts.strip())
        if m:
            raw.append(((int(m.group(1)), int(m.group(2))), int(m.group(3)), int(m.group(4)),
                        _is_operator(author), text))
    if not raw:
        return None
    dates = _dates([x[0] for x in raw], ref or date.today())
    seq = []
    for (_, hh, mm, is_op, text), d in zip(raw, dates):
        if d is None:
            continue
        try:
            seq.append((datetime(d.year, d.month, d.day, hh, mm), is_op, text))
        except ValueError:          # 25:70 и прочий мусор — сообщение без времени
            continue
    if not seq:
        return None
    days = [at.date() for at, _, _ in seq]
    if (max(days) - min(days)).days >= MAX_SPAN_DAYS:
        return None
    return seq
