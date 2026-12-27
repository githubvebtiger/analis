"""Мелкие хелперы вывода, общие для веб-слоя (app/web.py) и сервисов (report_view).

Лежат отдельно, чтобы сервисы не импортировали app.web.
"""
from __future__ import annotations

import re

from app.sanitize import render_md_safe
from app.services.llm_analysis import _model as _llm_model


def _render_md(md: str) -> str:
    return render_md_safe(md)


_PHASE_TAG_RE = re.compile(r"(?<![\w-])Ф([234])(?![\w-])")


_CHAT_QUOTE_RE = re.compile(r"«([^«»]{1,400})»")


def _phase_tags(html: str) -> str:
    """«Ф3» в тексте сводки — меткой, чтобы фазы было видно взглядом; цитаты «…» в тексте ИИ —
    выделением, чтобы слова из переписки не сливались с пояснением. Только в тексте, не в атрибутах."""
    def text_node(m):
        t = _CHAT_QUOTE_RE.sub(r'<span class="cq">«\1»</span>', m.group(1))
        return ">" + _PHASE_TAG_RE.sub(r'<span class="ph-tag">Ф\1</span>', t) + "<"
    return re.sub(r">([^<]+)<", text_node, ">" + html + "<")[1:-1]


def _model_name() -> str:
    return _llm_model()


def _is_admin(user: dict) -> bool:
    return bool(user) and user.get("role") == "admin"


def fmt_dur(sec) -> str:
    """Время ответа словами — ровно как макрос dur в templates/_macros.html: «6 мин», «1 ч 5 мин»."""
    if isinstance(sec, bool) or not isinstance(sec, (int, float)):
        return "—"
    m = int(round(sec / 60))
    return f"{m // 60} ч {m % 60} мин" if m >= 60 else f"{m} мин"


def fmt_dt(s) -> str:
    """Единый формат даты-времени в интерфейсе: ISO → «30.10.2026 14:48» (только дата → «30.10.2026»).
    Пусто → «—»; нераспознанное отдаём как есть."""
    s = str(s or "").strip()
    if not s:
        return "—"
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?", s)
    if not m:
        return s
    y, mo, d, hh, mm = m.groups()
    return f"{d}.{mo}.{y} {hh}:{mm}" if hh else f"{d}.{mo}.{y}"
