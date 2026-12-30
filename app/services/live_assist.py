"""Живой разбор переписки продажника: «что сказать дальше» (кнопка в чате VK, расширение extension/vk-live-assist).

Отличие от полного разбора: это один лёгкий вызов посреди диалога. Продажник нажимает кнопку —
приходит ответ: текущая фаза, состояние разговора, сигналы клиента и 2–3 варианта следующего
сообщения оператора. Правила те же, что в базе продажника: Методичка_этап2.md + PHASE_GOALS.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from app import errors
from app.services.llm_analysis import LLMCallError, _call_claude_structured
from app.services.llm_usage import llm_purpose
from app.services.qual_prompts import PHASE_SCRIPT_LIVE, LIVE_PHASE_RULES
from app.services import phrase_corpus
from app.db.live_state import get_live_state, save_live_state
from app.db.settings import get_setting

logger = logging.getLogger("analis.live")

MAX_TEXT = 60_000          # лимит символов диалога: дальше выгода от хвоста ниже цены вызова
MIN_LINES = 3              # меньше трёх строк — анализировать нечего
MAX_VARIANTS = 3
MAX_SIGNALS = 5
CORPUS_LIMIT = 12          # предел готовых фраз корпуса, которые показываем в панели
CORPUS_ENABLED_KEY = "corpus_enabled"   # корпус скрыт по умолчанию: мало переписок — не с чего брать
MAX_MOVES = 10             # сколько уже предложенных ходов держим в памяти чата
MOVE_MAX = 200             # длина одного хода в памяти и в промпте
MAX_STEPS = 12             # сколько отработанных шагов сценария держим в памяти чата


def _corpus_on() -> bool:
    """Тумблер корпуса: включается настройкой corpus_enabled=1, когда загружено больше переписок."""
    try:
        return (get_setting(CORPUS_ENABLED_KEY, "0") or "0") == "1"
    except Exception:
        return False


_ASKED_Q_RE = re.compile(r"Оператор[^:\n]*:[^\n]*\?", re.M)


def _asked_questions(text: str, limit: int = 8) -> list:
    """Уже заданные оператором вопросы (строки с вопросительным знаком) — чтобы модель не
    повторяла их дословно: вопрос о семье/целях/покупке задаётся один раз за переписку."""
    out = []
    for m in _ASKED_Q_RE.finditer(text or ""):
        q = re.sub(r"\s+", " ", m.group(0)).strip()
        if len(q) > 90:
            q = q[:90]
        if q not in out:
            out.append(q)
        if len(out) >= limit:
            break
    return out
MAX_WHY = 220
TAIL_MESSAGES = 10         # сколько последних реплик идут в блок «Текущий момент» дословно

STATES = ("тёплый", "застрял", "сложный", "остывает", "новый")
PHASES = ("Ф1", "Ф2", "Ф3", "Ф4")
PROFILE_KEYS = ("facts", "objections", "agreements")   # профиль клиента: известно / возражения / договорённости
PROFILE_MAX = 6                                       # пунктов в каждом списке профиля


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
   Различай: собеседник молчит НА конкретный вопрос (не ответил на вопрос) и просто
   молчит (пауза без вопроса) — это разные состояния и разные ходы.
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

   ФОРМУЛА ОТРАБОТКИ ВОЗРАЖЕНИЯ: сначала признать опасение своими словами («понимаю, почему ты
   сомневаешься»), потом довод по сути — торговля вслепую против входа по информации заранее,
   проверенные графики и даты сообщений; не соглашаться с «махинациями» через «тема серая» без
   довода; после отказа не дожимать упрёками — одно напоминание и пауза.

   ЧИСТЫЙ ЯЗЫК: пиши только по-русски, в тоне оператора и его словах; без иностранных вставок
   и канцелярита. На Ф2 не задавай вопрос о покупке — покупки ещё нет; вопрос о покупке
   уместен только на Ф3/Ф4. При застревании на Ф2 возвращай контакт к доверию и целям, а не к покупке
   (возврат к покупке — только Ф3/Ф4).

   ПОРЯДОК ХОДА (важно): сначала определи поле next_step — одно предложение: что дальше ДОЛЖНО быть по
   сценарию для определённой фазы (следующий ход из блока «СЦЕНАРИЙ ФАЗ»). Потом строй варианты вокруг
   него: каждый вариант обязан сначала ответить на последний конкретный вопрос, цифру или возражение
   собеседника из текста (если такой есть в «Текущем моменте»), и лишь затем вести к шагу next_step.
   Обобщённые варианты без привязки к цифрам и вопросам из текста и без шага сценария — не годятся:
   они и есть та «фигня», ради которой продажник жмёт кнопку.

   ПРАВИЛО ДВИЖЕНИЯ: иди по подпунктам ТЕКУЩЕЙ фазы из блока «СЦЕНАРИЙ ФАЗ» по порядку. То, что уже
   задано или сделано (см. блок «Уже заданные вопросы») — НЕ повторяй ни дословно, ни по смыслу,
   переходи к следующему подпункту. Смену фазы считай только когда текущая пройдена (есть признак
   из блока «КОГДА ФАЗА ПРОЙДЕНА»), иначе — застревание. В поле scenario_step — короткий дословный
   подпункт сценария, который закрывает этот ход (по нему ведётся учёт пройденного).

   ГДЕ ОТВЕТВАТЬ: диалог разделён на блоки «Ранее (контекст)» и «Текущий момент». Твой вариант —
   прямое продолжение ПОСЛЕДНЕГО сообщения из «Текущего момента»; не цепляйся за середину диалога:
   если там была тема, но собеседник её уже отпустил или сменил её — не возвращайся к ней без
   необходимости. Если в «Текущий момент» последняя реплика от оператора и собеседник не ответил —
   это пауза в ожидании: предлагай мягкое напоминание или новый зацеп, без «ну что?» и давления;
   состояние при этом — «остывает» или «застрял».
   В поле anchor — дословная цитата последнего сообщения из «Текущего момента», на которое ты
   отвечаешь (до 200 символов; если последним писал оператор — цитата его же реплики).
6. ПРОФИЛЬ КЛИЕНТА — заполни блок profile по всему диалогу: facts — что известно о собеседнике
   (имя, род занятий, обстоятельства); objections — возражения и сомнения, которые он высказывал;
   agreements — о чём договорились или что для него важно. Только из текста, короткими фразами;
   чего в диалоге нет — оставляй список пустым.

=== СЦЕНАРИЙ ФАЗ (гайды) ===
{PHASE_SCRIPT_LIVE.strip()}

=== КОГДА ФАЗА ПРОЙДЕНА ===
{LIVE_PHASE_RULES.strip()}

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
            "next_step": {"type": "string",
                          "description": "Одно предложение: что дальше должно быть по сценарию для этой фазы."},
            "scenario_step": {"type": "string",
                              "description": "Какой подпункт сценария ТЕКУЩЕЙ фазы отработан этим ходом — "
                                             "дословно из блока «СЦЕНАРИЙ ФАЗ» (короткая цитата подпункта, "
                                             "до 200 символов). Если фаза только началась и подпункт ещё не "
                                             "отработан — пустая строка."},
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
        "required": ["phase", "phase_why", "state", "state_why", "signals", "anchor", "next_step",
                     "scenario_step", "profile", "variants"],
    },
}

# Two-pass (LIVE_TWO_PASS=1): pass-1 — только план (фаза/состояние/шаг, дешёвая модель);
# pass-2 — opus строит варианты строго по плану. План упал — разбор одним вызовом.
_LIVE_TOOL_PLAN = {
    "name": "live_assist_plan",
    "description": "Планирование разбора: фаза, состояние и шаг сценария — без вариантов сообщений.",
    "input_schema": {
        "type": "object",
        "properties": {p: _LIVE_TOOL["input_schema"]["properties"][p] for p in
                       ("phase", "phase_why", "state", "state_why", "signals", "anchor", "next_step", "scenario_step")},
        "required": ["phase", "phase_why", "state", "state_why", "signals", "anchor", "next_step", "scenario_step"],
    },
}


def _two_pass_enabled() -> bool:
    """Тумблер two-pass: LIVE_TWO_PASS=1 (по умолчанию выключен — один вызов, как раньше)."""
    return (os.environ.get("LIVE_TWO_PASS") or "0").strip().lower() in ("1", "true", "yes", "on")


def _plan_model() -> str:
    return (os.environ.get("LIVE_TWO_PASS_MODEL") or "claude-opus-5-5").strip()


def _plan_lines(plan: dict) -> str:
    lines = [f"Фаза: {plan.get('phase')}", f"Состояние: {plan.get('state')}"]
    if plan.get("anchor"):
        lines.append(f"Отвечаем на реплику: {plan['anchor']}")
    if plan.get("next_step"):
        lines.append(f"Следующий шаг сценария: {plan['next_step']}")
    if plan.get("scenario_step"):
        lines.append(f"Отработанный подпункт: {plan['scenario_step']}")
    for s in (plan.get("signals") or [])[:6]:
        lines.append(f"Сигнал: {s}")
    return "\n".join(lines)


def _analyze_two_pass(system: str, user: str) -> dict:
    """Two-pass: план (дешёвая модель) → варианты (основная модель) по плану.
    План не вернулся или упал — страховка: полный разбор одним вызовом."""
    try:
        plan = _call_claude_structured(system, user, _LIVE_TOOL_PLAN, max_tokens=1500, model=_plan_model())
        if isinstance(plan, dict) and plan.get("phase") in PHASES:
            return _call_claude_structured(
                system,
                user + "\n\n=== ПЛАН РАЗБОРА (pass 1: фаза и шаг уже определены) ===\n" + _plan_lines(plan) +
                "\nСтрой варианты СТРОГО по этому плану: та же фаза, шаг next_step и подпункт scenario_step.",
                _LIVE_TOOL, max_tokens=3000)
        logger.warning("Two-pass: план без фазы (%r) — разбор одним вызовом", type(plan).__name__)
    except Exception:
        logger.exception("Two-pass: pass-1 упал — разбор одним вызовом")
    return _call_claude_structured(system, user, _LIVE_TOOL, max_tokens=3000)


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
        "next_step": _clip(raw.get("next_step"), MAX_WHY),   # следующий ход сценария — показываем в панели
        "scenario_step": _clip(raw.get("scenario_step") or "", 200),  # отработанный шаг — копится в памяти чата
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


def _phase_idx(phase) -> int:
    """Порядковый номер фазы; -1 — фаза неизвестна (фиксация ведётся по максимуму)."""
    try:
        return PHASES.index(phase)
    except ValueError:
        return -1


def _load_memory(chat_id) -> dict:
    """Что уже было по этому чату: фаза, профиль, предложенные ходы. Пустой dict — чат новый
    или chat_id не передали. Сбой БД память не ломает: разбор всё равно отвечает, просто без неё."""
    if not chat_id:
        return {}
    try:
        return get_live_state(chat_id) or {}
    except Exception:
        logger.exception("Память живого разбора: не удалось прочитать состояние — разбор без памяти")
        return {}


def _memory_block(memory: dict) -> str:
    """Блок памяти в промпт: лестница фаз (достигнутая и следующая ступень), отработанные шаги
    сценария, последний шаг, уже предложенные ходы, профиль клиента. Пустая строка — память пуста."""
    lines = []
    idx = _phase_idx(memory.get("phase"))
    if idx >= 0:
        done = ", ".join(PHASES[:idx + 1])
        lines.append(f"Пройдено: {done} — ниже неё не откатывайся; более бедный текст не отменяет "
                     f"пройденные фазы.")
        if idx + 1 < len(PHASES):
            lines.append(f"Следующая ступень: {PHASES[idx + 1]} — переходи, только когда текущая фаза "
                         f"пройдена (признак из блока «КОГДА ФАЗА ПРОЙДЕНА»).")
    elif memory.get("phase"):
        lines.append(f"Фаза: достигнута {memory['phase']} — ниже неё не откатывайся.")
    steps = memory.get("steps") or []
    if steps:
        lines.append("Отработанные шаги сценария (не повторяй их — веди дальше):")
        lines += [f"  - {s}" for s in steps[-MAX_STEPS:]]
    if memory.get("next_step"):
        lines.append(f"Последний шаг сценария: {_clip(memory['next_step'], MAX_WHY)}")
    moves = memory.get("moves") or []
    if moves:
        lines.append("Уже предложенные ходы (не повторяй их ни дословно, ни по смыслу — веди дальше):")
        lines += [f"  {i + 1}. {_clip(m, MOVE_MAX)}" for i, m in enumerate(moves)]
    profile = memory.get("profile") or {}
    prof = []
    for key, label in (("facts", "известно"), ("objections", "возражения"), ("agreements", "договорённости")):
        items = profile.get(key) or []
        if items:
            prof.append(f"  {label}: " + "; ".join(_clip(s, 120) for s in items))
    if prof:
        lines.append("Профиль клиента (дополняй по новому тексту, не перезаписывай):")
        lines += prof
    if not lines:
        return ""
    return "=== ПАМЯТЬ ЭТОГО ЧАТА (что уже было; предыдущие вызовы) ===\n" + "\n".join(lines)


def _remember(chat_id, memory: dict, result: dict) -> dict:
    """Свести ответ с памятью чата и сохранить: фаза — максимум по всем вызовам (фиксация:
    откат при более бедном тексте не происходит), профиль — объединение старых и новых пунктов,
    новые варианты — в историю ходов. Сбой БД разбор не ломает: результат уходит в панель."""
    if not chat_id:
        return result
    old_idx = _phase_idx(memory.get("phase"))
    new_idx = _phase_idx(result.get("phase"))
    best = max(old_idx, new_idx)
    if old_idx >= 0 and new_idx > old_idx + 1:
        logger.warning("Живой разбор: перескок фазы %s → %s (chat_id=%s) — промежуточные фазы не подтверждены "
                       "текстом; максимум взят в БД", PHASES[old_idx], PHASES[new_idx], chat_id)
    if best >= 0 and new_idx < old_idx:
        result["phase"] = memory.get("phase")       # отката нет — держим зафиксированную фазу
    moves = list(memory.get("moves") or [])
    for v in result.get("variants") or []:
        t = _clip(v.get("text"), MOVE_MAX)
        if t and t not in moves:
            moves.append(t)
    moves = moves[-MAX_MOVES:]
    steps = list(memory.get("steps") or [])
    step = _clip(result.get("scenario_step") or "", 200)
    if step and step not in steps:
        steps.append(step)
    steps = steps[-MAX_STEPS:]
    profile = {}
    old_profile = memory.get("profile") or {}
    for key in PROFILE_KEYS:
        merged = list(old_profile.get(key) or [])
        for s in result["profile"].get(key) or []:
            if s not in merged:
                merged.append(s)
        profile[key] = merged[:PROFILE_MAX]
    result["profile"] = profile
    try:
        save_live_state(chat_id,
                        phase=PHASES[best] if best >= 0 else "",
                        phase_idx=best if best >= 0 else None,
                        profile=profile, moves=moves,
                        next_step=result.get("next_step") or memory.get("next_step"),
                        steps=steps)
    except Exception:
        logger.exception("Память живого разбора: не удалось сохранить состояние — разбор без записи")
    return result


@llm_purpose("live_assist")
def analyze_dialog(transcript: str, stage: int = 2, avoid=None, regen=None, chat_id: str = None) -> dict:
    """Один вызов: фаза, состояние и варианты следующего сообщения по тексту идущего диалога.
    chat_id — ключ памяти между вызовами (таблица live_state): фаза фиксируется, уже предложенные
    ходы и профиль уходят в промпт, новые — сохраняются."""
    text = (transcript or "").strip()
    if len(text.splitlines()) < MIN_LINES:
        raise LLMCallError("Диалог слишком короткий — анализировать нечего.")
    early, now = _split_dialog(text[-MAX_TEXT:])
    blocks = []
    if early:
        blocks.append("=== Ранее (контекст; не текущий момент) ===\n" + early)
    blocks.append("=== Текущий момент (последние реплики — отвечать именно на них) ===\n" + now)
    asked = _asked_questions(text)
    if asked:
        blocks.append("=== УЖЕ ЗАДАННЫЕ ВОПРОСЫ (не повторять) ===\n"
                      "Эти вопросы оператор уже задавал — НЕ задавай их повторно НИ дословно, НИ по смыслу "
                      "(тот же вопрос другими словами — это тоже повтор, не годится). Задай новый вопрос или "
                      "копай в ответ собеседника его словами, или веди другим ходом:\n" +
                      "\n".join(f"{i + 1}. {q}" for i, q in enumerate(asked)))
    memory = _load_memory(chat_id)
    mem_block = _memory_block(memory)
    if mem_block:
        blocks.append(mem_block)
    prev_lines = [f"{i + 1}. {_clip(a, 400)}" for i, a in enumerate(avoid or [])]
    if avoid and regen is None:
        # перегенерация всех: прошлые варианты не повторять — другие подходы и формулировки
        blocks.append("=== ВАРИАНТЫ, КОТОРЫЕ НЕ ПОНРАВИЛИСЬ (перегенерация) ===\n" +
                      "Продажник не принял эти варианты. Дай ДРУГИЕ подходы и формулировки — не повторяй " +
                      "их смысл и тон, но сохраняй привязку к тексту диалога и к шагу next_step:\n" +
                      "\n".join(prev_lines))
    if regen is not None:
        # перегенерация одного варианта: новый только для позиции regen, остальные клиент сохранит
        blocks.append("=== ПЕРЕГЕНЕРАЦИЯ ОДНОГО ВАРИАНТА (позиция " + str(regen + 1) + ") ===\n" +
                      "Продажник не принял один вариант. Дай НОВЫЙ вариант для этой позиции (иной подход " +
                      "и формулировки, не повторяй указанный), остальные позиции могут совпадать с " +
                      "прошлыми — клиент заменит только эту позицию:\n" +
                      "\n".join(prev_lines))
    # корпус удачных фраз как образцы хода и стиля: скрыт по умолчанию (мало переписок — не с чего
    # брать); включается настройкой corpus_enabled=1, когда загружено больше переписок
    system = SYSTEM + (phrase_corpus.prompt_block() if _corpus_on() else "")
    user = "\n\n".join(blocks)
    raw = _analyze_two_pass(system, user) if _two_pass_enabled() \
        else _call_claude_structured(system, user, _LIVE_TOOL, max_tokens=3000)
    result = _remember(chat_id, memory, _normalize(raw))
    # готовые фразы корпуса (основной + запасной слои) — показать в панели как образцы хода;
    # при выключенном корпусе список пуст и панель скрывает блок корпуса
    if _corpus_on():
        try:
            items, extra = phrase_corpus.get()
            result["corpus"] = (list(items) + list(extra))[:CORPUS_LIMIT]
        except Exception:
            logger.exception("Корпус: не удалось получить фразы для панели — разбор без них")
            result["corpus"] = []
    else:
        result["corpus"] = []
    return result
