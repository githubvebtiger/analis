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
from app.services.qual_prompts import PHASE_GOALS, PHASE_SCRIPT
from app.services import phrase_corpus

logger = logging.getLogger("analis.live")

MAX_TEXT = 60_000          # лимит символов диалога: дальше выгода от хвоста ниже цены вызова
MIN_LINES = 3              # меньше трёх строк — анализировать нечего
MAX_VARIANTS = 3
MAX_SIGNALS = 5
MAX_WHY = 220
TAIL_MESSAGES = 10         # сколько последних реплик идут в блок «Текущий момент» дословно

STATES = ("тёплый", "застрял", "сложный", "остывает", "новый")
PHASES = ("Ф1", "Ф2", "Ф3", "Ф4")
PROFILE_KEYS = ("facts", "objections", "agreements")   # профиль клиента: известно / возражения / договорённости
PROFILE_MAX = 6                                       # пунктов в каждом списке профиля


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

Задачи:
1. ФАЗА — на какой фазе диалога оператор сейчас (Ф1 знакомство/работа, Ф2 доверие и цели,
   Ф3 возражения, Ф4 желание купить). Фазы идут по порядку; если часть фазы пройдена — считай её
   текущей. В phase_why одной фразой: что видно в тексте.
2. СОСТОЯНИЕ — один из: «тёплый» (контакт живой, собеседник отвечает охотно), «застрял» (оператор
   остановился или собеседник перестал отвечать), «сложный» (возражения, недоверие, проверяет),
   «остывает» (диалог затухает), «новый» (только начали). В state_why — одна фраза с опорой на текст.
3. СИГНАЛЫ — короткими фразами ключевые признаки состояния собеседника, которые РЕАЛЬНО видны в
   тексте: как он отвечает (охотно / сухо / с сомнениями), что спрашивает или просит, где затих,
   на что намекнул, что поддержало или остудило диалог. Только то, что есть в переписке; чего нет —
   оставляй список пустым. Не выдумывай сигналы «на всякий случай».
4. ВАРИАНТЫ — 2–3 варианта следующего сообщения оператора. Пиши как оператор: просто, по-человечески,
   КОРОТКО (1–3 предложения, как в живой переписке VK, а не сочинение), без давления и допросов,
   в тоне этой переписки — по возможности словами самого собеседника. Факты о себе и о собеседнике
   бери только из текста диалога — ничего не выдумывай и не обещай того, чего оператор не давал.
   ВАРИАНТЫ ДОЛЖНЫ РАЗЛИЧАТЬСЯ ПОДХОДОМ, а не только формулировкой: например, один — мягкий возврат
   к контакту после паузы, другой — отработка возражения из текста, третий — новый зацеп или следующий
   шаг сценария. Не подталкивай к покупке раньше Ф4; если в тексте есть возражение — не игнорируй его.
   Цель — чтобы собеседник САМ захотел купить инсайд, поэтому НЕ предлагай бросить тему или свернуть
   разговор («ладно, проехали», «да это всё ерунда», «мне и так норм»): при сомнении отработай его доводом
   по сути или вернись к теме нативно позже — бросить тему инсайда и обесценить покупку нельзя, это
   записанные ошибки. Остановиться уместно только после жёсткого отказа от общения («не пиши мне»,
   «отстань»). Если застрял — мягко верни контакт к теме покупки; если сложно — отработай возражение;
   если тёплый — скажи, какой следующий шаг к покупке. В why каждого варианта — одна фраза: почему этот
   ход уместен именно сейчас.

   ГДЕ ОТВЕТВАТЬ: диалог разделён на блоки «Ранее (контекст)» и «Текущий момент». Твой вариант —
   прямое продолжение ПОСЛЕДНЕГО сообщения из «Текущего момента»; не цепляйся за середину диалога:
   если там была тема, но собеседник её уже отпустил или сменил её — не возвращайся к ней без
   необходимости. Если в «Текущий момент» последняя реплика от оператора и собеседник не ответил —
   это пауза в ожидании: предлагай мягкое напоминание или новый зацеп, без «ну что?» и давления;
   состояние при этом — «остывает» или «застрял».
   В поле anchor — дословная цитата последнего сообщения из «Текущего момента», на которое ты
   отвечаешь (до 200 символов; если последним писал оператор — цитата его же реплики).
5. ПРОФИЛЬ КЛИЕНТА — заполни блок profile по всему диалогу: facts — что известно о собеседнике
   (имя, род занятий, обстоятельства); objections — возражения и сомнения, которые он высказывал;
   agreements — о чём договорились или что для него важно. Только из текста, короткими фразами;
   чего в диалоге нет — оставляй список пустым.

=== МЕТОДИЧКА ЭТАПА 2 ===
{_methodology()}

=== ПРАВИЛА ФАЗ ===
{PHASE_GOALS.strip()}

=== СЦЕНАРИЙ ФАЗ (гайды) ===
{PHASE_SCRIPT.strip()}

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
            "signals": {"type": "array", "items": {"type": "string"},
                        "description": "Ключевые признаки состояния собеседника, реально видимые в тексте."},
            "anchor": {"type": "string",
                       "description": "Дословная цитата последнего сообщения из «Текущего момента» — на что отвечаем."},
            "profile": {
                "type": "object",
                "description": "Профиль клиента по всему диалогу: дополняется по мере переписки.",
                "properties": {
                    "facts": {"type": "array", "items": {"type": "string"},
                              "description": "Что известно о собеседнике."},
                    "objections": {"type": "array", "items": {"type": "string"},
                                   "description": "Возражения и сомнения собеседника."},
                    "agreements": {"type": "array", "items": {"type": "string"},
                                   "description": "Договорённости и важное для собеседника."},
                },
            },
            "variants": {
                "type": "array",
                "description": "2–3 коротких варианта следующего сообщения оператора; варианты различаются подходом.",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Текст сообщения: 1–3 предложения, тон переписки."},
                        "why": {"type": "string", "description": "Одна фраза: почему этот ход уместен сейчас."},
                    },
                    "required": ["text", "why"],
                },
            },
        },
        "required": ["phase", "phase_why", "state", "state_why", "signals", "anchor", "profile", "variants"],
    },
}


def _clip(s, limit: int) -> str:
    s = " ".join((s or "").split())
    return s[:limit]


def _norm_profile(raw) -> dict:
    """Профиль клиента: три списка, каждый режется до PROFILE_MAX коротких фраз, дубли убираем."""
    out = {}
    for k in PROFILE_KEYS:
        lst = raw.get(k)
        items = []
        if isinstance(lst, list):
            for s in lst:
                t = _clip(s, 160)
                if t and t not in items:
                    items.append(t)
                if len(items) >= PROFILE_MAX:
                    break
        out[k] = items
    return out


def _normalize(raw) -> dict:
    """Чистим ответ ИИ: неизвестные phase/state — пустая строка, списки режем по длине."""
    if not isinstance(raw, dict):
        raise LLMCallError(errors.AI_BAD_ANSWER)
    out = {
        "phase": raw.get("phase") if raw.get("phase") in PHASES else "",
        "phase_why": _clip(raw.get("phase_why"), MAX_WHY),
        "state": raw.get("state") if raw.get("state") in STATES else "",
        "state_why": _clip(raw.get("state_why"), MAX_WHY),
        "anchor": _clip(raw.get("anchor"), 300),        # на какую реплику отвечаем — показываем в панели
        "profile": _norm_profile(raw.get("profile") if isinstance(raw.get("profile"), dict) else {}),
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


def _split_dialog(text: str):
    """Разрез на контекст и текущий момент: последние TAIL_MESSAGES строк — дословно, остальное —
    ранее. Так модель не цепляется за середину длинного диалога и не предлагает ответ,
    оторванный от текущего момента."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) <= TAIL_MESSAGES:
        return "", text
    return "\n".join(lines[:-TAIL_MESSAGES]), "\n".join(lines[-TAIL_MESSAGES:])


@llm_purpose("live_assist")
def analyze_dialog(transcript: str, stage: int = 2) -> dict:
    """Один вызов: фаза, состояние и варианты следующего сообщения по тексту идущего диалога."""
    text = (transcript or "").strip()
    if len(text.splitlines()) < MIN_LINES:
        raise LLMCallError("Диалог слишком короткий — анализировать нечего.")
    early, now = _split_dialog(text[-MAX_TEXT:])
    blocks = []
    if early:
        blocks.append("=== Ранее (контекст; не текущий момент) ===\n" + early)
    blocks.append("=== Текущий момент (последние реплики — отвечать именно на них) ===\n" + now)
    # корпус удачных фраз как образцы хода и стиля (пустой корпус — блок не добавляется)
    system = SYSTEM + phrase_corpus.prompt_block()
    raw = _call_claude_structured(system, "\n\n".join(blocks), _LIVE_TOOL, max_tokens=3000)
    return _normalize(raw)
