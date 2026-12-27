"""Время ответа по нескольким перепискам сразу: медиана по ВСЕМ ответам, а не медиана медиан.
Иначе переписка с одним ответом весит столько же, сколько переписка с тридцатью.
Времена ответов берём из сохранённого текста (src/late_replies.reply_waits). Если текст неполный и в нём не больше
половины ответов файла — сохранённая медиана переписки с весом по числу её ответов. Когда ответов в тексте больше
половины, берём их: блок из 40 одинаковых чисел перетянул бы на себя медиану всего оператора."""
from __future__ import annotations

import statistics
from datetime import date
from typing import Dict, Iterable, Optional

from .late_replies import late_replies, reply_waits

FEW = 5         # меньше стольких ответов — «мало данных»


def chat_replies(transcript: Optional[str], ref: Optional[date] = None, n: Optional[int] = None,
                 median: Optional[float] = None) -> Dict:
    """Ответы одной переписки: {times, n, median, late}. n и median — посчитанные по файлу при загрузке."""
    waits = reply_waits(transcript, ref) if transcript else None
    if n is None:                               # старая строка без числа ответов: столько, сколько в тексте
        n = len(waits[0]) if waits else 0
    n = int(n) or (1 if median is not None else 0)
    # Больше, чем в файле, бывает, когда порог сессии поменяли после загрузки: тогда верим сохранённому
    if waits and n / 2 < len(waits[0]) <= n:
        times = waits[0]
    else:
        times = [] if median is None else [float(median)] * n
    return {"times": times, "n": n, "median": median,
            "late": late_replies(transcript, ref, n) if transcript else None}


def pool(chats: Iterable[Optional[Dict]]) -> Dict:
    """Сводка по перепискам для показа:
    median (сек) и n — по ответам в пределах 2 часов; total — всех ответов; late_n из late_total — ответы позже 2 часов, late_pct — их доля
    (late_approx — приблизительно); few — ответов меньше FEW; all_late — все ответы позже 2 часов, медианы нет."""
    chats = [c for c in chats if c]
    withn = [c for c in chats if c["times"]]
    if len(withn) == 1 and withn[0]["median"] is not None:
        median = withn[0]["median"]             # ровно то же число, что у самой переписки
    else:
        times = [t for c in withn for t in c["times"]]
        median = statistics.median(times) if times else None
    n = sum(c["n"] for c in chats)
    late = [c["late"] for c in chats if c["late"]]
    late_n, late_total = sum(x["n"] for x in late), sum(x["total"] for x in late)
    pct = round(late_n * 100 / late_total) if late_total else None
    if 0 < late_n < late_total:                 # 0 % и 100 % — только когда это правда так
        pct = min(99, max(1, pct))
    total = sum(c["late"]["total"] if c["late"] else c["n"] for c in chats)
    return {"median": median, "n": n, "total": total, "late_n": late_n, "late_total": late_total,
            "late_pct": pct,
            "late_approx": any(x["approx"] for x in late),
            "few": 0 < n < FEW, "all_late": n == 0 and late_n > 0}
