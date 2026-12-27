"""Сборка markdown-экспорта из актуальных metrics + llm data (не из устаревшего md)."""
from __future__ import annotations

import json
from typing import Callable, Optional

from app.formatting import fmt_dur
from src.reply_pool import pool


def _fmt_sec(sec) -> str:
    try:
        return "н/д" if sec is None else fmt_dur(float(sec))
    except (TypeError, ValueError):
        return "н/д"


def _metrics(raw) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except Exception:
            raw = {}
    m = raw if isinstance(raw, dict) else {}
    med = m.get("median")
    if med is None:
        med = m.get("median_response_seconds")
    mn = m.get("min")
    if mn is None:
        mn = m.get("min_response_seconds")
    mx = m.get("max")
    if mx is None:
        mx = m.get("max_response_seconds")
    n = m.get("n")
    if n is None:
        n = m.get("n_response")
    op = m.get("chars_op")
    if op is None:
        op = m.get("chars_operator")
    cl = m.get("chars_cl")
    if cl is None:
        cl = m.get("chars_client")
    try:
        op_n = int(op) if op is not None else 0
        cl_n = int(cl) if cl is not None else 0
    except (TypeError, ValueError):
        op_n, cl_n = 0, 0
    if cl_n > 0:
        ratio = f"{op_n / cl_n:.2f}"
    elif op_n > 0:
        ratio = "∞"
    else:
        ratio = "н/д"
    return {
        "median": med,
        "min": mn,
        "max": mx,
        "n": n,
        "chars_op": op_n,
        "chars_cl": cl_n,
        "ratio": ratio,
    }


def format_metrics_md(metrics_json, reply: Optional[dict] = None) -> str:
    """reply — сводка времени ответа переписки (src/reply_pool.pool): пометки «мало данных» и «позже 2 часов»."""
    m, rp = _metrics(metrics_json), reply or {}
    med = "все ответы позже 2 часов" if rp.get("all_late") else _fmt_sec(m["median"]) + (" (мало данных)" if rp.get("few") else "")
    lines = [
        f"- Медиана ответа: {med}",
        f"- Мин / макс: {_fmt_sec(m['min'])} / {_fmt_sec(m['max'])}",
        f"- Ответов: {m['n'] if m['n'] is not None else 'н/д'}",
        *([f"- Позже 2 часов: {'≈' if rp['late_approx'] else ''}{rp['late_n']} из {rp['late_total']}"] if rp.get("late_total") else []),
        f"- Символы оп/кл: {m['chars_op']} / {m['chars_cl']}",
        f"- Коэффициент оп/кл: {m['ratio']}",
    ]
    return "\n".join(lines)


def build_export_markdown(
    stage: int,
    rows: list,
    get_llm: Callable[[int], Optional[dict]],
    group_md: str = "",
    qual_md_from_llm=None,
    replies: Optional[dict] = None,
) -> str:
    """Собрать .md отчёт: метрики с экрана + разбор из data, не из старого md."""
    from .llm_analysis import qual_md_from_llm as _qual_default
    to_md = qual_md_from_llm or _qual_default
    parts = [f"# Отчёт Analis — {'набивщик' if stage == 1 else 'продажник'}", ""]
    for a in rows:
        name = a.get("client_name") or "Собеседник"
        parts.append(f"## {name}")
        parts.append(format_metrics_md(a.get("metrics_json") or "{}", pool([(replies or {}).get(a.get("id"))])))
        llm = get_llm(a.get("id")) if a.get("id") else None
        md = to_md(llm, name) if llm else ""
        if md:
            parts.append("")
            parts.append(md.strip())
        elif llm and llm.get("status") == "error":
            parts.append("")
            parts.append(f"_Разбор не получился: {llm.get('error') or 'причина не записана'}_")
        parts.append("")
    if group_md:
        parts.append("---")
        parts.append(group_md.strip())
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"
