"""Сколько раз оператор писал за день — «кругами», а не отдельными сообщениями.

Круг — сообщения одной стороны подряд: его обрывает ответ другой стороны или смена
календарного дня. Три сообщения оператора подряд — один круг; оператор написал, собеседник
ответил, оператор написал ещё — два круга. Считаем по сохранённому тексту переписки
(«[ДД.ММ ЧЧ:ММ] Автор: текст»), поэтому работает и для уже загруженных переписок. В текстах,
сохранённых до пометки «[вложение без текста]», голосовых, фото и стикеров нет: такие дни
могут выглядеть днями без ответа — отчёт показывает, сколько сообщений в тексте не хватает.

В списке дней — все календарные дни от первого до последнего сообщения, в том числе те,
когда оператор не писал: «missed» — собеседник писал, оператор в этот день нет; «quiet» —
никто не писал.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Dict, List, Optional

from .empty_mark import is_empty_mark
from .transcript_msgs import parse_messages

_TS = re.compile(r"^(\d{1,2})\.(\d{1,2})\s+\d{1,2}:\d{2}$")
_TIMES = re.compile(r"×(\d+)\]")
MAX_SPAN_DAYS = 731   # больше двух лет — в тексте мусорные даты (цитата с меткой времени), по дням не считаем
_WD = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
GAP_MIN = 3   # столько дней тишины подряд и больше сворачиваем в одну ячейку


def _is_operator(author: str) -> bool:
    """Автор строки транскрипта — оператор (в том числе «Оператор (переслал(а) от «…»)»)."""
    a = (author or "").strip()
    return a == "Оператор" or a.startswith("Оператор (")


def _dates(stamps: List[tuple], ref: date) -> List[Optional[date]]:
    """Даты сообщений. В метке года нет: идём по порядку, месяц пошёл назад (декабрь → январь) —
    новый год. Последнее сообщение не позже ref (дня загрузки): иначе вся переписка — годом раньше."""
    offsets, off, prev_month = [], 0, None
    for _day, month in stamps:
        if prev_month is not None and month < prev_month:
            off += 1
        prev_month = month
        offsets.append(off)

    def build(last_year: int) -> List[Optional[date]]:
        out: List[Optional[date]] = []
        for (day, month), o in zip(stamps, offsets):
            try:
                out.append(date(last_year - off + o, month, day))
            except ValueError:      # 29.02 в невисокосном году и прочий мусор — сообщение без даты
                out.append(None)
        return out

    out = build(ref.year)
    known = [d for d in out if d]
    if known and known[-1] > ref:
        out = build(ref.year - 1)
    return out


def daily_rounds(transcript: Optional[str], ref: Optional[date] = None) -> Optional[Dict]:
    """Круги оператора и собеседника по дням или None, если в тексте нет меток времени.
    ref — день загрузки (или обновления текста): по нему восстанавливается год.

    days — по одному на календарный день: date, label («16.10»), wd («чт»), op / cl — круги,
    op_msgs / cl_msgs — сообщения, kind: ok (оператор писал) | missed (писал только
    собеседник) | quiet (никто). cells — те же дни для показа: тишина от GAP_MIN дней подряд
    свёрнута в {kind: gap, n, label}. Итоги: n_days, active, missed, quiet, rounds, avg, max,
    msgs (сколько сообщений учтено — для сверки с числом сообщений в файле).
    """
    stamps, sides, counts = [], [], []
    for ts, author, text in parse_messages(transcript or ""):
        m = _TS.match(ts.strip())
        if not m:
            continue
        stamps.append((int(m.group(1)), int(m.group(2))))
        sides.append(_is_operator(author))
        # «[вложение без текста ×3]» — три сообщения одной строкой
        times = _TIMES.search(text) if is_empty_mark(text) else None
        counts.append(int(times.group(1)) if times else 1)
    if not stamps:
        return None
    dates = _dates(stamps, ref or date.today())

    by_day: Dict[date, Dict] = {}
    prev = None   # (день, оператор ли) предыдущего сообщения — смена любого из двух начинает новый круг
    undated = 0   # L8: сообщения с мусорной датой — учитываем вmsgs и рвём круг
    for d, is_op, n in zip(dates, sides, counts):
        if d is None:
            undated += n
            prev = None            # следующая строка начнёт новый круг
            continue
        row = by_day.setdefault(d, {"op": 0, "cl": 0, "op_msgs": 0, "cl_msgs": 0})
        side = "op" if is_op else "cl"
        row[side + "_msgs"] += n
        if prev != (d, is_op):
            row[side] += 1
        prev = (d, is_op)
    if not by_day:
        return None

    first, last = min(by_day), max(by_day)
    if (last - first).days >= MAX_SPAN_DAYS:
        return None
    days = []
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        row = by_day.get(d) or {"op": 0, "cl": 0, "op_msgs": 0, "cl_msgs": 0}
        kind = "ok" if row["op"] else ("missed" if row["cl"] else "quiet")
        days.append({"date": d, "label": d.strftime("%d.%m"), "wd": _WD[d.weekday()], "kind": kind, **row})

    cells, run = [], []

    def flush():
        if len(run) >= GAP_MIN:
            cells.append({"kind": "gap", "n": len(run), "label": f"{run[0]['label']} – {run[-1]['label']}"})
        else:
            cells.extend(run)
        run.clear()

    for day in days:
        if day["kind"] == "quiet":
            run.append(day)
        else:
            flush()
            cells.append(day)
    flush()

    active = [d for d in days if d["op"]]
    rounds = sum(d["op"] for d in days)
    top = max(active, key=lambda d: d["op"]) if active else None
    return {
        "days": days, "cells": cells, "n_days": len(days),
        "active": len(active),
        "missed": sum(1 for d in days if d["kind"] == "missed"),
        "quiet": sum(1 for d in days if d["kind"] == "quiet"),
        "rounds": rounds,
        "avg": (rounds / len(active)) if active else None,
        "max": top["op"] if top else 0,
        "max_label": top["label"] if top else "",
        "msgs": sum(d["op_msgs"] + d["cl_msgs"] for d in days) + undated,
    }
