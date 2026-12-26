"""Учёт расходов на ИИ: одна строка llm_usage на каждый HTTP-вызов API Anthropic.

Кто платит (разбор, сводка, вопрос…), по какой переписке и оператору — берётся
из контекста llm_context, чтобы не протаскивать id через все сигнатуры.
"""
from __future__ import annotations

import contextvars
import functools
import inspect
import logging
import uuid
from contextlib import contextmanager
from typing import Optional

logger = logging.getLogger("analis.llm_usage")

PURPOSES = ("analysis", "block3", "group", "qa", "compare", "conclusions", "outcome", "outcome_set",
            "seller_tag", "seller_check", "seller_note", "team_note", "other")
PURPOSE_RU = {
    "analysis": "Разбор переписки",
    "block3": "Блок 3 (качество ответов)",
    "group": "Сводка группы",
    "qa": "Вопросы к ИИ",
    "compare": "Сравнение переписок",
    "conclusions": "Выводы (блок 4)",
    "outcome": "Исход переписки",
    "outcome_set": "Разбор набора",
    "seller_tag": "База продажника: разметка",
    "seller_check": "База продажника: проверка",
    "seller_note": "База продажника: вывод",
    "team_note": "Команда: что тренировать",
    "other": "Прочее",
}

# Цены $ за 1 млн токенов. Источник: скилл claude-api (таблица «Current Models», кэш от
# 2026-10-06; shared/prompt-caching.md — запись в кэш 1.25× цены входа при TTL 5 минут,
# у нас cache_control без ttl = 5 минут), сверено 2026-11-03. Чтение кэша — по модели.
# 2026-12-19: чтение кэша Sonnet 5.5 — 0.10 (у Sonnet 5 остаётся 0.20), по скиллу claude-api.
# 2026-12-22: добавлен Opus 5.6, цены как у Opus 5.5 (скилл claude-api).
PRICES_PER_MTOK = {
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-sonnet-5":   {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.20},
    "claude-opus-5-6":   {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-opus-5-5":   {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00, "cache_write": 3.75, "cache_read": 0.30},
    "claude-haiku-4-5":  {"input": 1.00, "output": 5.00, "cache_write": 1.25, "cache_read": 0.10},
}

_ctx: contextvars.ContextVar[dict] = contextvars.ContextVar("analis_llm_ctx", default={})


@contextmanager
def llm_context(**kw):
    """Дополнить контекст учёта (purpose, analysis_id, operator_id, stage).

    None не затирает уже заданное: воркер ставит analysis_id, функция ИИ — purpose.
    Новый purpose = новый «прогон» (run_id): по нему считаем среднюю цену разбора,
    даже если внутри было несколько вызовов (повтор за баллами и т.п.).
    """
    cur = dict(_ctx.get())
    for k, v in kw.items():
        if v is not None:
            cur[k] = v
    if kw.get("purpose"):
        cur["run_id"] = uuid.uuid4().hex[:16]
    token = _ctx.set(cur)
    try:
        yield cur
    finally:
        _ctx.reset(token)


def llm_purpose(purpose: str):
    """Декоратор для функций ИИ: purpose + stage из аргумента stage, если он есть."""
    def deco(fn):
        sig = inspect.signature(fn)
        has_stage = "stage" in sig.parameters

        @functools.wraps(fn)
        def wrap(*args, **kwargs):
            stage = None
            if has_stage:
                try:
                    stage = sig.bind(*args, **kwargs).arguments.get("stage", sig.parameters["stage"].default)
                    stage = int(stage or 2)
                except (TypeError, ValueError):
                    stage = None
            with llm_context(purpose=purpose, stage=stage):
                return fn(*args, **kwargs)
        return wrap
    return deco


def _price(model: Optional[str]) -> Optional[dict]:
    m = (model or "").strip()
    if m in PRICES_PER_MTOK:
        return PRICES_PER_MTOK[m]
    # Снапшот с датой (claude-x-YYYYMMDD) — самый длинный подходящий префикс
    best = max((k for k in PRICES_PER_MTOK if m.startswith(k + "-")), key=len, default=None)
    return PRICES_PER_MTOK.get(best) if best else None


def cost_usd(model: Optional[str], input_tokens: int = 0, output_tokens: int = 0,
             cache_creation_tokens: int = 0, cache_read_tokens: int = 0) -> Optional[float]:
    """Цена вызова в $; None — модель без известной цены (в интерфейсе «—»)."""
    p = _price(model)
    if not p:
        return None
    return ((input_tokens or 0) * p["input"] + (output_tokens or 0) * p["output"]
            + (cache_creation_tokens or 0) * p["cache_write"] + (cache_read_tokens or 0) * p["cache_read"]) / 1_000_000


def _int(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def record_usage(model: Optional[str], usage: Optional[dict], ok: bool) -> None:
    """Записать один HTTP-вызов. Любой сбой учёта только в лог — разбор не роняем."""
    try:
        from app.db import add_llm_usage
        ctx = _ctx.get()
        u = usage if isinstance(usage, dict) else {}
        purpose = ctx.get("purpose") if ctx.get("purpose") in PURPOSES else "other"
        add_llm_usage(
            model=model or "", purpose=purpose,
            analysis_id=ctx.get("analysis_id"), operator_id=ctx.get("operator_id"), stage=ctx.get("stage"),
            input_tokens=_int(u.get("input_tokens")), output_tokens=_int(u.get("output_tokens")),
            cache_creation_tokens=_int(u.get("cache_creation_input_tokens")),
            cache_read_tokens=_int(u.get("cache_read_input_tokens")),
            ok=bool(ok), run_id=ctx.get("run_id"),
        )
    except Exception:
        logger.exception("не удалось записать расход ИИ")


# ---------- Отчёт для /admin/usage и оценка для перегенерации ----------

# Грубая цена одного прогона, пока в учёте мало данных (< MIN_RUNS прогонов).
# Прикидка для claude-sonnet-5-5: разбор ≈ 20 тыс. токенов входа + 6 тыс. выхода (с раздумьями),
# сводка ≈ 30 тыс. входа + 9 тыс. выхода
ROUGH_RUN_COST = {"analysis": 0.10, "group": 0.15}
MIN_RUNS = 3


def _tokens(r: dict) -> int:
    return sum(int(r.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens"))


def row_cost(r: dict) -> Optional[float]:
    return cost_usd(r.get("model"), r.get("input_tokens") or 0, r.get("output_tokens") or 0,
                    r.get("cache_creation_tokens") or 0, r.get("cache_read_tokens") or 0)


def _bucket() -> dict:
    return {"calls": 0, "errors": 0, "tokens": 0, "cost": 0.0, "priced": 0,
            "in_plain": 0, "in_write": 0, "in_read": 0}


def _add(b: dict, r: dict) -> None:
    b["calls"] += 1
    b["errors"] += 0 if r.get("ok") else 1
    b["tokens"] += _tokens(r)
    b["in_plain"] += int(r.get("input_tokens") or 0)
    b["in_write"] += int(r.get("cache_creation_tokens") or 0)
    b["in_read"] += int(r.get("cache_read_tokens") or 0)
    c = row_cost(r)
    if c is not None:
        b["cost"] += c
        b["priced"] += 1


def _finish(b: dict) -> dict:
    # Ни одного вызова с известной ценой — цену не показываем («—»), токены остаются
    b["cost"] = round(b["cost"], 4) if b["priced"] else None
    b["unpriced"] = b["calls"] - b["priced"]
    # Доля входных токенов, прочитанных из кэша: видно, где кэш пишется впустую
    total_in = b["in_plain"] + b["in_write"] + b["in_read"]
    b["cache_pct"] = round(b["in_read"] / total_in * 100) if total_in else None
    return b


def run_costs(rows: list) -> list:
    """Цена каждого прогона (run_id); строки без run_id — отдельными прогонами.

    Прогоны без единого успешного вызова (сеть, 5xx) не считаем: разбора не было,
    и их нули занижали бы среднюю цену."""
    runs: dict = {}
    good: set = set()
    for r in rows:
        key = r.get("run_id") or f"row{r.get('id')}"
        if r.get("ok"):
            good.add(key)
        cur = runs.setdefault(key, 0.0)
        c = row_cost(r)
        if c is None or cur is None:
            runs[key] = None
        else:
            runs[key] = cur + c
    return [v for k, v in runs.items() if v is not None and k in good]


def avg_run_cost(rows: list) -> tuple:
    """(средняя цена прогона или None, число прогонов с известной ценой)."""
    costs = run_costs(rows)
    return (sum(costs) / len(costs) if costs else None), len(costs)


def avg_cost_now(rows: list, model: Optional[str]) -> tuple:
    """Сколько прогон стоит на нынешней модели → (цена или None, сколько прогонов учтено, точно ли это).
    Среднее по всей истории занижало бы: большая её часть — прогоны прежних, более дешёвых моделей.
    На нынешней прогонов мало — берём последнюю модель, у которой их хватает, по ценам нынешней (приблизительно)."""
    if cost_usd(model) is None:
        return None, 0, False
    by: dict = {}
    for r in rows:
        by.setdefault(r.get("model") or "", []).append(r)
    order = sorted(by, key=lambda m: (m != model, -max(int(r.get("id") or 0) for r in by[m])))
    for m in order:
        avg, runs = avg_run_cost([{**r, "model": model} for r in by[m]])
        if avg is not None and runs >= MIN_RUNS:
            return avg, runs, m == model
    return None, 0, False


def usage_report(rows: list, now) -> dict:
    """rows — llm_usage c начала прошлого месяца (не позже now), с operator_name."""
    from datetime import timedelta
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prev_start = (month_start - timedelta(days=1)).replace(day=1)
    day30 = (now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
    ms, ps, d30 = month_start.isoformat(), prev_start.isoformat(), day30.isoformat()

    this_m, prev_m = _bucket(), _bucket()
    by_purpose: dict = {}
    by_operator: dict = {}
    by_day: dict = {}
    for r in rows:
        ts = r.get("created_at") or ""
        if ts >= ms:
            _add(this_m, r)
        elif ts >= ps:
            _add(prev_m, r)
        if ts >= d30:
            _add(by_purpose.setdefault(r.get("purpose") or "other", _bucket()), r)
            op_key = r.get("operator_id")
            ob = by_operator.setdefault(op_key, {**_bucket(), "name": r.get("operator_name")
                                                 or ("—" if op_key is None else f"#{op_key}")})
            _add(ob, r)
            _add(by_day.setdefault(ts[:10], _bucket()), r)

    days = []
    for i in range(30):
        d = (day30 + timedelta(days=i)).date().isoformat()
        days.append({"date": d, **_finish(by_day.get(d) or _bucket())})
    max_cost = max((d["cost"] or 0) for d in days) or 0
    for d in days:
        d["pct"] = round((d["cost"] or 0) / max_cost * 100) if max_cost else 0

    purposes = [{"purpose": p, "label": PURPOSE_RU.get(p, p), **_finish(b)} for p, b in by_purpose.items()]
    purposes.sort(key=lambda x: -(x["cost"] or 0))
    operators = [_finish(b) for b in by_operator.values()]
    operators.sort(key=lambda x: -(x["cost"] or 0))
    return {
        "this_month": _finish(this_m), "prev_month": _finish(prev_m),
        "month_label": month_start.strftime("%m.%Y"), "prev_label": prev_start.strftime("%m.%Y"),
        "by_purpose": purposes, "by_operator": operators, "days": list(reversed(days)),
    }
