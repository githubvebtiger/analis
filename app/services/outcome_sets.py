"""Наборы переписок продажника и их разбор ИИ: что помогает продать, что мешает, на какой фазе теряем,
какие неудачи не по вине оператора (спецификация: docs/superpowers/specs/2026-12-18-…-design.md).

Состав набора меняет только владелец (так в наборе нет переписок, которые он не откроет); главный админ
видит все наборы, может разобрать, переименовать, удалить. Исход каждой переписки — services/outcomes.py.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import os
import re
from typing import Dict, List, Optional

import httpx

from app import errors, jobs
from app.db import (LLM_STALE_MINUTES, SET_MAX, add_set_items, claim_set_report, fail_set_report, get_chat_transcript,
                    get_llm_qualitative, get_outcome_rows, get_set_reports, llm_has_result, save_set_report,
                    set_item_ids, set_items_by_set, text_stamp)
from app.services import outcomes as O
from app.services.chat_compare import _WHO, _norm
from app.services.llm_analysis import (RETRY_AFTER_MAX, LLMCallError, LLMConfigError, _api_key, _call_claude_structured,
                                       _norm_phases, _strip_leaks, answered_model)
from app.services.llm_usage import llm_context, llm_purpose
from app.services.qual_prompts import PHASE_GOALS, _COMMON_RULES_SELLER
from app.access import _can_access_analysis, _sees_all_reports

logger = logging.getLogger("analis.outcome_sets")


def can_view(user: dict, s: Optional[dict]) -> bool:
    return bool(s) and (_sees_all_reports(user) or (s.get("owner_id") is not None and s.get("owner_id") == user.get("id")))


def can_edit_items(user: dict, s: Optional[dict]) -> bool:
    return bool(s) and s.get("owner_id") is not None and s.get("owner_id") == user.get("id")


def _addable_row(user: dict, r: dict) -> bool:
    """Переписка продажника, которую пользователь может открыть (не-админ — только свои загрузки)."""
    return int(r.get("stage") or 2) == 2 and _can_access_analysis(user, r)


def add_chats(user: dict, s: dict, ids: List[int]) -> dict:
    """Добавить переписки в набор (только владелец). → {added, skipped, full}. Исход новых — в фоне."""
    uniq = list(dict.fromkeys(int(x) for x in ids))[:SET_MAX * 2]
    if not can_edit_items(user, s):
        return {"added": 0, "skipped": len(uniq), "full": False}
    rows = {r["id"]: r for r in get_outcome_rows(uniq)}
    ok = [i for i in uniq if i in rows and _addable_row(user, rows[i])]
    before = set(set_item_ids(s["id"]))
    added = add_set_items(s["id"], ok)
    new = [i for i in set_item_ids(s["id"]) if i not in before]
    if new:
        try:
            O.start_outcomes(new)
        except Exception:
            logger.exception("outcome_sets: исходы для набора %s не запущены", s["id"])
    return {"added": added, "skipped": len(uniq) - added,
            "full": len(before) + added >= SET_MAX and added < len([i for i in ok if i not in before])}


def set_rows(set_id: int) -> List[dict]:
    """Состав набора с эффективным исходом (поле e), в порядке добавления."""
    order = set_item_ids(set_id)
    by_id = {r["id"]: r for r in get_outcome_rows(order)}
    rows = [by_id[i] for i in order if i in by_id]
    for r in rows:
        r["e"] = O.effective(r)
    return rows


def with_counts(sets: List[dict]) -> List[dict]:
    """Для списка наборов: успешных / неуспешных / прочих (не ясно, не определён). «Устарел» в списке не
    считаем — для этого пришлось бы читать тексты всех наборов; пометка есть на странице набора."""
    comp = set_items_by_set([s["id"] for s in sets])
    all_ids = list(dict.fromkeys(i for v in comp.values() for i in v))
    by_id = {r["id"]: r for r in get_outcome_rows(all_ids)} if all_ids else {}
    for s in sets:
        es = [O.effective(by_id[i]) for i in comp.get(s["id"], []) if i in by_id]
        s["ok"], s["fail"] = sum(map(O.is_success, es)), sum(map(O.is_fail, es))
        s["other"] = len(es) - s["ok"] - s["fail"]
    return sets


PICKER_MAX = 300


def picker_rows(user: dict, set_id: int) -> List[dict]:
    """Переписки продажника, которых ещё нет в наборе, — для «Добавить переписки».
    Главный админ видит все, остальные — свои загрузки."""
    have = set(set_item_ids(set_id))
    rows = get_outcome_rows() if _sees_all_reports(user) else get_outcome_rows(uploaded_by=user.get("id"))
    rows = [r for r in rows if r["id"] not in have]
    return sorted(rows, key=lambda r: r["id"], reverse=True)[:PICKER_MAX]   # последние переписки




# ── Разбор набора ИИ: кто идёт в разбор, можно ли запускать, отпечаток ───────

RUN_MIN = 4            # столько переписок с исходом успех/неуспех нужно для разбора
# Общий объём текстов в одном разборе, знаков. Решение владельца: медиана переписки продажника ≈ 23 тыс.
# знаков, 20 переписок должны влезать. 800 тыс. знаков ≈ 250–300 тыс. токенов (контекст Opus 5.5 — 1 млн).
TEXT_MAX = 800_000

# Вызов ИИ для разбора набора. Ответ не потоковый: раздумья и JSON приходят одним куском в конце,
# поэтому таймаут чтения ≈ всё время ответа. Повторов по таймауту НЕТ (retry_unsent_only): ReadTimeout
# значит, что API уже работает над запросом и возьмёт за него плату — повтор оплатил бы разбор дважды.
# Повторяются только «запрос не ушёл» (ConnectError/ConnectTimeout) и коды 429/529/5xx, и только пока
# с первой попытки прошло не больше SET_RETRY_BUDGET.
SET_MAX_TOKENS = 24_000            # точный лимит ответа (exact_max_tokens); раздумья Opus тратят тот же лимит
SET_READ_TIMEOUT = 1200.0          # вход до ~300 тыс. токенов + раздумья на Opus
SET_CONNECT_TIMEOUT = 15.0
SET_WRITE_TIMEOUT = 60.0           # отправка тела запроса (до ~1 МБ текста)
SET_POOL_TIMEOUT = 15.0
SET_TIMEOUT = httpx.Timeout(SET_READ_TIMEOUT, connect=SET_CONNECT_TIMEOUT, write=SET_WRITE_TIMEOUT, pool=SET_POOL_TIMEOUT)
SET_RETRY_BUDGET = 300.0           # новую попытку начинаем, только если с первой прошло ≤ 5 минут
# Худший случай одного разбора: последняя попытка стартует не позже SET_RETRY_BUDGET + пауза перед повтором
# (≤ RETRY_AFTER_MAX) и длится до SET_CONNECT_TIMEOUT + SET_POOL_TIMEOUT + SET_WRITE_TIMEOUT + SET_READ_TIMEOUT:
# 300 + 60 + 15 + 15 + 60 + 1200 = 1650 с = 27,5 мин.
# Это ОБЯЗАНО быть меньше LLM_STALE_MINUTES (30 мин): иначе строку разбора сочтут зависшей, следующий клик
# перехватит её и запустит второй платный разбор. Меняете таймаут или бюджет — проверьте неравенство
# (его проверяет и тест test_set_call_fits_stale_window).
SET_WORST_CASE_SECONDS = (SET_RETRY_BUDGET + RETRY_AFTER_MAX + SET_CONNECT_TIMEOUT + SET_POOL_TIMEOUT
                          + SET_WRITE_TIMEOUT + SET_READ_TIMEOUT)
assert SET_WORST_CASE_SECONDS < LLM_STALE_MINUTES * 60, "разбор набора может пережить LLM_STALE_MINUTES"
# Если через ANTHROPIC_SET_MODEL задать модель не из llm_analysis._NO_FORCED_TOOL, путь отката по tool_choice
# (повторный запрос после 400) может выйти за это окно. Поэтому для разбора набора берите модели с JSON-выводом.
PHASES = (("f2", "Ф2 · доверие и цели"), ("f3", "Ф3 · возражения"), ("f4", "Ф4 · желание купить"))
# Подписи для страницы: фаза срыва и ответственность в «По каждой переписке»
PHASE_LABEL = {**dict(PHASES), "none": "—", "unknown": "не определить"}
BLAME_RU = {"operator": "оператор", "client": "собеседник", "both": "оба", "": "—"}
BLAMES = ("operator", "client", "both")


def set_model() -> str:
    """Модель разбора набора (Opus): ANTHROPIC_SET_MODEL, по умолчанию claude-opus-5-5."""
    return (os.environ.get("ANTHROPIC_SET_MODEL") or "").strip() or "claude-opus-5-5"


def included(rows: List[dict]) -> List[dict]:
    """Переписки, которые идут в разбор: есть текст и исход — успех или неуспех («пока не ясно»,
    не определён, ещё определяется — не идут)."""
    return [r for r in rows if (O.is_success(r["e"]) or O.is_fail(r["e"])) and r.get("has_text", 1)]


def _side(r: dict) -> dict:
    """Что ИИ читает по одной переписке: текст и готовый разбор (если есть)."""
    llm = get_llm_qualitative(r["id"])
    has = llm_has_result(llm)
    data = llm.get("data") if has else None
    return {"transcript": get_chat_transcript(r["id"]) or "",
            "client": r.get("client_name") or "Собеседник", "operator": r.get("operator_name") or "—",
            "interim": bool(r.get("interim")), "data": data if isinstance(data, dict) else None,
            "md": str(llm.get("md") or "") if has else "",
            "llm_at": str(llm.get("created_at") or "") if has else ""}


def _sides(rows: List[dict]) -> Dict[int, dict]:
    """Тексты и готовые разборы переписок, которые идут в разбор (их ≤ SET_MAX)."""
    return {r["id"]: _side(r) for r in included(rows)}


def run_problem(rows: List[dict], sides: Optional[dict] = None) -> str:
    """Почему разбор набора сейчас нельзя запустить — словами; пусто, если можно.
    sides не передан — объём текста не проверяется."""
    if any(r["e"]["state"] == "running" for r in rows):
        return errors.SET_RUN_OUTCOME_PENDING
    inc = included(rows)
    if len(inc) < RUN_MIN:
        return errors.SET_RUN_FEW.format(need=RUN_MIN, n=len(inc))
    if not any(O.is_success(r["e"]) for r in inc):
        return errors.SET_RUN_NO_SUCCESS
    if not any(O.is_fail(r["e"]) for r in inc):
        return errors.SET_RUN_NO_FAIL
    if sides is not None:
        total = sum(len((sides.get(r["id"]) or {}).get("transcript") or "") for r in inc)
        if total > TEXT_MAX:
            return errors.SET_RUN_TOO_LONG.format(now=-(-total // 1000), max=TEXT_MAX // 1000)
    return ""


def _blocker(rows: List[dict], sides: dict) -> str:
    """run_problem + нет ключа ИИ (как у сравнения). Пусто — можно запускать."""
    problem = run_problem(rows, sides)
    if problem:
        return problem
    try:
        _api_key()
    except LLMConfigError:
        return errors.SET_RUN_NO_KEY
    return ""


def src_key(rows: List[dict], sides: dict) -> str:
    """Отпечаток того, что читал ИИ (спецификация §4 «Устарел»): по каждой вошедшей переписке —
    id, эффективный исход, код причины и фраза, отметка текста, дата готового разбора."""
    parts = sorted("\x00".join([str(r["id"]), r["e"]["outcome"], r["e"]["reason_code"], r["e"]["reason"],
                                text_stamp(r), (sides.get(r["id"]) or {}).get("llm_at") or ""])
                   for r in included(rows))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def is_stale(set_id: int) -> bool:
    """Набор изменился после последнего готового разбора."""
    done = [r for r in get_set_reports(set_id) if r["status"] == "done"]
    if not done:
        return False
    rows = set_rows(set_id)
    return done[0].get("src_key") != src_key(rows, _sides(rows))


# ── Промпт и схема ───────────────────────────────────────────────────────────

_TASK = """\
Ты — опытный аналитик переписок продажника в VK/Telegram. Продажник («Оператор») нативно подводит
собеседника к собственному желанию купить инсайд. Тебе дают НАБОР переписок разных собеседников
(операторы могут быть разные) с уже известным исходом:
- успех — собеседник купил;
- неуспех — собеседник отказался или пропал.
Твоя задача — найти, чем успешные переписки отличаются от неуспешных: что в работе оператора
помогает продать, что мешает, на какой фазе разговор срывается и какие неудачи от оператора
не зависели. Ответ верни строго по схеме (JSON).

Ниже — правила, по которым оцениваются отдельные переписки продажника: что считать нормой, а что
ошибкой оператора, и цели фаз Ф2–Ф4. Пользуйся ими, чтобы судить о работе оператора. Поля ответа
из этих правил (баллы, suggested, missed_signals и т. п.) здесь не нужны: формат ответа описан
в конце, в блоке «КАК РАЗБИРАТЬ НАБОР».

{rules}

КАК РАЗБИРАТЬ НАБОР

Фазы в полях ответа называются так: f2 — Ф2 (доверие и цели), f3 — Ф3 (возражения),
f4 — Ф4 (желание купить).

Что тебе дают по каждой переписке
- Метку П1, П2, … — ссылайся на переписки ТОЛЬКО этими метками в полях chats, quote_chat и chat.
- Оператора, собеседника, исход и его причину. Исход проверен человеком — не спорь с ним,
  ищи, почему так вышло.
- Выдержку из готового разбора, если он есть: на какой фазе сорвался разговор и что там не так,
  итоги фаз, сильные и слабые стороны. Это уже проверенные выводы — опирайся на них и не
  противоречь им.
- Полный текст переписки.

per_chat — ровно одна строка на КАЖДУЮ переписку набора:
- phase_lost — на какой фазе сорвался неуспешный разговор: f2, f3 или f4. Если в выдержке
  из готового разбора фаза срыва указана — ставь её же. У успешных — none.
- reason — главная причина исхода одной короткой фразой.
- blame — чья ответственность за исход:
  operator — неуспех из-за работы оператора (давил, не разобрал сомнение, ответил мимо, торопил);
  client — оператор на исход не влиял: собеседник с первых слов настроен негативно или не
  подходит (нет денег, не верит в инсайды, грубит, пропал после пары реплик, хотя оператор всё
  делал верно);
  both — собеседник трудный, но и оператор заметно ошибся.
  У успешных ставь operator — сервер это поле у них не показывает.

helps — что помогает продать: приёмы оператора, которые есть минимум в ДВУХ успешных переписках.
hurts — что мешает: ошибки оператора, которые есть минимум в ДВУХ неуспешных переписках, где
  вина оператора (blame operator или both). Неудачи по вине собеседника в hurts не бери.
  Разовое, встреченное в одной переписке, не пиши ни в helps, ни в hurts. Ничего общего нет —
  пустой список, не добирай натяжками.
  В каждом пункте: text — суть приёма или ошибки одной-двумя фразами, обобщённо (не пересказ
  одной переписки); chats — метки всех переписок, где это есть; quote — короткая дословная
  цитата из одной из них без метки времени и без имени; quote_chat — метка этой переписки.
  Нет подходящей цитаты — quote и quote_chat пустые.

phases — для f2, f3 и f4 одна фраза: типичная причина, по которой неуспешные переписки срываются
  на этой фазе. На фазе никто не сорвался — пустая строка.

not_operator — неуспешные переписки, где blame = client: why — почему считаешь, что оператор
  не виноват; quotes — 1–3 дословные реплики собеседника, которые это показывают (без метки
  времени и без имени).

advice — 3–5 практичных советов операторам: do — что делать, dont — чего избегать. Каждый совет
  опирается на найденное выше (helps, hurts, фазы), без общих слов.

summary — два-три предложения о главном: чем успешные отличаются от неуспешных. Если неудачи
  в основном по вине собеседников или различий мало — так прямо и напиши, не придумывай ошибок.

Как писать
- Коротко и обычным языком, как для руководителя операторов.
- В текстах (summary, text, reason, why, phases, advice) меток П1, П2 не пиши: если нужно,
  называй собеседника по имени. Внутренние слова (номера стандартов, названия полей) не выноси.
- Цитаты — только дословно из текста указанной переписки. Не выдумывай реплик и не переноси
  цитату из другой переписки.
"""

_LABELS = {"type": "array", "items": {"type": "string"}}
_POINT = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "Суть приёма или ошибки одной-двумя фразами."},
        "chats": {**_LABELS, "description": "Метки переписок (П1, П2…), где это есть."},
        "quote": {"type": "string", "description": "Дословная цитата без метки времени или пустая строка."},
        "quote_chat": {"type": "string", "description": "Метка переписки с цитатой или пустая строка."},
    },
    "required": ["text", "chats", "quote", "quote_chat"],
}
SET_TOOL = {
    "name": "analyze_set",
    "description": "Разбор набора переписок продажника с разным исходом: что помогает, что мешает, где срываемся.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "helps": {"type": "array", "items": _POINT},
            "hurts": {"type": "array", "items": _POINT},
            "phases": {"type": "object", "properties": {k: {"type": "string"} for k, _ in PHASES},
                       "required": [k for k, _ in PHASES]},
            "not_operator": {"type": "array", "items": {
                "type": "object",
                "properties": {"chat": {"type": "string"}, "why": {"type": "string"}, "quotes": _LABELS},
                "required": ["chat", "why", "quotes"]}},
            "per_chat": {"type": "array", "items": {
                "type": "object",
                "properties": {"chat": {"type": "string"},
                               "phase_lost": {"type": "string", "enum": ["f2", "f3", "f4", "none"]},
                               "reason": {"type": "string"},
                               "blame": {"type": "string", "enum": list(BLAMES)}},
                "required": ["chat", "phase_lost", "reason", "blame"]}},
            "advice": {"type": "object", "properties": {"do": _LABELS, "dont": _LABELS}, "required": ["do", "dont"]},
        },
        "required": ["summary", "helps", "hurts", "phases", "not_operator", "per_chat", "advice"],
    },
}


def system_set() -> str:
    """Системный промпт: правила оценки продажника (как у разборов и сравнения) + задача набора."""
    return _TASK.format(rules=_COMMON_RULES_SELLER + PHASE_GOALS)


_STATUS_RU = {"achieved": "пройдена", "partial": "частично", "failed": "провал", "not_reached": "не дошли"}


def _norm_data_phases(side: Optional[dict]) -> Optional[dict]:
    """Фазы готового разбора в нынешнем виде (_norm_phases: в старых нет stuck / in_progress) или None."""
    data = copy.deepcopy((side or {}).get("data") or {})
    if not isinstance(data.get("phases"), (dict, str)):
        return None
    _norm_phases(data)
    ph = data.get("phases")
    return ph if isinstance(ph, dict) else None


MD_EXCERPT = 1200   # старый разбор без структурированных данных: столько знаков его текста


def _md_excerpt(md: str) -> str:
    """Начало текста старого разбора (по целым строкам), без лишних пустых строк."""
    out, n = [], 0
    for line in (ln.rstrip() for ln in md.splitlines()):
        if not line.strip():
            continue
        if n + len(line) > MD_EXCERPT:
            out.append("…")
            break
        out.append(line)
        n += len(line) + 1
    return "\n".join(out)


def _digest(side: dict, success: bool) -> str:
    """Выдержка из готового разбора для ИИ: фаза срыва (по единому правилу) и 1–2 провала этой фазы,
    итоги фаз, сильные и слабые стороны. Старый разбор только текстом — его начало."""
    data = side.get("data")
    if not data:
        md = (side.get("md") or "").strip()
        if md:
            return "Старый разбор, без разметки по фазам. Его начало:\n" + _md_excerpt(md)
        return "Готового разбора нет — суди по тексту."
    lines = []
    ph = _norm_data_phases(side)
    if ph:
        if not success:
            k = phase_lost(side, False, "")
            lines.append(f"Фаза срыва: {PHASE_LABEL[k]}.")
            fails = [str(x).strip() for x in (ph.get(k) or {}).get("fails") or [] if isinstance(x, str) and x.strip()][:2]
            if fails:
                lines.append("Что не так на этой фазе:\n" + "\n".join(f"- {x}" for x in fails))
        lines.append("Итоги фаз: " + "; ".join(f"{t} — {_STATUS_RU.get(ph[k]['status'], 'не дошли')}" for k, t in PHASES) + ".")
    for key, title in (("strengths", "Сильные стороны"), ("weaknesses", "Слабые стороны")):
        items = [str(x).strip() for x in (data.get(key) or []) if isinstance(x, str) and x.strip()][:5]
        if items:
            lines.append(f"{title}:\n" + "\n".join(f"- {x}" for x in items))
    return "\n".join(lines) or "В готовом разборе нет выводов по фазам и сторонам — суди по тексту."


def _block(label: str, r: dict, side: dict) -> str:
    e = r["e"]
    success = O.is_success(e)
    kind = "успех" if success else "неуспех"
    why = f", причина: {e['reason_label']}" if e.get("reason_label") else ""
    note = f" ({e['reason']})" if e.get("reason") else ""
    mark = "\nПереписка ещё шла — выгружена до финала." if side.get("interim") else ""
    return (f"=== {label}: оператор {side['operator']}, собеседник {side['client']}; "
            f"исход: {e['label'].lower()} — {kind}{why}{note} ==={mark}\n"
            f"--- выдержка из готового разбора {label} ---\n{_digest(side, success)}\n\n"
            f"--- текст {label} ---\n{side['transcript']}\n")


def build_user(labels: Dict[str, int], rows_by_id: Dict[int, dict], sides: Dict[int, dict]) -> str:
    n_ok = sum(1 for aid in labels.values() if O.is_success(rows_by_id[aid]["e"]))
    head = (f"Разбери набор из {len(labels)} переписок продажника: успешных {n_ok}, "
            f"неуспешных {len(labels) - n_ok}.\n\n")
    return head + "\n".join(_block(lbl, rows_by_id[aid], sides[aid]) for lbl, aid in labels.items())


# ── Проверка ответа ИИ и единые правила ─────────────────────────────────────

def phase_lost(side: Optional[dict], success: bool, ai_phase: str) -> str:
    """Фаза срыва по единому правилу (спецификация §4, с уточнением). У успешных — none. У неуспешной
    с готовым разбором с фазами: самая ранняя фаза со статусом «провал» → fN; иначе stuck (2/3/4) → fN;
    иначе reached → fN (в т. ч. «Ф4 в процессе»); иначе f2.
    Уточнение «сначала провал»: reached — самая дальняя НАЧАТАЯ фаза, а Ф4 «частично» по промпту разбора —
    норма («в процессе»), поэтому без него переписка с провалом Ф2 и начатой Ф4 считалась бы сорванной на Ф4.
    Готового разбора с фазами нет — фаза от ИИ; none или мусор у неуспешной → unknown."""
    if success:
        return "none"
    ph = _norm_data_phases(side)
    if ph is not None:
        for k, _ in PHASES:
            if (ph.get(k) or {}).get("status") == "failed":
                return k
        for k in ("stuck", "reached"):
            if ph.get(k) in (2, 3, 4):
                return f"f{ph[k]}"
        return "f2"
    return ai_phase if ai_phase in ("f2", "f3", "f4") else "unknown"


_LABEL_RE = re.compile(r"\bП\s?(\d{1,2})\b")
# Начало реплики в тексте переписки (llm_analysis.build_transcript): «[дд.мм чч:мм] Роль: текст»
_HEAD_RE = re.compile(r"^\[[^\]\n]{1,20}\]\s+([^:\n]{1,80}?):\s?")


def client_text(transcript: str) -> str:
    """Только реплики собеседника — для сверки его цитат. Реплика начинается строкой «[время] Роль: …»;
    строки без такого начала — продолжение предыдущей реплики. Роль «Оператор…» — оператор, прочие — собеседник."""
    out, who = [], None
    for line in str(transcript or "").splitlines():
        m = _HEAD_RE.match(line)
        if m:
            who = "operator" if m.group(1).strip().startswith("Оператор") else "client"
            line = line[m.end():]
        if who == "client":
            out.append(line)
    return "\n".join(out)


def _label_key(lbl) -> str:
    """«п 3», « П3 » → «П3»."""
    return re.sub(r"\s+", "", str(lbl or "")).upper()


def clean_result(raw: dict, labels: Dict[str, int], rows_by_id: Dict[int, dict], sides: Dict[int, dict]) -> dict:
    """Ответ ИИ → результат для показа и хранения. labels: «П1» → analysis_id; rows_by_id — вошедшие
    переписки в порядке меток. Метки не из набора отбрасываются и заменяются на analysis_id; вина, фазы,
    состав «помогает / мешает» — по единым правилам (спецификация §4), цитаты сверяются с текстом."""
    hay = {aid: f" {_norm(s.get('transcript'))} " for aid, s in sides.items()}
    # Реплики собеседника отдельно: цитаты «не по вине оператора» — его слова, не оператора.
    # Не удалось выделить (необычный формат текста) — сверяем со всем текстом.
    hay_client = {aid: f" {_norm(client_text(s.get('transcript')))} " for aid, s in sides.items()}
    hay_client = {aid: h if h.strip() else hay.get(aid, "") for aid, h in hay_client.items()}
    succ = [aid for aid, r in rows_by_id.items() if O.is_success(r["e"])]
    fail = [aid for aid, r in rows_by_id.items() if O.is_fail(r["e"])]
    names = {lbl: (sides.get(aid) or {}).get("client") or "Собеседник" for lbl, aid in labels.items()}

    def aid_of(lbl) -> Optional[int]:
        return labels.get(_label_key(lbl))

    def txt(v) -> str:
        """Свободный текст: метки П1… → «имя собеседника» (ИИ просили их не писать, но на всякий случай)."""
        s = str(v or "").strip()
        return _LABEL_RE.sub(lambda m: f"«{names[f'П{m.group(1)}']}»" if f"П{m.group(1)}" in names else m.group(0), s)

    def quote_of(q, aid: Optional[int], client_only: bool = False) -> str:
        """Цитата, если она дословно есть в тексте ЭТОЙ переписки (без учёта регистра, знаков, пробелов);
        client_only — только среди реплик собеседника."""
        q = _WHO.sub("", str(q or "").strip()).strip().strip("«»\"„“”").strip()
        name = str((sides.get(aid) or {}).get("client") or "")
        if name and q.lower().startswith(name.lower() + ":"):      # «Дима: …» — имя собеседника не цитата
            q = q[len(name) + 1:].strip().strip("«»\"„“”").strip()
        n = _norm(q)
        src = hay_client if client_only else hay
        return q if aid and len(n) >= 8 and f" {n} " in src.get(aid, "") else ""

    # Строка per_chat на переписку: первая из ответа
    per_raw: Dict[int, dict] = {}
    for x in raw.get("per_chat") or []:
        if isinstance(x, dict) and (aid := aid_of(x.get("chat"))) and aid not in per_raw:
            per_raw[aid] = x

    # Вина — только из per_chat.blame; у успешных её нет; нет строки или мусор — оператор
    blame: Dict[int, str] = {}
    for aid in fail:
        b = (per_raw.get(aid) or {}).get("blame")
        blame[aid] = b if b in BLAMES else "operator"
    client_fail = [aid for aid in fail if blame[aid] == "client"]
    op_fail = [aid for aid in fail if blame[aid] != "client"]     # operator и both

    def points(key: str, allowed: List[int]) -> List[dict]:
        """«Помогает» / «мешает»: в chats только переписки своей группы; меньше двух — пункт выбрасывается;
        цитата — только из переписки, оставшейся в chats."""
        out, seen = [], set()
        ok = set(allowed)
        for p in raw.get(key) or []:
            if len(out) >= 8:                 # 8 пунктов — после фильтра: отброшенные место не занимают
                break
            if not isinstance(p, dict):
                continue
            text = txt(p.get("text"))
            if not text or text.lower() in seen:
                continue
            chats = [a for a in dict.fromkeys(aid_of(c) for c in (p.get("chats") or [])) if a in ok]
            if len(chats) < 2:
                continue
            seen.add(text.lower())
            qa = aid_of(p.get("quote_chat"))
            quote = quote_of(p.get("quote"), qa) if qa in chats else ""
            who = ""
            if quote:      # цитата из реплик собеседника — он, иначе оператор
                who = "client" if quote_of(quote, qa, client_only=True) else "operator"
            out.append({"text": text, "chats": chats, "quote": quote, "quote_chat": qa if quote else None,
                        "quote_who": who, "of": len(allowed)})
        return out

    phase_of = {aid: phase_lost(sides.get(aid), aid in succ, str((per_raw.get(aid) or {}).get("phase_lost") or ""))
                for aid in rows_by_id}

    # «Не по вине оператора» — ровно переписки с blame = client; записи для прочих отбрасываются
    not_op_raw: Dict[int, dict] = {}
    for x in raw.get("not_operator") or []:
        if isinstance(x, dict) and (aid := aid_of(x.get("chat"))) and aid not in not_op_raw:
            not_op_raw[aid] = x
    not_operator = []
    for aid in client_fail:
        x = not_op_raw.get(aid) or {}
        quotes = []
        for q in (x.get("quotes") or [])[:3]:
            q = quote_of(q, aid, client_only=True)
            if q and q not in quotes:
                quotes.append(q)
        why = txt(x.get("why")) or txt((per_raw.get(aid) or {}).get("reason"))
        not_operator.append({"chat": aid, "why": why, "quotes": quotes})

    phases_raw = raw.get("phases") if isinstance(raw.get("phases"), dict) else {}
    phases = []
    for k, title in PHASES:
        lost = sum(1 for a in fail if phase_of[a] == k)
        phases.append({"key": k, "title": title, "lost": lost,
                       "client": sum(1 for a in client_fail if phase_of[a] == k),
                       "reason": txt(phases_raw.get(k)) if lost else ""})   # никто не сорвался — причины нет

    per_chat = [{"chat": aid, "outcome": r["e"]["label"], "success": aid in succ, "phase": phase_of[aid],
                 "reason": txt((per_raw.get(aid) or {}).get("reason")) or "—",
                 "blame": blame.get(aid, "")}                    # у успешных — "" (на странице «—»)
                for aid, r in rows_by_id.items()]

    adv = raw.get("advice") if isinstance(raw.get("advice"), dict) else {}

    def strs(xs) -> List[str]:
        return [t for t in (txt(x) for x in (xs if isinstance(xs, list) else [])[:5]) if t]

    return {
        "summary": txt(raw.get("summary")),
        "counts": {"success": len(succ), "fail": len(fail), "client": len(client_fail)},
        "helps": points("helps", succ), "hurts": points("hurts", op_fail),
        "phases": phases, "not_operator": not_operator, "per_chat": per_chat,
        "advice": {"do": strs(adv.get("do")), "dont": strs(adv.get("dont"))},
        "chats": {str(aid): {"client": (sides.get(aid) or {}).get("client") or r.get("client_name") or "Собеседник",
                             "operator": (sides.get(aid) or {}).get("operator") or r.get("operator_name") or "—",
                             "outcome": r["e"]["label"]}
                  for aid, r in rows_by_id.items()},
    }


# ── Запуск ───────────────────────────────────────────────────────────────────

@llm_purpose("outcome_set")
def analyze_set(rows: List[dict], sides: Dict[int, dict]) -> dict:
    """Один запрос к ИИ (модель set_model()): разобрать набор. → очищенный результат."""
    inc = [r for r in included(rows) if r["id"] in sides]
    by_id = {r["id"]: r for r in inc}
    labels = {f"П{i}": r["id"] for i, r in enumerate(inc, 1)}
    raw = _strip_leaks(_call_claude_structured(
        system_set(), build_user(labels, by_id, sides), SET_TOOL, max_tokens=SET_MAX_TOKENS, model=set_model(),
        exact_max_tokens=True, timeout=SET_TIMEOUT, retry_budget=SET_RETRY_BUDGET, retry_unsent_only=True))
    raw = raw if isinstance(raw, dict) else {}
    result = clean_result(raw, labels, by_id, sides)
    # Ни вывода, ни одной строки по перепискам набора — ответ сломан (per_chat в результате есть всегда)
    if not result["summary"] and not any(isinstance(x, dict) and _label_key(x.get("chat")) in labels
                                         for x in raw.get("per_chat") or []):
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return result


def attempt_error(why: str) -> str:
    """Текст неудачной попытки для страницы: единый errors.SET_RUN_FAILED, уточнение — только понятное
    человеку: ИИ отвечал слишком долго; ИИ отказался разбирать и тексты с просьбой к администратору
    (деньги, ключ, модель…) — как есть; ответ обрезан по лимиту (запрос уже оплачен) — убрать переписки."""
    if why in errors.ADMIN_AI_ERRORS:
        return why
    if why == errors.AI_TOO_LONG_ANSWER:
        return errors.SET_RUN_ANSWER_CUT
    if why == errors.AI_SLOW:
        return errors.SET_RUN_SLOW
    if why == errors.AI_REFUSED:
        return errors.SET_RUN_REFUSED.format(why=why)
    return errors.SET_RUN_FAILED


def run_report(report_id: int, set_id: int) -> None:
    """Фоновая задача: разобрать набор и сохранить в строку report_id (уже занята claim_set_report).
    Пишем строго по report_id: перехваченный запуск или удалённый набор не затираются (db.save_set_report)."""
    try:
        rows = set_rows(set_id)
        sides = _sides(rows)
        problem = run_problem(rows, sides)      # состав мог поменяться, пока задача ждала
        if problem:
            fail_set_report(report_id, problem)
            return
        with llm_context(stage=2):
            result = analyze_set(rows, sides)
        if not save_set_report(report_id, result, answered_model(set_model()), src_key(rows, sides)):
            logger.info("outcome set %s: report %s no longer ours — result dropped", set_id, report_id)
    except LLMConfigError:
        fail_set_report(report_id, errors.SET_RUN_NO_KEY)
    except LLMCallError as e:
        fail_set_report(report_id, attempt_error(str(e)))
    except Exception:
        logger.exception("outcome set %s: report %s failed", set_id, report_id)
        fail_set_report(report_id, errors.SET_RUN_FAILED)


def start_report(user: dict, s: Optional[dict]) -> dict:
    """«Разобрать набор» (владелец или главный админ). → {"report_id": int | None, "problem": str}:
    report_id — строка разбора, задача запущена (problem пусто); иначе problem — почему не запустили,
    словами: набор не найден, run_problem, нет ключа ИИ, разбор уже идёт (errors.SET_RUN_BUSY),
    задача не стартовала (захват снят — строка помечена errors.SET_RUN_NOT_STARTED)."""
    if not can_view(user, s):
        return {"report_id": None, "problem": errors.SET_NOT_FOUND}
    rows = set_rows(s["id"])
    problem = _blocker(rows, _sides(rows))
    if problem:
        return {"report_id": None, "problem": problem}
    rid = claim_set_report(s["id"], user.get("id"))
    if not rid:
        return {"report_id": None, "problem": errors.SET_RUN_BUSY}
    try:
        started = jobs.start(f"outcome-set-{s['id']}-{rid}", run_report, rid, s["id"])   # ключ уникален
    except Exception:
        logger.exception("outcome set %s: report job not started", s["id"])
        started = False
    if not started:
        fail_set_report(rid, errors.SET_RUN_NOT_STARTED)    # иначе «идёт» висело бы до LLM_STALE_MINUTES
        return {"report_id": None, "problem": errors.SET_RUN_NOT_STARTED}
    return {"report_id": rid, "problem": ""}


def fill_report_ctx(ctx: dict, user: dict, report_id: Optional[int] = None) -> None:
    """Разбор для страницы набора (ctx["s"] — набор, ctx["rows"] — set_rows; доступ уже проверен).
    report — последний готовый разбор (или прошлый из ЭТОГО набора по report_id, тогда viewing_old и не stale);
    latest_report — последний готовый; attempt — последняя попытка любого статуса (running / error / done);
    history — прошлые готовые (все done, кроме последнего); run_problem — почему нельзя запустить или None;
    stale — набор изменился после последнего готового разбора."""
    sid = ctx["s"]["id"]
    reps = get_set_reports(sid)
    done = [r for r in reps if r["status"] == "done" and isinstance(r.get("result"), dict)]
    latest = done[0] if done else None
    rows = ctx["rows"] if ctx.get("rows") is not None else set_rows(sid)
    sides = _sides(rows)
    ctx["attempt"] = reps[0] if reps else None
    ctx["history"] = done[1:]
    ctx["latest_report"] = latest
    ctx["run_problem"] = _blocker(rows, sides) or None
    ctx["report"], ctx["viewing_old"] = latest, False
    ctx["stale"] = bool(latest) and latest.get("src_key") != src_key(rows, sides)
    if report_id and latest and int(report_id) != latest["id"]:
        old = next((r for r in done if r["id"] == int(report_id)), None)
        if old:
            ctx["report"], ctx["stale"], ctx["viewing_old"] = old, False, True
    ctx["PHASE_LABEL"], ctx["BLAME_RU"] = PHASE_LABEL, BLAME_RU
    ctx["report_ready"] = True   # шаблон показывает блок разбора только при новом коде (шаблоны живые до рестарта)
