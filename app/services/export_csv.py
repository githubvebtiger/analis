"""Выгрузка таблиц в CSV для русского Excel.

utf-8-sig (BOM — иначе Excel открывает кириллицу кракозябрами), разделитель «;»,
десятичная запятая. Защита от CSV-инъекции: текст, начинающийся с = + - @ (а также
табуляции/возврата каретки), Excel принял бы за формулу — экранируем апострофом.
Числа пишем числами (отрицательное число — не формула).
"""
import csv
import io
from typing import Iterable, List, Sequence

from app.terms import human_terms

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def cell(v) -> str:
    """Значение ячейки: числа — с десятичной запятой, текст — с защитой от формул."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "да" if v else "нет"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        s = f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))
        return s.replace(".", ",")
    s = str(v)
    if s.startswith(_FORMULA_START):
        return "'" + s
    return s


def build_csv(headers: Sequence[str], rows: Iterable[Sequence]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    w.writerow([cell(h) for h in headers])
    for r in rows:
        w.writerow([cell(v) for v in r])
    return buf.getvalue().encode("utf-8-sig")


def content_disposition(filename_ascii: str) -> str:
    return f'attachment; filename="{filename_ascii}"'


# ── Готовые таблицы ──────────────────────────────────────────────────────────

STATS_HEADERS: List[str] = ["Клиент", "Оператор", "Этап", "Файл", "Дата загрузки", "Медиана ответа, сек",
                            "Мин, сек", "Макс, сек", "Ответов оператора", "Символов оператора",
                            "Символов клиента", "Коэффициент оп/кл", "Ответов позже 2 часов", "Время ответа — пометка"]


def stats_rows(per_analysis: list) -> list:
    from app.services.attention import STAGE_RU
    out = []
    for a in per_analysis:
        rp = a.get("reply") or {}
        mark = "все ответы позже 2 часов" if rp.get("all_late") else "мало данных" if rp.get("few") else ""
        if rp.get("late_approx"):
            mark = "; ".join(x for x in (mark, "поздних — приблизительно") if x)
        out.append([a.get("client_name") or "", a.get("operator_name") or "", STAGE_RU.get(a.get("stage"), ""),
                    a.get("filename") or "", _date(a.get("created_at")), a.get("median"), a.get("min"), a.get("max"),
                    a.get("n"), a.get("chars_op"), a.get("chars_cl"),
                    round(a["ratio"], 2) if isinstance(a.get("ratio"), (int, float)) else None,
                    rp.get("late_n") if rp.get("late_total") else None, mark])
    return out


ATTENTION_HEADERS: List[str] = ["Оператор", "Клиент", "Этап", "Что не так", "Причина", "Готовность клиента купить / шанс продолжения", "Оценка ИИ",
                                "Дата загрузки", "Ссылка"]


def attention_rows(items: list, base_url: str = "") -> list:
    out = []
    for it in items:
        out.append([it["operator_name"], it["client_name"], it["stage_label"],
                    "; ".join(i["title"] for i in it["issues"]),
                    human_terms(" | ".join(i["reason"] for i in it["issues"] if i.get("reason"))),
                    it.get("chance"), it.get("overall"), _date(it.get("created_at")),
                    f"{base_url}/analysis/{it['analysis_id']}#a{it['analysis_id']}"])
    return out


def _date(s) -> str:
    """ISO → «дд.мм.гггг чч:мм» (как в интерфейсе)."""
    s = str(s or "")
    if len(s) >= 16 and s[4] == "-":
        return f"{s[8:10]}.{s[5:7]}.{s[:4]} {s[11:16]}"
    if len(s) >= 10 and s[4] == "-":
        return f"{s[8:10]}.{s[5:7]}.{s[:4]}"
    return s
