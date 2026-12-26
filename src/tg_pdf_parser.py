"""PDF-экспорт Telegram (не JSON и не VK).

Шапка:
    Edward Tsyrkin
    32 сообщений · выгружено 19.08.2026, 22:50:58

Каждое сообщение с заголовком:
    Я 10.08.2026, 08:44
    Edward Tsyrkin 10.08.2026, 12:37

Иногда имя и дата на соседних строках (дата уехала вправо).
Разделитель дня: «10 АВГУСТА 2026 Г.»
«Я» — оператор.

Новая версия выгрузки (с ноября 2026):
    Andrew Artemiev
    @andrewsmm1 · 67 сообщений · выгружено 07.11.2026, 18:51:38
- оператор подписан своим именем с пометкой: «Виталий Всеволодович (я)»;
- у ответа под заголовком стоит цитата «Имя: начало сообщения...» (одна-две строки с
  отступом вправо от текста) — это чужие слова, в текст сообщения не идут;
- под сообщением бывает строка «Вложение: аудио, файл, стикер», у голосового вместо текста —
  длительность «1:10»: это не текст сообщения.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

import pdfplumber

from .models import ParsedChat, RawMessage
from .vk_parser import MONTHS, _extract_lines, _is_plain_name, clean_message_text

logger = logging.getLogger("analis.tg_pdf_parser")

RE_DECLARED = re.compile(r"(\d+)\s+сообщени", re.IGNORECASE)
RE_EXPORTED = re.compile(r"выгружено\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", re.IGNORECASE)
RE_TG_MARK = re.compile(
    r"сообщени\w*.{0,40}выгружено|выгружено.{0,40}сообщени", re.IGNORECASE
)
RE_DATE_SEP = re.compile(
    r"^(\d{1,2})\s+([а-яё]+)\s+(\d{4})\s*г\.?$", re.IGNORECASE
)
RE_HDR = re.compile(
    r"^(.+?)\s+(\d{1,2})\.(\d{1,2})\.(\d{4}),\s*(\d{1,2}):(\d{2})$"
)
RE_BARE_DT = re.compile(
    r"^(\d{1,2})\.(\d{1,2})\.(\d{4}),\s*(\d{1,2}):(\d{2})$"
)
RE_PAGE = re.compile(r"^\d+\s*/\s*\d+$")
RE_SELF = re.compile(r"\s*\((?:я|me|you)\)\s*$", re.IGNORECASE)   # «Имя Фамилия (я)» — оператор
# Строка вложения — только перечень видов: «Вложение: аудио, файл, стикер». Фраза «Вложение: договор
# пришлю завтра» — обычный текст сообщения
RE_ATTACH = re.compile(r"^Вложение:\s*[а-яё]+(?:,\s*[а-яё]+)*$", re.IGNORECASE)
RE_DURATION = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
RE_QUOTE = re.compile(r"^([^:]{1,60}):(?:\s|$)")
# Цитата ответа сдвинута вправо от текста сообщения (полоска слева). Порог больше ширины пробела
# (3 pt): строка, с начала которой выгрузка вырезала эмодзи, не должна сойти за цитату
QUOTE_INDENT = 4.5
QUOTE_MAX_LINES = 2   # цитата в выгрузке обрезается до двух строк
RE_TMP_STEM = re.compile(r"^tmp[a-zA-Z0-9_]+$")
RE_TRAIL_DATE = re.compile(r"[_\s]+\d{4}-\d{2}-\d{2}.*$")


def _name_from_filename(name: str | None) -> str:
    if not name:
        return ""
    stem = Path(name).stem
    stem = re.sub(r"^VK\s+", "", stem, flags=re.IGNORECASE)
    stem = RE_TRAIL_DATE.sub("", stem).strip()
    stem = re.sub(r"\s+\d{1,2}-\d{2}$", "", stem).strip()
    if not stem or stem.lower() in ("я", "me") or RE_TMP_STEM.match(stem):
        return ""
    return stem


def _name_from_header(lines) -> str:
    if not lines:
        return ""
    first = lines[0].text.strip()
    if _is_plain_name(first) and first != "Я":
        return first
    return ""


def _extract_tg(pdf_path: Path):
    """Строки PDF, плоский текст и кегль каждой строки (в том же порядке, что строки).
    Кегль нужен для цитат: они набраны мельче текста сообщения. Не удалось узнать — пустой список."""
    lines, flat = _extract_lines(pdf_path)
    sizes: list[float] = []
    try:
        by_pos: dict[tuple, float] = {}
        with pdfplumber.open(str(pdf_path)) as pdf:
            for pno, page in enumerate(pdf.pages):
                for w in page.extract_words(extra_attrs=["size"]):
                    key = (pno, round(w["top"], 0))
                    by_pos[key] = max(by_pos.get(key, 0.0), float(w.get("size") or 0.0))
        sizes = [by_pos.get((ln.page, ln.top), 0.0) for ln in lines]
    except Exception:
        logger.exception("TG PDF %s: кегль строк не прочитан", pdf_path.name)
        sizes = []
    return lines, flat, sizes


def _is_self(author: str) -> bool:
    """Автор заголовка — оператор: «Я» или своё имя с пометкой «(я)»."""
    a = (author or "").strip()
    return a == "Я" or bool(RE_SELF.search(a))


def _bare_name(author: str) -> str:
    return RE_SELF.sub("", (author or "").strip()).strip()


def looks_like_telegram_filename(name: str | None) -> bool:
    """Экспорт TG в PDF обычно называется «Имя_2026-08-20.pdf», VK — «VK Имя 2026-…»."""
    if not name:
        return False
    stem = Path(name).stem.strip()
    if re.match(r"^VK\s+", stem, re.IGNORECASE):
        return False
    return bool(re.search(r"[_\s]\d{4}-\d{2}-\d{2}", stem))


def looks_like_telegram_pdf(pdf_path: Path) -> bool:
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            if not pdf.pages:
                return False
            text = pdf.pages[0].extract_text() or ""
    except Exception:
        return False
    return bool(RE_TG_MARK.search(text))


def _dt(y: int, mo: int, d: int, h: int, mi: int) -> Optional[datetime]:
    try:
        return datetime(y, mo, d, h, mi)
    except ValueError:
        return None


def _parse_sep(text: str) -> Optional[datetime]:
    m = RE_DATE_SEP.match(text.strip())
    if not m:
        return None
    month = MONTHS.get(m.group(2).lower())
    if not month:
        return None
    try:
        return datetime(int(m.group(3)), month, int(m.group(1)))
    except ValueError:
        return None


def _hdr_from_parts(author: str, y: int, mo: int, d: int, h: int, mi: int):
    dt = _dt(y, mo, d, h, mi)
    if dt is None:
        return None
    return author.strip(), dt


def load_telegram_pdf(
    pdf_path: Path,
    client_name: str | None = None,
    original_name: str | None = None,
) -> ParsedChat:
    lines, flat, sizes = _extract_tg(pdf_path)
    # Кегль текста сообщений — самый крупный из тех, что встречаются в файле не раз-другой
    # (крупнее только имя в шапке, оно одно); заголовки, цитаты и «Вложение» набраны мельче.
    # Самый частый кегль не годится: в переписке из коротких реплик заголовков больше, чем текста
    known = [round(x, 1) for x in sizes if x]
    need = max(3, len(known) // 20)
    common = [x for x in set(known) if known.count(x) >= need]
    body_size = max(common) if common else 0.0

    def small(idx: int) -> bool:
        return bool(body_size and idx < len(sizes) and sizes[idx] and sizes[idx] <= body_size - 0.8)

    declared = 0
    m = RE_DECLARED.search(flat)
    if m:
        declared = int(m.group(1))

    # Авторы заголовков по всему файлу: имя с пометкой «(я)», простое «Имя Фамилия», имя из шапки
    # или то, что встречается в заголовках не раз (ник с цифрами после разделителя дня)
    seen: dict[str, int] = {}
    for n, ln in enumerate(lines):
        t = ln.text.strip()
        hm = RE_HDR.match(t)
        if hm:
            name = hm.group(1).strip()
        elif n + 1 < len(lines) and len(t) <= 60 and RE_BARE_DT.match(lines[n + 1].text.strip()):
            name = t        # имя и дата на соседних строках
        else:
            continue
        seen[name] = seen.get(name, 0) + 1
    head_name = lines[0].text.strip() if lines else ""
    authors = {a for a, n in seen.items() if n >= 2 or _is_self(a) or _is_plain_name(a) or a == head_name}
    # Новая выгрузка узнаётся по пометке «(я)» у оператора; только в ней бывают цитаты ответов.
    # В прежней («Я») сообщение «Я: мерчендайзер, жена: бухгалтер» — обычный текст
    new_format = any(RE_SELF.search(a) for a in seen)
    # Кем подписаны цитаты: имена обоих участников без пометки «(я)»
    quote_names = {_bare_name(a) for a in authors} | {head_name}

    messages: list[RawMessage] = []
    buf: list[str] = []
    author_is_op = False
    have_msg = False
    hdr_x0 = 0.0
    quote = None   # None — цитаты не было; число — сколько её строк уже прошло; "done" — начался текст сообщения

    def flush():
        nonlocal buf, have_msg
        if not have_msg:
            buf = []
            return
        text = clean_message_text(" ".join(buf))
        # Голосовое или кружок: вместо текста — длительность «1:10» и строка «Вложение: аудио…»
        kinds = (messages[-1].raw.get("attachment") or "").lower()
        if ("аудио" in kinds or "видео" in kinds) and RE_DURATION.match(text):
            text = ""
        messages[-1].text = text
        buf = []
        have_msg = False

    def start(author: str, dt: datetime, x0: float):
        nonlocal have_msg, author_is_op, hdr_x0, quote
        flush()
        author_is_op = _is_self(author)
        messages.append(RawMessage(
            msg_id=len(messages) + 1,
            dt=dt,
            author="operator" if author_is_op else "client",
            text="",
            raw={"author_raw": author},
        ))
        have_msg = True
        hdr_x0, quote = x0, None

    def is_quote(idx: int, text: str) -> bool:
        """Строка — цитата ответа под заголовком (чужие слова, не текст сообщения).
        Первая строка цитаты подписана участником: «Имя: начало его сообщения». Вторая (последняя)
        узнаётся по вёрстке: отступ вправо или мелкий кегль; когда вёрстка не прочиталась —
        по обрыву «...»."""
        nonlocal quote
        if not new_format or buf or quote == "done":
            return False
        if quote is None:
            qm = RE_QUOTE.match(text)
            if qm and qm.group(1).strip() in quote_names:
                quote = 1
                return True
        elif quote < QUOTE_MAX_LINES:
            shifted = lines[idx].x0 >= hdr_x0 + QUOTE_INDENT or small(idx)
            if shifted or (not body_size and text.endswith(("...", "…"))):
                quote += 1
                return True
        quote = "done"
        return False

    i = 0
    while i < len(lines):
        text = lines[i].text.strip()
        nxt = lines[i + 1] if i + 1 < len(lines) else None

        if not text or RE_PAGE.match(text) or RE_TG_MARK.search(text):
            i += 1
            continue
        if text.lower().startswith("выгружено"):
            i += 1
            continue

        sep = _parse_sep(text)
        if sep:
            flush()
            i += 1
            continue

        if (_is_plain_name(text) or _is_self(text) or text in authors) and nxt is not None:
            bm = RE_BARE_DT.match(nxt.text.strip())
            if bm:
                parsed = _hdr_from_parts(
                    text,
                    int(bm.group(3)), int(bm.group(2)), int(bm.group(1)),
                    int(bm.group(4)), int(bm.group(5)),
                )
                if parsed:
                    start(*parsed, lines[i].x0)
                    i += 2
                    continue

        hm = RE_HDR.match(text)
        if hm:
            parsed = _hdr_from_parts(
                hm.group(1),
                int(hm.group(4)), int(hm.group(3)), int(hm.group(2)),
                int(hm.group(5)), int(hm.group(6)),
            )
            # Автор должен быть известен: иначе строка сообщения «в понедельник 02.11.2026, 10:30»
            # сошла бы за заголовок
            if parsed and (parsed[0] in authors or _is_self(parsed[0])):
                start(*parsed, lines[i].x0)
                i += 1
                continue

        if have_msg:
            if RE_ATTACH.match(text):
                messages[-1].raw["attachment"] = text.split(":", 1)[1].strip()
            elif not is_quote(i, text):
                buf.append(text)
        i += 1

    flush()
    for n, msg in enumerate(messages, 1):
        msg.msg_id = n

    name = (client_name or "").strip()
    if not name or RE_TMP_STEM.match(name):
        name = (
            _name_from_header(lines)
            or _name_from_filename(original_name)
            or _name_from_filename(pdf_path.name)
            or "Неизвестный клиент"
        )

    chat = ParsedChat(
        chat_id=f"tg:{pdf_path.stem}",
        client_name=name,
        operator_account="Я",
        messages=messages,
    )
    if declared and abs(len(messages) - declared) > max(1, declared * 0.05):
        logger.warning("TG PDF %s: заголовков сообщений %d, заявлено %d; авторы в заголовках: %s",
                       pdf_path.name, len(messages), declared, sorted(seen.items(), key=lambda x: -x[1])[:6])
    chat.declared_messages = declared
    logger.info(
        "Parsed TG PDF %s: client=%r declared=%d parsed=%d",
        pdf_path.name, name, declared, len(messages),
    )
    return chat
