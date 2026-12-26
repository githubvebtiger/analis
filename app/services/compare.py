"""«Было → стало» по двум сводкам: уровень группы, фазы, шанс (compare_summaries).

На странице отчёта таблицы сейчас нет — с 2026-11-24 там только сноска со ссылкой на прошлую загрузку
(report_view._prev_upload); расчёт оставлен на случай, если сравнение вернётся в другом виде.

Обе стороны считаем одинаково — из текста сводок (dynamics.summary_metrics), чтобы «было» и «стало»
не расходились по методике. compare_with_previous — вариант внутри одной группы: прошлая
сводка — последняя из истории по другому числу диалогов.
"""
from typing import Dict, List, Optional

from app.services.dynamics import summary_metrics

PHASE_LABELS = {"f2": "Ф2 · доверие и цели", "f3": "Ф3 · возражения", "f4": "Ф4 · желание купить"}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _trend(was: Optional[float], now: Optional[float], eps: float = 1e-9) -> str:
    if not (_num(was) and _num(now)):
        return ""
    if now > was + eps:
        return "up"
    if now < was - eps:
        return "down"
    return "same"


def _phase_n(ph: Dict, n) -> Optional[int]:
    """Знаменатель доли фазы: «из M» из строки фазы, если он правдоподобен (достигнута ≤ M ≤ диалогов в сводке), иначе n."""
    t, got = ph.get("total"), ph.get("achieved")
    if _num(t) and _num(got) and got <= t and (not _num(n) or t <= n):
        return t
    return n


def previous_summary(history: List[Dict], current: Dict) -> Optional[Dict]:
    """Прошлая сводка для сравнения: самая свежая из истории, отличная от текущей по тексту
    и по числу диалогов, не новее текущей. history — строки llm_group_history (любой порядок)."""
    if not current or not current.get("content_md"):
        return None
    cur_at = current.get("created_at") or ""
    cur_n = current.get("n")
    cands = [h for h in history or []
             if h.get("content_md") and h["content_md"] != current["content_md"]
             and h.get("n") != cur_n and (not cur_at or (h.get("created_at") or "") <= cur_at)]
    cands.sort(key=lambda h: h.get("created_at") or "", reverse=True)
    for h in cands:
        if summary_metrics(h["content_md"], 1).get("level") is not None:
            return h
    return None


def compare_with_previous(history: List[Dict], current: Optional[Dict], stage: int) -> Optional[Dict]:
    """Строки «было → стало» для блока «Итог» или None, если прошлой сводки нет.

    Каждая строка: label, was, now (строки для показа), trend up/down/same/"" (по доле
    для фаз, по значению — для уровня и шанса), delta (подпись изменения)."""
    return compare_summaries(previous_summary(history, current), current, stage)


def compare_summaries(prev: Optional[Dict], current: Optional[Dict], stage: int) -> Optional[Dict]:
    """«Было → стало» для двух сводок (content_md, n, created_at): прошлая загрузка и текущая."""
    if not prev or not prev.get("content_md") or not current or not current.get("content_md"):
        return None
    stage = int(stage or 2)
    a = summary_metrics(prev["content_md"], stage)
    b = summary_metrics(current["content_md"], stage)
    rows = []
    if _num(a.get("level")) and _num(b.get("level")):
        d = round(b["level"] - a["level"], 1)
        rows.append({"key": "level", "label": "Уровень группы", "was": f"{a['level']:.1f}", "now": f"{b['level']:.1f}",
                     "trend": _trend(a["level"], b["level"]), "delta": f"{d:+.1f}" if d else "0"})
    if stage == 2:
        for k in ("f2", "f3", "f4"):
            pa, pb = (a.get("phases") or {}).get(k) or {}, (b.get("phases") or {}).get(k) or {}
            # Доля фазы — от «из M» в строке фазы самой сводки (старые сводки считали фазы только по
            # завершённым диалогам); M в строке нет — от всех диалогов сводки, промежуточные тоже в счёте
            n_was, n_now = _phase_n(pa, prev.get("n")), _phase_n(pb, current.get("n"))
            if not (_num(pa.get("achieved")) and _num(pb.get("achieved")) and n_was and n_now):
                continue
            share_a, share_b = pa["achieved"] / n_was, pb["achieved"] / n_now
            rows.append({"key": k, "label": f"{PHASE_LABELS[k]} — пройдена",
                         "was": f"{pa['achieved']} из {n_was}", "now": f"{pb['achieved']} из {n_now}",
                         "trend": _trend(round(share_a, 4), round(share_b, 4)),
                         "delta": f"{round((share_b - share_a) * 100):+d} п.п." if round(share_a, 4) != round(share_b, 4) else "0"})
        if _num(a.get("chance")) and _num(b.get("chance")):
            d = round(b["chance"] - a["chance"], 1)
            rows.append({"key": "chance", "label": "Средняя готовность клиента купить", "was": f"{a['chance']:.1f}", "now": f"{b['chance']:.1f}",
                         "trend": _trend(a["chance"], b["chance"]), "delta": f"{d:+.1f}" if d else "0"})
    if not rows:
        return None
    return {"prev_at": prev.get("created_at"), "prev_n": prev.get("n"), "cur_n": current.get("n"), "rows": rows}
