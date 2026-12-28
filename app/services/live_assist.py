"""Живой разбор переписки продажника: «что сказать дальше» (кнопка в чате VK, расширение extension/vk-live-assist).

Отличие от полного разбора: это один лёгкий вызов посреди диалога. Продажник нажимает кнопку —
приходит ответ: текущая фаза, состояние разговора, сигналы клиента и 2–3 варианта следующего
сообщения оператора. Правила те же, что в базе продажника: Методичка_этап2.md + PHASE_GOALS.
"""
from __future__ import annotations

import logging
from pathlib import Path

from app import errors
from app.services.llm_analysis import LLMCallError, _call_claude_structured
from app.services.llm_usage import llm_purpose
from app.services.qual_prompts import PHASE_GOALS

logger = logging.getLogger("analis.live")

MAX_TEXT = 60_000          # лимит символов диалога: дальше выгода от хвоста ниже цены вызова
MIN_LINES = 3              # меньше трёх строк — анализировать нечего
MAX_VARIANTS = 3
MAX_SIGNALS = 5
MAX_WHY = 220

STATES = ("тёплый", "застрял", "сложный", "остывает", "новый")
PHASES = ("Ф1", "Ф2", "Ф3", "Ф4")


def _methodology() -> str:
    try:
        return (Path(__file__).resolve().parents[2] / "Методичка_этап2.md").read_text(encoding="utf-8").strip()
    except OSError:
        logger.exception("Методичка_этап2.md не прочитана — живой разбор без неё")
        return ""


SYSTEM = f"""\
Ты — помощник продажника в переписке VK. Оператор ведёт диалог с собеседником: установка доверительного
контакта и нативное подведение к желанию купить инсайд. Тебе дали текст диалога на текущий момент —
переписка ещё идёт, финала пока нет.

Три задачи:
1. ФАЗА — на какой фазе диалога оператор сейчас (Ф1 знакомство/работа, Ф2 доверие и цели,
   Ф3 возражения, Ф4 желание купить). Фазы идут по порядку; если часть фазы пройдена — считай её
   текущей. В phase_why одной фразой: что видно в тексте.
2. СОСТОЯНИЕ — один из: «тёплый» (контакт живой, собеседник отвечает охотно), «застрял» (оператор
   остановился или собеседник перестал отвечать), «сложный» (возражения, недоверие, проверяет),
   «остывает» (диалог затухает), «новый» (только начали). В state_why — одна фраза с опорой на текст.
3. ВАРИАНТЫ — 2–3 варианта следующего сообщения оператора. Пиши как оператор: просто, по-человечески,
   без давления и допросов, в тоне этой переписки. Факты о себе и о собеседнике бери только из текста
   диалога — ничего не выдумывай. Если застрял — предложи мягкий способ вернуть контакт; если сложно —
   как отработать возражение; если тёплый — какой следующий шаг сценария. В why каждого варианта —
   одна фраза: зачем именно так.

=== МЕТОДИЧКА ЭТАПА 2 ===
{_methodology()}

=== ПРАВИЛА ФАЗ ===
{PHASE_GOALS.strip()}

Ответ — JSON по схеме инструмента. Поля, которых в ситуации нет, оставляй пустыми строками или пустыми списками.
"""

_LIVE_TOOL = {
    "name": "live_assist",
    "description": "Разбор идущего диалога: фаза, состояние и варианты следующего сообщения оператора.",
    "input_schema": {
        "type": "object",
        "properties": {
            "phase": {"type": "string", "enum": list(PHASES)},
            "phase_why": {"type": "string"},
            "state": {"type": "string", "enum": list(STATES)},
            "state_why": {"type": "string"},
            "signals": {"type": "array", "items": {"type": "string"}},
            "variants": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}, "why": {"type": "string"}},
                    "required": ["text", "why"],
                },
            },
        },
        "required": ["phase", "phase_why", "state", "state_why", "signals", "variants"],
    },
}


def _clip(s, limit: int) -> str:
    s = " ".join((s or "").split())
    return s[:limit]


def _normalize(raw) -> dict:
    """Чистим ответ ИИ: неизвестные phase/state — пустая строка, списки режем по длине."""
    if not isinstance(raw, dict):
        raise LLMCallError(errors.AI_BAD_ANSWER)
    out = {
        "phase": raw.get("phase") if raw.get("phase") in PHASES else "",
        "phase_why": _clip(raw.get("phase_why"), MAX_WHY),
        "state": raw.get("state") if raw.get("state") in STATES else "",
        "state_why": _clip(raw.get("state_why"), MAX_WHY),
        "signals": [],
        "variants": [],
    }
    for s in raw.get("signals") or []:
        t = _clip(s, MAX_WHY)
        if t and t not in out["signals"]:
            out["signals"].append(t)
        if len(out["signals"]) >= MAX_SIGNALS:
            break
    for v in raw.get("variants") or []:
        if not isinstance(v, dict):
            continue
        text = _clip(v.get("text"), 1200)
        if len(text) < 10:
            continue
        out["variants"].append({"text": text, "why": _clip(v.get("why"), MAX_WHY)})
        if len(out["variants"]) >= MAX_VARIANTS:
            break
    if not out["variants"]:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return out


@llm_purpose("live_assist")
def analyze_dialog(transcript: str, stage: int = 2) -> dict:
    """Один вызов: фаза, состояние и варианты следующего сообщения по тексту идущего диалога."""
    text = (transcript or "").strip()
    if len(text.splitlines()) < MIN_LINES:
        raise LLMCallError("Диалог слишком короткий — анализировать нечего.")
    raw = _call_claude_structured(SYSTEM, text[-MAX_TEXT:], _LIVE_TOOL, max_tokens=3000)
    return _normalize(raw)
