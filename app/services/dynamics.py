"""Динамика оператора: уровень группы и цифры этапа от сводки к сводке.

Источник — сохранённые сводки (llm_group_history + текущая llm_group_summaries).
Берём только то, что надёжно вынимается из текста сводки:
- уровень группы — строка «Общий уровень группы: X.X / 10» (parse_group_md);
- продажник: «Ф4 … дошли N из M, пройдена в K» (в старых сводках «достигнута в K») из
  раздела фаз, запасной вариант — столбцы таблицы оценок.
Средняя готовность клиента купить — из самих разборов загрузки (h["chance"], operator_dynamics):
в таблицу сводки ИИ её почти никогда не пишет. Нет её там — из таблицы, если «готовность X/10»
(в старых сводках «Шанс X/10») есть в каждой строке (иначе среднее по части диалогов вводит в заблуждение).
Баллы по критериям набивщика в сводке не числами, а текстом — их не рисуем.
"""
import re
from typing import Dict, List, Optional

from app.services.group_view import parse_group_md, _sections, _find


def _phase_line_re(k: int):
    """Строка фазы Фk в разделе «Фазы продажника» («**Ф4 · желание купить** — дошли …»)."""
    return re.compile(r"^\s*(?:[-*]\s+)?(?:#+\s*)?\**\s*Ф%d\b.*$" % int(k), re.M)


_F4_LINE_RE = _phase_line_re(4)
# «дошли 5 из 7», «дошли до Ф4 3», «дошли до неё: 4» — «Ф4» в середине не принимаем за число
_REACHED_RE = re.compile(r"дошл[иао]\s+(?:до\s+(?:Ф\s?\d\b)?[^\d\n]{0,20}?)?[:—–-]?\s*(\d+)", re.I)
# «пройдена в 2», «пройдена: 2», «пройдена ни в одном», «не пройдена ни разу»; в старых сводках — «достигнута»
_ACHIEVED_RE = re.compile(r"(?P<neg>\bне\s+)?(?:достигнут\w*|пройден[аоы]?\b)\s*(?:[:—–-]\s*)?(?:в\s+)?"
                          r"(?P<v>\d+|ни\s+в\s+одн\w*|ни\s+разу|нигде)?", re.I)
_NONE_REACHED_RE = re.compile(r"не\s+дош(?:ёл|ел|ли)\s+ни\s+один|никто\s+не\s+дош", re.I)
# «готовность 6/10» (этап 2, новые сводки), «шанс 6/10» — старые сводки и этап 1
_CHANCE_RE = re.compile(r"(?:шанс\w*|готовност\w*(?:\s+клиента)?(?:\s+купить)?)[:\s]+(\d+(?:[.,]\d+)?)\s*/\s*10", re.I)
# M7: отрицание в ячейке «Дошли до фазы» — «не дошла до Ф4», «не до Ф4», «ни до чего»
_NEG_REACH_RE = re.compile(r"(?:не|ни)\s+до(?:[шл]\w*)?\b", re.I)
_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _table(md: str) -> (List[str], List[List[str]]):
    """Таблица оценок сводки → (заголовок, строки). Промежуточные диалоги («(ещё идёт)»)
    идут в цифры группы наравне с остальными."""
    body = _find(_sections(md), "Таблица оценок")
    lines = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("|")]
    cells = lambda ln: [c.strip() for c in ln.strip("|").split("|")]
    rows = [cells(ln) for ln in lines]
    rows = [r for r in rows if not all(_SEP_CELL_RE.match(c) for c in r if c)]
    if not rows:
        return [], []
    return [h.lower() for h in rows[0]], rows[1:]


def _achieved_from_line(line: str) -> Optional[int]:
    a = _ACHIEVED_RE.search(line)
    if not a:
        return None
    v = a.group("v")
    if v and v.isdigit():
        return None if a.group("neg") else int(v)  # «не достигнута в 2» — непонятно, отдаём таблице
    return 0 if (v or a.group("neg")) else None


def _phase_from_table(md: str, k: int) -> (Optional[int], Optional[int]):
    """(дошли до Фk, достигнута Фk) по таблице оценок: «Дошли до фазы» не ниже Фk и ✅ в столбце Фk."""
    head, rows = _table(md)
    if not rows:
        return None, None
    i_reach = next((i for i, h in enumerate(head) if h.startswith("дошли")), None)
    i_ph = next((i for i, h in enumerate(head) if h == f"ф{k}"), None)

    def _got_to(cell: str) -> bool:
        # M7: «не дошла до Ф4» / «не до Ф4» — отрицание, фазу не считаем
        if _NEG_REACH_RE.search(cell):
            return False
        nums = [int(x) for x in re.findall(r"ф\s?(\d)", cell.lower())]
        return bool(nums) and max(nums) >= k

    reached = (sum(1 for r in rows if i_reach < len(r) and _got_to(r[i_reach]))
               if i_reach is not None else None)
    achieved = sum(1 for r in rows if i_ph < len(r) and "✅" in r[i_ph]) if i_ph is not None else None
    return reached, achieved


def _f4_from_table(md: str) -> (Optional[int], Optional[int]):
    return _phase_from_table(md, 4)


def _phase_counts(md: str, k: int) -> (Optional[int], Optional[int]):
    """(дошли до Фk, достигнута Фk) — из строки фазы в разделе фаз; чего там нет — из таблицы оценок."""
    reached = achieved = None
    m = _phase_line_re(k).search(_find(_sections(md), "Фазы продажника"))
    if m:
        line = m.group(0)
        r = _REACHED_RE.search(line)
        reached = int(r.group(1)) if r else (0 if _NONE_REACHED_RE.search(line) else None)
        achieved = _achieved_from_line(line)
        if reached == 0 and achieved is None:
            achieved = 0
    if reached is None or achieved is None:
        t_reached, t_achieved = _phase_from_table(md, k)
        reached = t_reached if reached is None else reached
        achieved = t_achieved if achieved is None else achieved
    return reached, achieved


_TOTAL_RE = re.compile(r"дошл[иао][^\n]*?\d+\s+из\s+(\d+)", re.I)


def _phase_total(md: str, k: int) -> Optional[int]:
    """M из строки фазы «дошли N из M» — по скольким диалогам сводка считала фазу; None — в строке его нет.
    Сводки, собранные до 24.11.2026, считали фазы только по завершённым диалогам, новые — по всем."""
    m = _phase_line_re(k).search(_find(_sections(md), "Фазы продажника"))
    # «из M» после «пройдена» / «достигнута» («пройдена в 1 из 2») — не про число диалогов группы
    t = _TOTAL_RE.search(re.split(r"достигнут|пройден[аоы]?\b", m.group(0), flags=re.I)[0]) if m else None
    return int(t.group(1)) if t else None


def _f4_counts(md: str) -> (Optional[int], Optional[int]):
    """(дошли до Ф4, достигнута Ф4) — из строки Ф4 раздела фаз; чего там нет — из таблицы оценок."""
    return _phase_counts(md, 4)


def _avg_chance(md: str) -> Optional[float]:
    _, rows = _table(md)
    vals = []
    for r in rows:
        m = next((m for m in map(_CHANCE_RE.search, r) if m), None)
        if not m:
            return None  # шанс есть не у всех — среднее не считаем
        vals.append(float(m.group(1).replace(",", ".")))
    return round(sum(vals) / len(vals), 1) if vals else None


def _label(ts: str) -> str:
    """ISO → «дд.мм ЧЧ:ММ» (в один день бывает несколько сводок)."""
    ts = ts or ""
    if len(ts) >= 16 and ts[4] == "-":
        return f"{ts[8:10]}.{ts[5:7]} {ts[11:16]}"
    return ts[:16]


def dynamics_points(history: List[Dict], current: Optional[Dict], stage: int) -> Dict:
    """Точки графика динамики по сводкам одной группы (оператор, этап, область).

    history — строки llm_group_history (content_md, n, created_at), любой порядок;
    current — строка llm_group_summaries или None. Текущая сводка обычно уже
    лежит в истории; старые сводки (до появления истории) — только в current.
    """
    items = [h for h in (history or []) if h.get("content_md")]
    if current and current.get("content_md") and not any(
            h.get("content_md") == current["content_md"] for h in items):
        items.append(current)
    seen, points = set(), []
    for h in sorted(items, key=lambda x: x.get("created_at") or ""):
        md = h["content_md"]
        if md in seen:
            continue
        seen.add(md)
        level = parse_group_md(md).get("level")
        if level is None:
            continue
        p = {"created_at": h.get("created_at"), "label": _label(h.get("created_at")),
             "n": h.get("n"), "level": level}
        if int(stage or 2) == 2:
            p["f4_reached"], p["f4_achieved"] = _f4_counts(md)
            p["chance"] = h["chance"] if h.get("chance") is not None else _avg_chance(md)
        points.append(p)
    n_chance = sum(1 for p in points if p.get("chance") is not None)
    has_chance = n_chance > 0
    return {
        "stage": int(stage or 2),
        "points": points,
        "enough": len(points) >= 2,
        "has_chance": has_chance,
        "has_f4": any(p.get("f4_reached") is not None for p in points),
        "chart": {
            "labels": [p["label"] for p in points],
            "level": [p["level"] for p in points],
            "n": [p["n"] for p in points],
            # Линия из одной точки ничего не показывает — шанс тогда только в таблице
            "chance": [p.get("chance") for p in points] if n_chance >= 2 else None,
        },
    }


def summary_metrics(md: str, stage: int) -> Dict:
    """Цифры одной сводки для «было → стало»: уровень; у продажника — Ф2/Ф3/Ф4 (дошли, достигнута) и средний шанс."""
    md = md or ""
    out = {"level": parse_group_md(md).get("level")}
    if int(stage or 2) == 2:
        out["phases"] = {f"f{k}": dict(zip(("reached", "achieved"), _phase_counts(md, k)), total=_phase_total(md, k))
                         for k in (2, 3, 4)}
        out["chance"] = _avg_chance(md)
    return out


def operator_dynamics(operator_id: int, stages=(1, 2), uploaded_by: Optional[int] = None) -> List[Dict]:
    """Блоки «Динамика» по этапам: точка — сводка одной загрузки, по времени загрузки.
    uploaded_by — только загрузки этого автора (None — всех). Сбой разбора сводок → [] (страницу не роняем).
    Страница оператора в админке (набивщик; продажник — если базы не видно) и страница базы продажника."""
    import logging
    try:
        from app.db import get_group_summaries_for_operator, get_operator_uploads, get_upload_chances
        from app.groups import scope_of
        out = []
        for stage in stages:
            uploads = get_operator_uploads(operator_id, stage, uploaded_by)
            if not uploads:
                continue
            sums = get_group_summaries_for_operator(operator_id, stage)
            chances = get_upload_chances(operator_id) if int(stage) == 2 else {}
            items = []
            for u in uploads:
                gs = sums.get(scope_of(u))
                if gs and gs.get("content_md"):
                    # Дата точки — когда загрузили переписки, а не когда пересобрали сводку
                    items.append({"content_md": gs["content_md"], "n": gs.get("n"), "created_at": u["at"],
                                  "chance": chances.get((u["batch_id"], u["uploaded_by"]))})
            d = dynamics_points(items, None, stage)
            if not d["points"]:
                continue
            d["label"] = "Набивщик" if stage == 1 else "Продажник"
            d["scope_note"] = "точка — загрузка"
            out.append(d)
        return out
    except Exception:
        logging.getLogger(__name__).exception("operator dynamics failed for operator %s", operator_id)
        return []
