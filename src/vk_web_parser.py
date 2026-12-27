"""
VK PDF parser — формат расширения vk-dialog-export 0.16.0+ («как в вебе ВК»).

Сообщения идут одной колонкой:

    (ИА) Иван Анатольевич                         ✓✓ 01:20   <- имя синим, время справа
         Надеюсь не отвлек, ...
    (ДО) Дмитрий Ошлаков                              06:14
         Приветствую, ...
         Бирживика использовал ...                    06:15   <- сгруппированное: без имени,
                                                                  время на первой строке

У каждого сообщения ровно одна метка времени у правого поля, поэтому она и
служит якорем: всё, что лежит на странице от метки до следующей метки (или
разделителя дня), — содержимое этого сообщения. Сообщение целиком переносится
на новую страницу, поперёк страниц не режется.

Оператор и клиент различаются цветом метки времени: у своих сообщений
экспортёр рисует её синим (вместе с галочками), у собеседника — серым.
Оператор подписан ФИО сотрудника, а не «Я».

Цитата ответа и пересылка смещены на 3 мм вправо от колонки текста:
первая строка — автор синим (у пересылки «Автор  ·  дд.мм.гггг чч:мм»),
дальше серый текст.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import pdfplumber

from .models import ParsedChat, RawMessage
from .vk_parser import (
    RE_BARE_TIME,
    _is_third_party,
    _name_key,
    _parse_date_separator,
    _resolve_client_name,
    clean_message_text,
)

logger = logging.getLogger("analis.vk_web_parser")

# --- Палитра и геометрия pdf-builder.js (A4, точки) -------------------------
C_AUTHOR = (0.165, 0.345, 0.522)     # имя автора / ссылка #2A5885
C_GREY = (0.576, 0.576, 0.576)       # время собеседника, служебный серый #939393
C_TIME_ME = (0.247, 0.541, 0.878)    # время своих сообщений #3F8AE0
C_TEXT = (0.0, 0.0, 0.0)
C_AVATAR = (0.443, 0.494, 0.553)     # инициалы в кружке-аватарке

TIME_SIZE = 8.5
TEXT_SIZE = 10.5
TIME_MIN_X = 450.0      # метка прижата к правому полю (x0 ≈ 525)
TEXT_LEFT = 76.5        # колонка текста: поле 15 мм + аватар 9 мм + 3 мм
QUOTE_SHIFT = 8.5       # цитата/пересылка отступает на 3 мм
X_TOL = 3.0
TOP_PAD = 4.0           # время чуть ниже верха строки имени (меньший кегль)

RE_FWD_HDR = re.compile(r"^(.+?)\s*·\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s+(\d{1,2}):(\d{2})$")
RE_SERVICE = re.compile(r"Сообщений:\s*\d+.*Экспортировано")


def _rgb(c) -> tuple:
    if not c:
        return (0.0, 0.0, 0.0)
    c = tuple(float(v) for v in c)
    if len(c) == 1:
        return (c[0],) * 3
    if len(c) == 4:   # CMYK — в экспорте не встречается, но не падаем
        k = c[3]
        return tuple((1 - v) * (1 - k) for v in c[:3])
    return c[:3]


def _same(c, ref, tol: float = 0.02) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(_rgb(c), ref))


def _is_time_word(w) -> bool:
    return (
        w["x0"] > TIME_MIN_X
        and abs(w["size"] - TIME_SIZE) < 0.3
        and RE_BARE_TIME.match(w["text"]) is not None
        and (_same(w["non_stroking_color"], C_GREY) or _same(w["non_stroking_color"], C_TIME_ME))
    )


def _words(page):
    return page.extract_words(extra_attrs=["size", "non_stroking_color"])


def looks_like_vk_web_pdf(pdf_path: Path) -> bool:
    """Экспорт 0.16.0+: метки времени палитры веб-ВК у правого поля."""
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            if not pdf.pages:
                return False
            return any(_is_time_word(w) for w in _words(pdf.pages[0]))
    except Exception:
        return False


class _Ln:
    __slots__ = ("text", "x0", "top", "size", "color", "page")

    def __init__(self, ws, page):
        ws = sorted(ws, key=lambda w: w["x0"])
        self.text = " ".join(w["text"] for w in ws).strip()
        self.x0 = ws[0]["x0"]
        self.top = min(w["top"] for w in ws)
        self.size = ws[0]["size"]
        self.color = _rgb(ws[0]["non_stroking_color"])
        self.page = page


def load_vk_web_pdf(pdf_path: Path, client_name: str | None = None) -> ParsedChat:
    # Метки времени и строки контента собираем отдельно: метка мельче текста,
    # и её top не совпадает со строкой, на которой она стоит.
    events: list[tuple] = []   # (page, top, order, kind, payload)
    title_words: list[str] = []
    declared = 0
    export_date: Optional[datetime] = None

    with pdfplumber.open(str(pdf_path)) as pdf:
        for pno, page in enumerate(pdf.pages):
            buckets: dict[float, list] = {}
            for w in _words(page):
                if _is_time_word(w):
                    is_op = _same(w["non_stroking_color"], C_TIME_ME)
                    h, m = RE_BARE_TIME.match(w["text"]).groups()
                    events.append((pno, w["top"] - TOP_PAD, 0, "time", (int(h), int(m), is_op)))
                    continue
                if _same(w["non_stroking_color"], C_AVATAR) and w["size"] > 12:
                    continue   # инициалы в аватарке
                if pno == 0 and w["size"] > 14:
                    title_words.append(w["text"])
                    continue
                buckets.setdefault(round(w["top"]), []).append(w)
            for top in sorted(buckets):
                ln = _Ln(buckets[top], pno)
                if ln.text:
                    events.append((pno, ln.top, 1, "line", ln))

    events.sort(key=lambda e: (e[0], e[1], e[2]))

    for _, _, _, kind, p in events:
        if kind == "line" and RE_SERVICE.search(p.text):
            m = re.search(r"Сообщений:\s*(\d+)", p.text)
            declared = int(m.group(1)) if m else 0
            m = re.search(r"Экспортировано\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", p.text)
            if m:
                try:
                    export_date = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
                except ValueError:
                    pass
            break

    # --- нарезка на сообщения по меткам времени ------------------------------
    slots: list[dict] = []          # {"date", "hhmm", "is_op", "lines": [...]}
    current_date: Optional[datetime] = None
    cur: Optional[dict] = None
    cur_page: Optional[int] = None

    for pno, _, _, kind, p in events:
        if kind == "time":
            h, m, is_op = p
            cur = {"date": current_date, "hhmm": (h, m), "is_op": is_op, "lines": []}
            cur_page = pno
            slots.append(cur)
            continue
        ln = p
        if RE_SERVICE.search(ln.text):
            continue
        if _same(ln.color, C_GREY) and ln.x0 > TEXT_LEFT + 2 * QUOTE_SHIFT:
            d = _parse_date_separator(ln.text, export_date)
            if d:
                current_date = d
                cur = None
                continue
        if cur is None or pno != cur_page:
            continue   # шапка документа / мусор вне сообщения
        cur["lines"].append(ln)

    client_name = _resolve_client_name(pdf_path, [], client_name)
    if client_name == "Неизвестный клиент" and title_words:
        client_name = unicodedata.normalize("NFC", " ".join(title_words))

    # Имена операторов — по синим меткам времени
    op_names: Counter = Counter()
    for s in slots:
        first = s["lines"][0] if s["lines"] else None
        if first and s["is_op"] and _is_author_line(first):
            op_names[first.text] += 1
    operator_name = op_names.most_common(1)[0][0] if op_names else ""

    messages: List[RawMessage] = []
    forwards: List[RawMessage] = []
    echo_quotes: List[RawMessage] = []
    last_author_name: dict[bool, str] = {}

    for s in slots:
        is_op = s["is_op"]
        author = "operator" if is_op else "client"
        dt = _slot_dt(s)
        lines = list(s["lines"])

        if lines and _is_author_line(lines[0]):
            last_author_name[is_op] = lines.pop(0).text
        author_raw = last_author_name.get(is_op) or ("Я" if is_op else client_name)

        own: list[str] = []
        attachments: list[str] = []
        quotes: list[dict] = []     # {"from", "dt", "fwd", "text": [...]}
        for ln in lines:
            if abs(ln.x0 - (TEXT_LEFT + QUOTE_SHIFT)) <= X_TOL:
                if _same(ln.color, C_AUTHOR):
                    m = RE_FWD_HDR.match(ln.text)
                    if m:
                        qdt = _mkdt(int(m.group(4)), int(m.group(3)), int(m.group(2)),
                                    int(m.group(5)), int(m.group(6)))
                        quotes.append({"from": m.group(1).strip(), "dt": qdt, "fwd": True, "text": []})
                    else:
                        quotes.append({"from": ln.text, "dt": None, "fwd": False, "text": []})
                elif quotes:
                    quotes[-1]["text"].append(ln.text)
                continue
            if _same(ln.color, C_TEXT) and abs(ln.size - TEXT_SIZE) < 0.3:
                own.append(ln.text)
            else:
                attachments.append(ln.text)   # ссылка на вложение / [Стикер] и т.п.

        slot_forwards: list[RawMessage] = []
        for q in quotes:
            qtext = clean_message_text(" ".join(q["text"]))
            if not qtext:
                continue
            rec = RawMessage(
                msg_id=0,
                dt=q["dt"] or dt,
                author=author,
                text=qtext,
                is_forward=True,
                forwarded_from=q["from"],
                raw={"nested_in": author_raw},
            )
            third = q["fwd"] and _is_third_party(q["from"], client_name) and _name_key(q["from"]) != _name_key(operator_name)
            if third:
                slot_forwards.append(rec)
                forwards.append(rec)
            else:
                echo_quotes.append(rec)

        own_text = clean_message_text(" ".join(own))
        text = " ".join(p for p in [own_text] + [f.text for f in slot_forwards] if p)
        messages.append(RawMessage(
            msg_id=len(messages) + 1,
            dt=dt,
            author=author,
            text=text,
            is_forward=bool(slot_forwards),
            forwarded_from=slot_forwards[0].forwarded_from if slot_forwards else None,
            raw={
                "author_raw": author_raw,
                "has_explicit_time": True,
                "attachment_only": not text,
                "attachments": attachments,
                "own_text": own_text,
                "own_chars": len(own_text),
                "forwarded_texts": [f.text for f in slot_forwards],
                "forwarded_chars": sum(len(f.text) for f in slot_forwards),
            },
        ))

    chat = ParsedChat(
        chat_id=f"vk:{pdf_path.stem}",
        client_name=client_name,
        operator_account="Я",
        messages=messages,
    )
    chat.declared_messages = declared
    chat.forwarded_messages = forwards
    chat.echo_quotes = echo_quotes

    if declared and declared != len(messages):
        # Метка времени вне палитры/кегля — сообщение без слота; текст внутри пузыря
        # без метки — слипание. Расхождение ±1–2 видно в журнале (check_12: допуск 5%).
        logger.warning(
            "Parsed VK web PDF %s: declared=%d parsed=%d (diff %+d) — a time label or bubble "
            "boundary was missed; report shows the missed count",
            pdf_path.name, declared, len(messages), len(messages) - declared,
        )
    else:
        logger.info(
            "Parsed VK web PDF %s: client=%r operator=%r declared=%d parsed=%d forwards=%d echo=%d",
            pdf_path.name, client_name, operator_name, declared, len(messages), len(forwards), len(echo_quotes),
        )
    return chat


def _is_author_line(ln: _Ln) -> bool:
    return (
        abs(ln.x0 - TEXT_LEFT) <= X_TOL
        and abs(ln.size - TEXT_SIZE) < 0.3
        and _same(ln.color, C_AUTHOR)
    )


def _mkdt(y: int, mo: int, d: int, h: int, mi: int) -> Optional[datetime]:
    try:
        return datetime(y, mo, d, h, mi)
    except ValueError:
        return None


def _slot_dt(s: dict) -> datetime:
    base = s["date"] or datetime(1970, 1, 1)
    h, m = s["hhmm"]
    try:
        return base.replace(hour=h, minute=m)
    except ValueError:
        return base
