"""Выдержка анализа в PDF — коротко для сейлов: сводка группы без длинного разбора."""
from __future__ import annotations

import io
import re
from html import escape
from pathlib import Path
from typing import List, Optional

from app.sanitize import render_md_safe

FONT_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "font_cache"

# Разделы сводки группы, которые идут в выдержку (по началу заголовка)
DIGEST_SECTIONS = ("Таблица оценок", "Фазы продажника", "Сильные стороны", "Слабые стороны", "Общий вердикт")

_CSS = """
@font-face { font-family: N; src: url(NotoSans-Regular.ttf); }
@font-face { font-family: N; font-weight: bold; src: url(NotoSans-Bold.ttf); }
body { font-family: N; font-size: 10pt; line-height: 1.4; color: #1e293b; }
h1 { font-size: 18pt; margin: 0 0 2pt 0; }
h2 { font-size: 13pt; margin: 14pt 0 4pt 0; color: #3730a3; }
h3 { font-size: 11pt; margin: 10pt 0 3pt 0; }
p { margin: 0 0 5pt 0; }
ul, ol { margin: 0 0 5pt 0; }
li { margin: 0 0 2pt 0; }
table { border-collapse: collapse; margin: 4pt 0 6pt 0; }
th, td { border: 1px solid #cbd5e1; padding: 3pt 4pt; font-size: 9pt; vertical-align: top; }
th { background-color: #f1f5f9; font-weight: bold; }
.meta { color: #64748b; font-size: 9pt; margin-bottom: 8pt; }
.qa-q { font-weight: bold; margin-top: 10pt; background-color: #f1f5f9; padding: 4pt 5pt; }
.qa-a { color: #64748b; font-size: 9pt; font-weight: bold; margin: 4pt 0 2pt 0; }
"""


def _sections(md: str) -> List[tuple]:
    """Разбить markdown на (заголовок, тело) по строкам «## » / «### »."""
    out, head, body = [], "", []
    for line in (md or "").splitlines():
        m = re.match(r"^#{2,3}\s+(.*)", line)
        if m:
            out.append((head, "\n".join(body).strip()))
            head, body = m.group(1).strip(), []
        else:
            body.append(line)
    out.append((head, "\n".join(body).strip()))
    return out


def digest_md(group_md: str) -> str:
    """Короткая выдержка из сводки группы: общий уровень + ключевые разделы."""
    secs = _sections(group_md)
    picked = []
    for head, body in secs:
        if head.startswith("Сводка по группе"):
            # Первый абзац с «Общий уровень группы»
            first = body.split("\n\n")[0].strip()
            if first:
                picked.append(first)
        elif head.startswith(DIGEST_SECTIONS):
            picked.append(f"### {head}\n{body}")
    # Структура не распознана — отдаём сводку целиком, лишь бы не пусто
    return "\n\n".join(picked) if len(picked) >= 2 else (group_md or "")


def build_digest_html(operator_name: str, stage_label: str, n_chats: int, date: str,
                      group_md: str, chats: Optional[List[tuple]] = None,
                      qa: Optional[List[dict]] = None) -> str:
    """chats — [(имя собеседника, markdown разбора)], qa — [{"question", "answer_md"}]."""
    parts = [
        f"<h1>{escape(operator_name or 'Анализ')} · {escape(stage_label)}</h1>",
        f"<div class='meta'>Выдержка из анализа · переписок: {n_chats} · {escape(date)}</div>",
        render_md_safe(digest_md(group_md)),
    ]
    if qa:
        parts.append("<h2>Вопросы к ИИ по вердикту</h2>")
        for item in qa:
            parts.append(f"<p class='qa-q'>Вопрос: {escape(item.get('question') or '')}</p>")
            parts.append("<p class='qa-a'>Ответ ИИ</p>")
            parts.append(render_md_safe(item.get("answer_md") or ""))
    for name, md in chats or []:
        # «## Разбор диалога (Имя)» уже есть в md — не дублируем заголовок
        parts.append(render_md_safe(md) if md else f"<h2>{escape(name)}</h2><p>Разбора нет.</p>")
    return "<html><body>" + "\n".join(parts) + "</body></html>"


def html_to_pdf(html: str) -> bytes:
    import fitz
    from src.font_utils import get_font_paths
    get_font_paths(FONT_DIR)
    story = fitz.Story(html=html, user_css=_CSS, archive=fitz.Archive(str(FONT_DIR)))
    buf = io.BytesIO()
    writer = fitz.DocumentWriter(buf)
    page = fitz.paper_rect("a4")
    where = page + (42, 42, -42, -42)
    more = 1
    while more:
        dev = writer.begin_page(page)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    # Шрифт вшит целиком (~1 МБ) — оставляем только использованные символы
    doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
    doc.subset_fonts()
    return doc.tobytes(garbage=3, deflate=True)
