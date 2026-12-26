"""Выдержка анализа в PDF."""
from app.services.export_pdf import digest_md, build_digest_html, html_to_pdf

GROUP = """## Сводка по группе (3 диалогов)

**Общий уровень группы: 7.2 / 10** — ровно.

Второй абзац не нужен.

### Таблица оценок
| № | Собеседник |
|---|---|
| 1 | Иван |

### Топ диалогов группы
- Иван

### Разбор по ключевым моментам группы
Длинно.

### Сильные стороны группы
- без давления

### Слабые стороны / точки роста
- ирония

### Как отработаны разные типы собеседников
- ...

### Общий вердикт по группе
Рабочая группа.
"""


def test_digest_keeps_key_sections_only():
    md = digest_md(GROUP)
    assert "Общий уровень группы: 7.2" in md and "Второй абзац" not in md
    for keep in ("Таблица оценок", "Сильные стороны группы", "Слабые стороны", "Общий вердикт"):
        assert keep in md
    for drop in ("Топ диалогов", "Разбор по ключевым", "типы собеседников"):
        assert drop not in md


def test_digest_falls_back_to_whole_md():
    assert digest_md("просто текст без разделов") == "просто текст без разделов"


def test_pdf_renders_cyrillic_and_escapes():
    html = build_digest_html("Rillix<script>", "Продажник", 3, "2026-10-31", GROUP,
                             qa=[{"question": "Где <b>ирония</b>?", "answer_md": "**Иван**: «шутка»"}])
    assert "<script>" not in html and "&lt;b&gt;" in html
    import fitz
    doc = fitz.open(stream=html_to_pdf(html), filetype="pdf")
    text = "".join(p.get_text() for p in doc)
    assert "Общий вердикт по группе" in text and "Где <b>ирония</b>?" in text
