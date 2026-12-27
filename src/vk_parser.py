"""
VK PDF parser (geometry-based).

Экспорт VK устроен так, что плоского текста недостаточно:

    16:38  ·  Я          <- заголовок блока: время ПЕРВОГО сообщения + автор
    Добавил)             <- сообщение 1 (пузырь)
    Удачного дня и рад
    знакомству
    Слушай, я тут ...    <- сообщение 2 (новый пузырь: вертикальный зазор)
    16:39                <- метка времени сообщения 2

То есть заголовок помечает только первое сообщение блока, а остальные
разделяются вертикальным зазором и закрываются «голой» меткой времени.
Разбор строится на координатах строк, а не на регулярках поверх текста.

Зоны по горизонтали (ширина страницы ~595):
  - левый край   (x0 < LEFT_ZONE)   — блок клиента
  - правый край  (x0 > RIGHT_ZONE)  — блок оператора («Я»)
  - середина                        — вложенная цитата или пересылка

Вложенное содержимое (цитата чужого сообщения, пересланное третье лицо)
принадлежит не автору блока: его текст не засчитывается ни оператору,
ни клиенту и складывается в chat.forwarded_messages.
"""
from __future__ import annotations
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional
import re
import unicodedata
from collections import Counter

import pdfplumber
import logging

from .models import RawMessage, ParsedChat

logger = logging.getLogger("analis.vk_parser")

# --- Геометрия страницы -----------------------------------------------------
LEFT_ZONE = 100.0    # x0 меньше — блок клиента
RIGHT_ZONE = 450.0   # x0 больше — блок оператора
MSG_GAP = 30.0       # вертикальный зазор, разделяющий сообщения.
                     # Внутри пузыря 11–16pt, абзац того же пузыря 24–29pt,
                     # новый пузырь 34–36pt. 20pt резал абзацы и ломал check12.

MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}

RE_DATE_SEP = re.compile(r"^(\d{1,2})\s+([а-яё]+)\s+(\d{4})$", re.IGNORECASE)
RE_BARE_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")
RE_HDR_TIME_AUTHOR = re.compile(r"^(\d{1,2}):(\d{2})\s*·\s*(.+)$")          # "16:38 · Я"
RE_HDR_AUTHOR_TIME = re.compile(r"^(.+?)\s*·\s*(\d{1,2}):(\d{2})$")          # "Имя · 16:41"
RE_HDR_AUTHOR_DATETIME = re.compile(                                         # "Имя · 02.03.2026 21:34"
    r"^(.+?)\s*·\s*(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d{1,2}):(\d{2}))?$"
)
RE_SERVICE = re.compile(r"^(Сообщений:|Экспортировано)")


def clean_message_text(line: str) -> str:
    """Нормализация текста сообщения.

    ВАЖНО: чистятся только артефакты разметки экспорта. Содержимое сообщения
    не трогается — раньше здесь вырезались любые два слова с заглавной, а также
    все времена и даты, из-за чего «Встретимся в 15:30 у метро» превращалось
    в «Встретимся в у метро» и портило метрику объёма текста.
    """
    if not line:
        return line
    # [photo] — метка вложения от экспорта, а не написанный человеком текст:
    # в объём сообщения не входит
    line = line.replace("[photo]", " ")
    # Схлопываем пробелы и переносы, оставшиеся от переноса строк в PDF
    return re.sub(r"[ \t]+", " ", line).strip()


# Обратная совместимость
_clean_content_line = clean_message_text


def _parse_date_separator(text: str, export_date: Optional[datetime] = None) -> Optional[datetime]:
    """Разделитель дня. Кроме «7 апреля 2026» VK пишет «Сегодня» и «Вчера» —
    они отсчитываются от даты экспорта из шапки файла."""
    t = text.strip().lower()
    if t in ("сегодня", "вчера"):
        if export_date is None:
            return None
        return export_date - timedelta(days=1) if t == "вчера" else export_date

    m = RE_DATE_SEP.match(t)
    if not m:
        return None
    day, mon_name, year = int(m.group(1)), m.group(2), int(m.group(3))
    month = MONTHS.get(mon_name)
    if not month:
        return None
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


class _Line:
    __slots__ = ("text", "x0", "x1", "top", "page")

    def __init__(self, text: str, x0: float, x1: float, top: float, page: int):
        self.text, self.x0, self.x1, self.top, self.page = text, x0, x1, top, page


def _extract_lines(pdf_path: Path) -> tuple[List[_Line], str]:
    """Строки с координатами, в порядке чтения. Плюс плоский текст для шапки."""
    out: List[_Line] = []
    flat_parts: List[str] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for pno, page in enumerate(pdf.pages):
            buckets: dict[float, list] = {}
            for w in page.extract_words():
                buckets.setdefault(round(w["top"], 0), []).append(w)
            for top in sorted(buckets):
                ws = sorted(buckets[top], key=lambda w: w["x0"])
                text = " ".join(w["text"] for w in ws).strip()
                if not text:
                    continue
                out.append(_Line(
                    text=text,
                    x0=min(w["x0"] for w in ws),
                    x1=max(w["x1"] for w in ws),
                    top=top,
                    page=pno,
                ))
                flat_parts.append(text)
    return out, "\n".join(flat_parts)


def _classify_header(ln: _Line) -> Optional[tuple[str, Optional[tuple[int, int]], Optional[datetime]]]:
    """Заголовок блока или вложенной цитаты -> (автор, время, явная дата)."""
    t = ln.text

    m = RE_HDR_TIME_AUTHOR.match(t)
    if m:
        return m.group(3).strip(), (int(m.group(1)), int(m.group(2))), None

    m = RE_HDR_AUTHOR_DATETIME.match(t)
    if m:
        author = m.group(1).strip()
        try:
            d = datetime(int(m.group(4)), int(m.group(3)), int(m.group(2)))
        except ValueError:
            d = None
        tm = (int(m.group(5)), int(m.group(6))) if m.group(5) else None
        return author, tm, d

    m = RE_HDR_AUTHOR_TIME.match(t)
    if m:
        return m.group(1).strip(), (int(m.group(2)), int(m.group(3))), None

    return None


def _is_plain_name(text: str) -> bool:
    """Подпись процитированного сообщения: «Имя Фамилия» либо «Я».

    Цитата собственного сообщения оператора подписана просто «Я». Без этого
    случая подпись и процитированный текст утекают в объём собеседника.
    """
    t = text.strip()
    if t == "Я":
        return True
    return bool(re.fullmatch(r"[А-ЯЁA-Z][а-яёa-z\-]+(?:\s+[А-ЯЁA-Z][а-яёa-z\-]+){1,2}", t))


def _name_key(name: Optional[str]) -> str:
    """Имя для сравнения: NFC (в имени файла с macOS «й» = «и» + знак краткости),
    без лишних пробелов и регистра."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", name or "")).strip().casefold()


def _is_third_party(name: Optional[str], client_name: str) -> bool:
    """Автор вложенного блока — третье лицо (не участник этого чата).

    «Я» и имя клиента — это участники: их вложенный блок = эхо-цитата ответа
    (собеседник цитирует прошлое сообщение), не пересылка. Всё остальное —
    настоящая пересылка третьего лица.
    """
    n = _name_key(name)
    return bool(n) and n != "я" and n != _name_key(client_name)


def load_vk_pdf(pdf_path: Path, client_name: str | None = None) -> ParsedChat:
    # Экспортёр 0.16.0+ рисует ленту одной колонкой, как веб-ВК — другой разбор
    from .vk_web_parser import looks_like_vk_web_pdf, load_vk_web_pdf
    if looks_like_vk_web_pdf(pdf_path):
        return load_vk_web_pdf(pdf_path, client_name=client_name)

    lines, flat = _extract_lines(pdf_path)

    declared_count = 0
    m = re.search(r"Сообщений:\s*(\d+)", flat)
    if m:
        declared_count = int(m.group(1))

    export_date: Optional[datetime] = None
    m = re.search(r"Экспортировано\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", flat)
    if m:
        try:
            export_date = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            export_date = None

    client_name = _resolve_client_name(pdf_path, lines, client_name)

    messages: List[RawMessage] = []
    forwards: List[RawMessage] = []      # пересылки третьих лиц (в объём переславшего)
    echo_quotes: List[RawMessage] = []   # эхо-цитаты собеседника (в объём НЕ входят)

    current_date: Optional[datetime] = None
    block_author: Optional[str] = None       # 'Я' или имя клиента
    block_is_operator = False

    # Накопитель текущего сообщения
    buf: List[str] = []
    buf_time: Optional[tuple[int, int]] = None      # явное время из заголовка
    prev_top: Optional[float] = None
    prev_page: Optional[int] = None

    # Состояние вложенной цитаты/пересылки
    quote_from: Optional[str] = None
    quote_buf: List[str] = []
    quote_dt: Optional[datetime] = None
    quote_x0: Optional[float] = None     # цитата выровнена по своему левому краю

    slot_forwards: List[RawMessage] = []  # пересылки 3-х лиц в текущем сообщении

    last_dt: Optional[datetime] = None   # время предыдущего сообщения

    def _dt(hhmm: Optional[tuple[int, int]]) -> Optional[datetime]:
        if current_date is None or hhmm is None:
            return None
        try:
            return current_date.replace(hour=hhmm[0], minute=hhmm[1])
        except ValueError:
            return current_date

    def flush_quote():
        """Закрывает вложенный блок.

        Пересылка третьего лица (методичка стр 13-15) принадлежит переславшей
        стороне: её текст вливается в сообщение автора блока — идёт в объём и в
        текст тёрна. Эхо-цитата участника чата («Я»/клиент) — это цитирование
        уже сказанного при ответе, не пересылка: в объём не входит, иначе двойной
        счёт.
        """
        nonlocal quote_from, quote_buf, quote_dt, quote_x0
        if quote_from and quote_buf:
            text = clean_message_text(" ".join(quote_buf))
            if text:
                author = "operator" if block_is_operator else "client"
                rec = RawMessage(
                    msg_id=0,
                    dt=quote_dt or _dt(buf_time) or current_date or datetime(1970, 1, 1),
                    author=author,
                    text=text,
                    is_forward=True,
                    forwarded_from=quote_from,
                    raw={"nested_in": block_author},
                )
                if _is_third_party(quote_from, client_name):
                    slot_forwards.append(rec)        # текст вольётся в сообщение переславшего
                    forwards.append(rec)
                else:
                    echo_quotes.append(rec)          # эхо, в объём не идёт
        quote_from, quote_buf, quote_dt, quote_x0 = None, [], None, None

    def flush_message(explicit: Optional[tuple[int, int]] = None, allow_empty: bool = False):
        """Закрывает слот сообщения. explicit — время из голой метки.

        Сообщение засчитывается и тогда, когда собственного текста нет:
        только пересылка либо вложение (фото, стикер, голосовое). В VK это
        полноценное сообщение — оно задаёт активность автора, но объёма
        текста ему не добавляет. allow_empty включается для голой метки
        времени: метка есть всегда, даже если у сообщения нет текста.
        """
        nonlocal buf, buf_time, last_dt, slot_forwards
        flush_quote()
        own_text = clean_message_text(" ".join(buf))
        # Текст пересылок 3-х лиц вливается в сообщение переславшего (методичка
        # стр 13-15): идёт и в объём, и в текст тёрна (проверка 10).
        parts = [p for p in ([own_text] + [f.text for f in slot_forwards]) if p]
        text = " ".join(parts)
        if (text or allow_empty) and block_author is not None:
            hhmm = explicit or buf_time
            # Своей метки может не быть (сообщение отделено только зазором).
            # Внутри блока время не убывает, поэтому наследуем предыдущее —
            # иначе сообщение проваливалось в полночь и ломало порядок.
            dt = _dt(hhmm) or last_dt or current_date or datetime(1970, 1, 1)
            last_dt = dt
            messages.append(RawMessage(
                msg_id=len(messages) + 1,
                dt=dt,
                author="operator" if block_is_operator else "client",
                text=text,
                is_forward=bool(slot_forwards),
                forwarded_from=slot_forwards[0].forwarded_from if slot_forwards else None,
                raw={
                    "author_raw": block_author,
                    "has_explicit_time": hhmm is not None,
                    "attachment_only": not text,
                    # Свой текст и пересланное храним раздельно: объём и текст
                    # тёрна берут всё вместе (методичка), а блок 3 показывает
                    # именно СВОЮ речь оператора, а не влитую пересылку.
                    "own_text": own_text,
                    "own_chars": len(own_text),
                    "forwarded_texts": [f.text for f in slot_forwards],
                    "forwarded_chars": sum(len(f.text) for f in slot_forwards),
                },
            ))
        buf, buf_time, slot_forwards = [], None, []

    for idx, ln in enumerate(lines):
        text = ln.text

        if RE_SERVICE.match(text):
            continue

        # На разрыве страницы вертикальный зазор несопоставим, поэтому граница
        # сообщения там не видна. Считаем разрыв границей: соседние сообщения
        # внутри блока принадлежат одному автору, так что лишнее деление (как и
        # склейка) не меняет ни тёрны, ни объём текста, ни время ответа —
        # расходится только счётчик сообщений, и с этим допущением он сходится
        # с заявленным в файле точнее всего.
        page_break = prev_page is not None and ln.page != prev_page
        if page_break:
            gap = MSG_GAP + 1
        else:
            gap = None if prev_top is None else ln.top - prev_top
        prev_top, prev_page = ln.top, ln.page

        # 1. Разделитель даты
        d = _parse_date_separator(text, export_date)
        if d:
            flush_message()
            current_date = d
            block_author, block_is_operator = None, False
            continue

        # 2. Голая метка времени — закрывает текущее сообщение
        m = RE_BARE_TIME.match(text)
        if m:
            flush_message(explicit=(int(m.group(1)), int(m.group(2))), allow_empty=True)
            continue

        hdr = _classify_header(ln)
        at_edge = ln.x0 < LEFT_ZONE or ln.x0 > RIGHT_ZONE
        has_explicit_date = bool(hdr and hdr[2] is not None)

        # Подпись цитаты («Я» или «Имя Фамилия») распознаётся по тому, что
        # тело цитаты выровнено по ней же. Опираться на горизонтальную зону
        # нельзя: внутри блока клиента цитата отступает от его собственного
        # текста всего на ~8pt и остаётся у левого края.
        nxt = lines[idx + 1] if idx + 1 < len(lines) else None
        quote_sig = (
            not hdr
            and _is_plain_name(text)
            and nxt is not None
            and nxt.page == ln.page
            and abs(nxt.x0 - ln.x0) <= 2.0
        )

        # 3. Заголовок блока (у края страницы, без явной даты)
        if hdr and at_edge and not has_explicit_date:
            flush_message()
            author, hhmm, explicit_date = hdr
            block_author = author
            block_is_operator = (author == "Я") or ln.x0 > RIGHT_ZONE
            if explicit_date:
                current_date = explicit_date
            buf_time = hhmm
            continue

        # 4. Вложенная цитата / пересылка
        if block_author is not None and (hdr or quote_sig):
            # Цитата стоит ПЕРЕД текстом ответа, значит уже накопленный
            # собственный текст относится к предыдущему сообщению.
            # Если своего текста нет — идущие подряд пересылки остаются
            # внутри одного сообщения и не разбиваются.
            if buf:
                flush_message()
            flush_quote()
            if hdr:
                quote_from, q_hhmm, q_date = hdr
                base = q_date or current_date
                quote_dt = base.replace(hour=q_hhmm[0], minute=q_hhmm[1]) if (base and q_hhmm) else base
            else:
                quote_from, quote_dt = text.strip(), None
            quote_x0 = ln.x0
            continue

        # 5. Содержимое
        if block_author is None:
            continue

        # Тело цитаты выровнено по её левому краю. Как только выравнивание
        # изменилось — цитата кончилась и дальше снова текст автора блока.
        if quote_from is not None:
            if quote_x0 is not None and abs(ln.x0 - quote_x0) <= 2.0:
                quote_buf.append(text)
                continue
            flush_quote()

        if gap is not None and gap > MSG_GAP and buf:
            flush_message()
        buf.append(text)

    flush_message()

    for i, msg in enumerate(messages, 1):
        msg.msg_id = i

    chat = ParsedChat(
        chat_id=f"vk:{pdf_path.stem}",
        client_name=client_name,
        operator_account="Я",
        messages=messages,
    )
    chat.declared_messages = declared_count
    chat.forwarded_messages = forwards
    chat.echo_quotes = echo_quotes

    if declared_count and declared_count != len(messages):
        # Расхождение с заявленным в файле: страницы режут сообщения на границах и рождают
        # пустые слоты у голых меток (±1–2 на чат, допуск check_12 — 5%). Видно в журнале,
        # чтобы сверять с файлом, не открывая отчёт.
        logger.warning(
            "Parsed %s: declared=%d parsed=%d (diff %+d) forwards=%d echo=%d — "
            "page boundaries split/merge bubbles; report shows the missed count",
            pdf_path.name, declared_count, len(messages), len(messages) - declared_count,
            len(forwards), len(echo_quotes),
        )
    else:
        logger.info(
            "Parsed %s: client=%r declared=%d parsed=%d forwards=%d echo=%d",
            pdf_path.name, client_name, declared_count, len(messages), len(forwards), len(echo_quotes),
        )
    return chat


def _resolve_client_name(pdf_path: Path, lines: List[_Line], client_name: str | None) -> str:
    """Имя клиента в NFC — иначе оно не совпадёт с тем же именем в тексте PDF."""
    return unicodedata.normalize("NFC", _resolve_client_name_raw(pdf_path, lines, client_name))


def _resolve_client_name_raw(pdf_path: Path, lines: List[_Line], client_name: str | None) -> str:
    """Имя клиента: из аргумента, из имени файла, иначе из заголовков блоков.

    Учитываются только заголовки у левого края — имена из вложенных цитат
    и пересылок (третьи лица) кандидатами не считаются.
    """
    generic = ("", "default_operator", "Клиент 1", "Неизвестный клиент", "Клиент")
    stem = unicodedata.normalize("NFC", pdf_path.stem)

    filename_candidate = None
    m = re.search(
        r"VK\s+([А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z\s\-\.]+?)(?:\s+\d{4}|\s+\d{2}-\d{2}|$|\.pdf)",
        stem, re.IGNORECASE,
    )
    if m:
        cand = re.sub(r"\s+\d{1,2}[.\-]\d{1,2}.*$", "", m.group(1).strip()).strip()
        if len(cand) >= 3 and not cand.lower().startswith(("client", "unknown")):
            filename_candidate = cand
    if not filename_candidate:
        stem = re.sub(r"^VK\s+", "", stem, flags=re.IGNORECASE)
        stem = re.sub(r"[_\s]+\d{4}-\d{2}-\d{2}.*$", "", stem).strip()
        stem = re.sub(r"\s+\d{1,2}-\d{2}$", "", stem).strip()
        if stem and not re.match(r"^tmp[a-zA-Z0-9_]+$", stem) and stem.lower() not in ("я", "me"):
            filename_candidate = stem

    if client_name and client_name not in generic:
        return client_name

    if filename_candidate:
        return filename_candidate

    authors: List[str] = []
    for ln in lines:
        if ln.x0 >= LEFT_ZONE:
            continue
        hdr = _classify_header(ln)
        if hdr:
            a = hdr[0].strip()
            if a and a != "Я" and len(a) > 2 and not a[0].isdigit():
                authors.append(a)
    if authors:
        return Counter(authors).most_common(1)[0][0]

    return "Неизвестный клиент"
