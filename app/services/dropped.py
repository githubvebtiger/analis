"""Брошенные чаты (п.10 плана): переписки, где последнее слово за собеседником — оператор не ответил.

Разбор — по сохранённому транскрипту («[дд.мм чч:мм] Роль: текст», как build_transcript):
последняя распознанная строка, где роль не «Оператор», — слово клиента. Строка без текста
(голосовое, «вложение ×N») — тоже сообщение клиента: молчание в ответ на него — бросание.
Витрина на странице «Внимание» (/attention): список + фильтр по оператору, страницы фильтрует вызывающий код."""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

from src.empty_mark import is_empty_mark
from app.services.reprocess import RE_LINE

logger = logging.getLogger("analis.dropped")


def last_message(transcript: str) -> Optional[Dict]:
    """Последнее распознанное сообщение транскрипта.
    → {"operator": bool, "text": str (до 200 знаков), "empty": bool — без текста (вложение)} или None."""
    last = None
    for line in (transcript or "").splitlines():
        m = RE_LINE.match(line.strip())
        if m:
            last = m
    if last is None:
        return None
    role = (last.group("role") or "").strip()
    text = (last.group("text") or "").strip()
    return {"operator": role == "Оператор", "text": " ".join(text.split())[:200],
            "empty": not text or is_empty_mark(text)}


def dropped_rows(rows: List[Dict]) -> List[Dict]:
    """rows — db.get_transcript_rows (видимость уже отфильтрована вызывающим кодом).
    → переписки, где последнее слово за собеседником, с last_text / last_empty; новые первыми
    (порядок rows сохраняется)."""
    out: List[Dict] = []
    for r in rows:
        lm = last_message(r.get("transcript") or "")
        if not lm or lm["operator"]:
            continue
        out.append(dict(r, transcript=None, last_text=lm["text"], last_empty=lm["empty"]))
    return out