"""Список /analyses: строка на загрузку (пакет batch_id), разбивка по месяцам, фильтры и сортировка.

Переписки сначала собираются в загрузки (group_uploads), фильтры (оператор, этап, период загрузки)
применяются уже к загрузкам, сортировка — внутри месяца (month_sections).
"""
import json
import re
from typing import Dict, List, Optional

SORTS = {"date": "по дате загрузки", "ai": "по средней оценке ИИ", "count": "по числу переписок"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)


def parse_params(op: str, stage: str, date_from: str, date_to: str, sort: str, ops: List[Dict]) -> Dict:
    """Безопасные значения фильтров из query-параметров. Оператор — только из доступных пользователю."""
    op = (op or "").strip()
    # isascii: «²» проходит str.isdigit(), но int() на нём падает
    op_q = int(op) if op.isascii() and op.isdigit() else None
    op_id = op_q if op_q is not None and any(o["id"] == op_q for o in ops) else None
    st = int(stage) if stage in ("1", "2") else None
    df = date_from if _DATE_RE.match(date_from or "") else ""
    dt = date_to if _DATE_RE.match(date_to or "") else ""
    if df and dt and df > dt:
        df, dt = dt, df
    return {"op": op_id, "stage": st, "date_from": df, "date_to": dt,
            "sort": sort if sort in SORTS else "date",
            "active": bool(op_id or st or df or dt)}


def filter_rows(rows: List[Dict], f: Dict) -> List[Dict]:
    out = []
    for a in rows:
        if f.get("op") and a.get("operator_id") != f["op"]:
            continue
        if f.get("stage") and int(a.get("stage") or 2) != f["stage"]:
            continue
        day = (a.get("created_at") or "")[:10]
        if f.get("date_from") and day < f["date_from"]:
            continue
        if f.get("date_to") and day > f["date_to"]:
            continue
        out.append(a)
    return out


def ai_overall(a: Dict) -> Optional[float]:
    """Общая оценка ИИ переписки (data.overall) из строки analyses или None.
    Лёгкая выборка db.get_upload_rows отдаёт её готовой в поле ai_overall."""
    if "ai_overall" in a:
        v = a["ai_overall"]
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    raw = a.get("llm_qualitative_json")
    if not raw:
        return None
    try:
        q = json.loads(raw)
        v = ((q or {}).get("data") or {}).get("overall") if q.get("md") else None
    except Exception:
        return None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


TITLE_MAX = 80


def clean_title(s) -> str:
    """Название загрузки от пользователя: одна строка, без лишних пробелов, не длиннее TITLE_MAX."""
    return re.sub(r"\s+", " ", str(s or "")).strip()[:TITLE_MAX].strip()


def upload_key(a: Dict) -> str:
    return a.get("batch_id") or f"solo{a.get('id')}"


def group_uploads(rows: List[Dict], titles: Optional[Dict[str, str]] = None,
                  curated: Optional[set] = None) -> List[Dict]:
    """Строки списка /analyses: одна на загрузку. rows — переписки, новые первыми.

    id — первая переписка загрузки (на ней откроется отчёт; по нему же удаляется вся загрузка);
    n — число переписок; created_at — когда загрузку создали, added_at — последняя дозагрузка в другой день; ai_avg — средний балл ИИ по готовым разборам (промежуточные
    переписки в него идут наравне с остальными)."""
    titles = titles or {}
    groups: Dict[str, Dict] = {}
    for a in rows:
        key = upload_key(a)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "key": key, "id": a.get("id"), "operator_id": a.get("operator_id"),
                "operator_name": a.get("operator_name") or "—", "stage": int(a.get("stage") or 2),
                "uploaded_by": a.get("uploaded_by"), "created_at": a.get("created_at") or "",
                "title": titles.get(key) or "", "curated": bool(curated) and key in curated,
                "n": 0, "clients": [], "files": [], "_ai": [],
                "_last": a.get("created_at") or "",
            }
        g["n"] += 1
        if a.get("id") is not None and (g["id"] is None or a["id"] < g["id"]):
            g["id"] = a["id"]
        if a.get("created_at") and (not g["created_at"] or a["created_at"] < g["created_at"]):
            g["created_at"] = a["created_at"]
        if (a.get("created_at") or "") > g["_last"]:
            g["_last"] = a["created_at"]
        if a.get("client_name") and a["client_name"] not in g["clients"]:
            g["clients"].append(a["client_name"])
        if a.get("original_filename"):
            g["files"].append(a["original_filename"])
        v = ai_overall(a)   # промежуточные переписки в балл загрузки идут наравне с остальными
        if v is not None:
            g["_ai"].append(v)
    out = list(groups.values())
    for g in out:
        xs = g.pop("_ai")
        last = g.pop("_last")
        # Дозагрузка в другой день: дата анализа — первая загрузка, отдельно — когда дополнен
        g["added_at"] = last if last[:10] != (g["created_at"] or "")[:10] else ""
        g["ai_avg"] = round(sum(xs) / len(xs), 1) if xs else None
        g["ai_n"] = len(xs)
    return out


def sort_groups(groups: List[Dict], sort: str) -> List[Dict]:
    """date — свежая загрузка выше; ai — высокий балл выше (без разборов — в конце); count — больше переписок выше."""
    if sort == "ai":
        return sorted(groups, key=lambda g: (g.get("ai_avg") is None, -(g.get("ai_avg") or 0)))
    if sort == "count":
        return sorted(groups, key=lambda g: -(g.get("n") or 0))
    return sorted(groups, key=lambda g: g.get("created_at") or "", reverse=True)


_MONTHS = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
           "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")
_YM_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$", re.ASCII)


def month_sections(groups: List[Dict], sort: str) -> List[Dict]:
    """Загрузки по месяцам загрузки: свежий месяц выше, внутри месяца — выбранная сортировка."""
    by: Dict[str, List[Dict]] = {}
    for g in groups:
        by.setdefault((g.get("created_at") or "")[:7], []).append(g)
    out = []
    for ym in sorted(by, reverse=True):
        m = _YM_RE.match(ym)
        items = sort_groups(by[ym], sort)
        out.append({"ym": ym, "label": f"{_MONTHS[int(m.group(2)) - 1]} {m.group(1)}" if m else "Без даты",
                    "items": items, "chats": sum(g.get("n") or 0 for g in items)})
    return out
