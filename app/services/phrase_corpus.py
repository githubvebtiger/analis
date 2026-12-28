"""Корпус удачных фраз: реплики операторов из диалогов, закрытых покупкой (исход «bought»).

Используется как образцы хода и стиля для живого разбора (live_assist.analyze_dialog): продажник
видит готовые примеры того, что писали операторы, доведшие разговор до покупки, — отработка сомнений
и подведение к покупке во второй половине диалога, — и адаптирует их под тон текущего разговора.

Корпус строится из закрытых переписок, хранится в app_settings (ключ "phrase_corpus") и пересобирается,
когда устарел или пуст. Если успешных переписок с текстом нет — корпус пуст и в промт ничего не
добавляется. Сборка и чтение отказоустойчивы: ошибка не ломает живой анализ.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import List

from app.db.chats import get_chat_transcript
from app.db.outcomes import get_outcome_rows, outcome_has_text
from app.db.settings import get_setting, set_setting
from app.services.outcomes import effective, is_success

logger = logging.getLogger("analis.live")

CORPUS_KEY = "phrase_corpus"
MAX_ITEMS = 40             # предел фраз в корпусе (размер промта)
PER_CHAT = 3               # предел фраз от одной сделки
MIN_LEN, MAX_LEN = 14, 150  # длина фразы в символах
STALE_DAYS = 7             # корпус действителен столько дней, затем пересборка
ZONE_FRAC = 0.5            # берём реплики операторов из второй половины сделки (отработка и финал)

# Реплика операторов: «[дата время] Оператор: текст» (метка времени и «(имя)» необязательны)
_OP_RE = re.compile(r"^(?:\[[^\]\n]+\]\s*)?Оператор(?:\s*\([^)\n]*\))?\s*:\s*(.+)$", re.M)


def _clean(s: str) -> str:
    """Свернуть пробелы, снять кавычки и краевые пробелы."""
    return re.sub(r"\s+", " ", (s or "").strip()).strip("«»\"'“”„ ")


def _operator_msgs(transcript: str) -> List[str]:
    """Все реплики операторов из транскрипта, по порядку."""
    return [m.group(1) for m in _OP_RE.finditer(transcript or "")]


def build() -> List[str]:
    """Собрать фразы из успешных сделок (исход «bought» с текстом): свежие первыми, из второй
    половины каждой сделки, не больше PER_CHAT фраз с сделки, без дублей, по длине. Пустой список,
    если подходящих сделок нет."""
    seen = set()
    out: List[str] = []
    try:
        rows = get_outcome_rows()
    except Exception:
        logger.exception("Корпус: не удалось получить переписки с исходами")
        return []
    for row in rows:
        if len(out) >= MAX_ITEMS:
            break
        if not outcome_has_text(row) or not is_success(effective(row)):
            continue
        try:
            transcript = get_chat_transcript(row.get("id"))
        except Exception:
            continue
        msgs = _operator_msgs(transcript or "")
        if not msgs:
            continue
        zone = msgs[int(len(msgs) * ZONE_FRAC):] or msgs
        taken = 0
        for raw in zone:
            if taken >= PER_CHAT:
                break
            t = _clean(raw)
            if not (MIN_LEN <= len(t) <= MAX_LEN):
                continue
            key = t.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
            taken += 1
    return out


def get(force: bool = False) -> List[str]:
    """Фразы корпуса: из настроек, если свежие; иначе пересборка. Пустая сборка не сохраняется —
    при следующем вызове попробуем снова (например, когда появится первая успешная сделка)."""
    raw = get_setting(CORPUS_KEY)
    if raw and not force:
        try:
            data = json.loads(raw)
            built = datetime.fromisoformat(data.get("built_at") or "")
            items = [str(x) for x in data.get("items") or []]
            if items and datetime.now() - built < timedelta(days=STALE_DAYS):
                return items
        except (TypeError, ValueError):
            pass
    items = build()
    if items:
        try:
            set_setting(CORPUS_KEY, json.dumps(
                {"built_at": datetime.now().isoformat(), "items": items}, ensure_ascii=False))
        except Exception:
            logger.exception("Корпус: не удалось сохранить в настройки")
    return items


def prompt_block() -> str:
    """Блок для промта живого разбора: удачные фразы как образцы хода и стиля. Пустая строка, если
    корпус пуст или чтение упало — анализ тогда идёт без примеров."""
    try:
        items = get()
    except Exception:
        logger.exception("Корпус: не удалось получить фразы — живой разбор без примеров")
        return ""
    if not items:
        return ""
    lines = "\n".join(f"- {t}" for t in items)
    return (
        "\n\n=== УДАЧНЫЕ ФРАЗЫ ИЗ ЗАКРЫВШИХСЯ ДИАЛОГОВ ===\n"
        "Это слова операторов из диалогов, которые довели клиента до покупки инсайда (вторые половины: "
        "отработка сомнений и подведение к покупке). Используй их как образцы хода и стиля: бери то, "
        "что уместно текущему собеседнику, и адаптируй под тон этого диалога. НЕ копируй дословно и НЕ "
        "переноси из примеров имена, факты или обещания — они из других разговоров; в текущем диалоге "
        "верен только тот текст, который в нём написан.\n"
        + lines
    )