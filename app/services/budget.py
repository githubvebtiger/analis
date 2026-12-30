"""Месячный бюджет на ИИ: лимит в долларах (app_settings) и расход текущего месяца (llm_usage).

Только предупреждаем — вызовы не блокируются. ≥ WARN_PCT — жёлтая плашка, ≥ 100% — красная
и строка в подтверждениях платных кнопок.
"""
import re
from datetime import datetime
from typing import Optional

from app import db
from app.services import llm_usage

SETTING_KEY = "ai_budget_month_usd"
WARN_PCT = 80
MAX_BUDGET = 1_000_000


def parse_amount(raw: str) -> Optional[float]:
    """«12,5» / «$12.50» / «1 000» → 12.5; «1,000» — тысячи, не запятая; пусто → None; мусор и ≤ 0 → ValueError."""
    s = str(raw or "").strip().replace("$", "").replace(" ", "").replace(" ", "")
    # «1,000» — запятая-тысячи: убираем, иначе «1,000» читается как 1.0 («1.000»).
    # Только когда ведущая группа — 1–3 цифры без ведущего нуля, а дальше группы ровно по 3:
    # у «0,004» ведущий ноль, значит запятая десятичная; у «12,5» группа не из трёх цифр.
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", s):
        s = s.replace(",", "")
    # Мелочь вида «0.001» / «0,004» до округления: после round(...) стала бы 0.0 и молча
    # сняла бы лимит — так что отбраковываем по сырой строке, до приведения запятой.
    m = re.fullmatch(r"0[.,](0+)(\d*)", s)
    if m and int(m.group(1) + m.group(2)) > 1:
        raise ValueError("budget out of range")
    s = s.replace(",", ".")
    if not s:
        return None
    v = round(float(s), 2)  # ValueError на мусоре
    # Диапазон — после округления: «0.001» стало бы 0 и тихо сняло бы лимит
    if not (0.01 <= v <= MAX_BUDGET):
        raise ValueError("budget out of range")
    return v


def get_budget() -> Optional[float]:
    raw = db.get_setting(SETTING_KEY)
    try:
        v = float(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return v if v and v > 0 else None


def set_budget(value: Optional[float]) -> None:
    db.set_setting(SETTING_KEY, None if value is None else f"{value:.2f}")


def month_spent(now: Optional[datetime] = None) -> float:
    """Расход с 1-го числа текущего месяца, $ (вызовы с неизвестной ценой — как 0)."""
    now = now or datetime.now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
    total = 0.0
    for r in db.get_llm_usage_rows(since=start):
        c = llm_usage.row_cost(r)
        if c:
            total += c
    return round(total, 4)


def status(now: Optional[datetime] = None) -> Optional[dict]:
    """None — бюджет не задан; иначе {limit, spent, pct, level: ''|'warn'|'over'}."""
    limit = get_budget()
    if not limit:
        return None
    spent = month_spent(now)
    pct = spent / limit * 100
    level = "over" if pct >= 100 else ("warn" if pct >= WARN_PCT else "")
    return {"limit": limit, "spent": spent, "pct": round(pct, 1), "bar": min(100, round(pct, 1)), "level": level}


def confirm_note(show_amounts: bool, st: Optional[dict] = None) -> str:
    """Строка для confirm платных кнопок при превышении бюджета; '' — не превышен или не задан.

    Суммы расходов — сведения главного админа (/admin/usage): остальным — без цифр."""
    st = st if st is not None else status()
    if not st or st["level"] != "over":
        return ""
    if show_amounts:
        return f"Бюджет месяца превышен: ${st['spent']:.2f} из ${st['limit']:.2f}."
    return "Бюджет месяца на ИИ превышен."
