"""Напоминания о себе: как часто продажник пишет, когда ему не отвечают.

Напоминание — сообщение оператора, перед которым последним было тоже его сообщение, отправленное
не меньше чем за GAP_MIN_MINUTES. Сообщения оператора с разрывом меньше часа — один заход.
Серия — напоминания подряд без ответа собеседника; ответ собеседника её обнуляет.
Норма (решение владельца от 2026-12-25): первое напоминание серии — не раньше чем через сутки после
сообщения без ответа (FIRST_MIN), каждое следующее — не раньше чем через 2 дня после прошлого напоминания (NEXT_MIN), даже если
сразу за ним оператор дописал ещё (gap_min — разрыв от последнего сообщения, он может быть меньше).
Считаем ровно по часам, не по календарным дням.
Ошибка — EARLY_ERR и больше ранних напоминаний подряд внутри одной серии; одно раннее — не ошибка.
Считаем по сохранённому тексту («[ДД.ММ ЧЧ:ММ] Автор: текст») — работает и для старых переписок.
Строка «[вложение без текста ×N]» — одно сообщение: вложения за раз склеены в одну строку
с временем первого. Год — как в daily_rounds: по порядку месяцев и дню загрузки.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from itertools import groupby
from statistics import median
from typing import Dict, List, Optional

from .daily_rounds import MAX_SPAN_DAYS, _dates, _is_operator
from .empty_mark import is_empty_mark
from .transcript_msgs import parse_messages

_TS = re.compile(r"^(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})$")
GAP_MIN_MINUTES = 60      # разрыв от прошлого сообщения оператора, с которого сообщение — напоминание
FIRST_MIN = 24 * 60       # норма для первого напоминания серии, минут
NEXT_MIN = 48 * 60        # норма для второго и дальше
EARLY_ERR = 2             # столько ранних напоминаний подряд — ошибка
# Метка пропуска середины длинной переписки (app/services/llm_analysis.py): parse_messages клеит её
# к тексту предыдущего сообщения; через пропуск цепочку напоминаний не тянем
CUT_MARK = "[...середина переписки опущена"
TEXT_LEN = 80             # сколько символов текста напоминания показываем
# (верхняя граница медианы разрыва в минутах, код, подпись); больше последней — «реже»
FREQ = ((12 * 60, "many_per_day", "несколько раз в день"),
        (36 * 60, "daily", "раз в день"),
        (NEXT_MIN, "day_and_half", "раз в полтора дня"),
        (84 * 60, "every_2_3", "раз в 2–3 дня"))
RARE = ("rare", "реже")
ERR_LABEL = "Напоминал слишком рано несколько раз подряд"


def _gap_label(minutes: int) -> str:
    d, h = minutes // 1440, (minutes % 1440) // 60
    if d:
        return f"{d} д {h} ч" if h else f"{d} д"
    return f"{h} ч"


def _short(text: str) -> str:
    t = " ".join((text or "").split())
    if not t or is_empty_mark(t):
        return "вложение"
    return t if len(t) <= TEXT_LEN else t[:TEXT_LEN].rstrip() + "…"


def _freq(items: List[Dict]) -> tuple:
    if not items:
        return "", ""
    m = median(i["gap_min"] for i in items)
    for top, code, label in FREQ:
        if m < top:
            return code, label
    return RARE


def reminders(transcript: Optional[str], ref: Optional[date] = None) -> Optional[Dict]:
    """None — в тексте нет меток времени (или даты мусорные). Иначе:
    {items: [{at, label: '16.10 14:05', gap_min, gap_label: '1 д 3 ч', text, streak_pos, early}],
     n, freq: many_per_day|daily|day_and_half|every_2_3|rare|'', freq_label,
     errors: [{code: 'too_early', label, when: ['16.10 14:05', ...], when_text: '16.10: 14:05, 18:00; 17.10: 09:00'}], max_streak}"""
    raw = []
    for ts, author, text in parse_messages(transcript or ""):
        m = _TS.match(ts.strip())
        if m:
            raw.append(((int(m.group(1)), int(m.group(2))), int(m.group(3)), int(m.group(4)),
                        _is_operator(author), text))
    if not raw:
        return None
    dates = _dates([x[0] for x in raw], ref or date.today())
    seq = []
    for (_, hh, mm, is_op, text), d in zip(raw, dates):
        if d is None:
            continue
        try:
            seq.append((datetime(d.year, d.month, d.day, hh, mm), is_op, text))
        except ValueError:          # 25:70 и прочий мусор — сообщение без времени
            continue
    if not seq:
        return None
    days = [at.date() for at, _, _ in seq]
    if (max(days) - min(days)).days >= MAX_SPAN_DAYS:
        return None

    items: List[Dict] = []
    streaks: List[List[Dict]] = []
    prev_at, prev_op, streak = None, None, 0
    for at, is_op, text in seq:
        if not is_op:
            prev_at, prev_op, streak = at, False, 0
            if CUT_MARK in text:
                prev_at, prev_op = None, None
            continue
        if prev_op and prev_at is not None:
            gap = int((at - prev_at).total_seconds() // 60)
            if gap >= GAP_MIN_MINUTES:
                streak += 1
                early = gap < FIRST_MIN if streak == 1 else at - streaks[-1][-1]["at"] < timedelta(minutes=NEXT_MIN)
                it = {"at": at, "label": at.strftime("%d.%m %H:%M"), "gap_min": gap,
                      "gap_label": _gap_label(gap), "text": _short(text), "streak_pos": streak,
                      "early": early}
                items.append(it)
                if streak == 1:
                    streaks.append([])
                streaks[-1].append(it)
        prev_at, prev_op = at, True
        if CUT_MARK in text:       # после пропуска — как с чистого листа
            prev_at, prev_op, streak = None, None, 0

    def when_text(its: List[Dict]) -> str:
        days: Dict[date, List[str]] = {}
        for it in its:
            days.setdefault(it["at"].date(), []).append(it)
        return "; ".join(f"{g[0]['at'].strftime('%d.%m')}: " + ", ".join(i["at"].strftime("%H:%M") for i in g)
                         for g in days.values())

    bad: List[Dict] = []
    for s in streaks:
        for early, run in groupby(s, key=lambda i: i["early"]):
            run = list(run)
            if early and len(run) >= EARLY_ERR:
                bad += run
    errors = [{"code": "too_early", "label": ERR_LABEL,
               "when": [it["label"] for it in bad], "when_text": when_text(bad)}] if bad else []
    code, label = _freq(items)
    return {"items": items, "n": len(items), "freq": code, "freq_label": label, "errors": errors,
            "max_streak": max((len(s) for s in streaks), default=0)}
