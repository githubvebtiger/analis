"""Ответ ИИ на вопрос по группе — в удобный для чтения вид.

ИИ пишет ответ по образцу (SYSTEM_QA): прямой ответ, затем «**Имя** (дата):» и список
«собеседник: «…» → оператор: «…» → лучше: «…»», в конце — короткий вывод. Здесь такой текст
раскладывается на карточки переписок с репликами по строкам. Всё, что под образец не подошло,
выводится обычным markdown — слова ответа не теряются никогда.
"""
from __future__ import annotations

import re
import textwrap
from html import escape, unescape
from typing import List, Optional, Tuple

from app.formatting import _phase_tags, _render_md
from app.terms import human_terms

_ROLES = {
    "собеседник": "client", "собеседница": "client", "клиент": "client",
    "оператор": "op", "продажник": "op",
    "лучше": "better", "лучше так": "better", "лучше написать": "better", "можно было": "better",
}
_LABELS = {"client": "Собеседник", "op": "Оператор", "better": "Лучше написать"}
# «оператор:», «**Оператор** (10.12):», «собеседник, 10.12 14:05:», «оператор ответил:», «лучше было:»
_ROLE = (r"\**(?P<role>" + "|".join(sorted(_ROLES, key=len, reverse=True)) + r")\b\**(?P<extra>(?:\s[^\W\d_][\w-]{0,19}){0,4})\s?"
         r"(?:\((?P<d1>[^()\n]{1,40})\)|,\s?(?P<d2>\d[\d.:\s–—-]{1,24}\d))?\s?\**\s?:")
_ROLE_RE = re.compile(_ROLE, re.IGNORECASE)
# Отдельной строкой, без списка — только явное «оператор: «…»»; «Оператор часто пишет: «…»» — обычный текст
_ROLE_START_RE = re.compile(r"\s*\**(?:" + "|".join(_ROLES) + r")\**\s?(?:\([^()\n]{1,40}\))?\s?\**:", re.IGNORECASE)
_ROLE_AHEAD = re.sub(r"\?P<\w+>", "?:", _ROLE)
# Границы реплик ищем вне кавычек: любая стрелка; перенос строки, запятая или тире — только перед ролью
_SPLIT_RE = re.compile(r"\s?(?:→|⟶|⇒|-{1,3}>|=>)\s?|(?:\n\s*(?:[-*+•]\s)?|(?<=[\x00)*])\s?[,;—–-]\s?)(?=" + _ROLE_AHEAD + ")",
                       re.IGNORECASE)
_ITEM_RE = re.compile(r"^(\s*)(?:[-*+•]|\d{1,2}[.)])\s+(?=\S)")
# «**Имя** (10.12, 14:05):», «### **Имя** — 10.12», «1. **Имя (10.12):**»; после двоеточия может сразу идти реплика
_HEAD_RE = re.compile(r"^\s*(?:#{1,6}\s+|[-*+•]\s+|\d{1,2}[.)]\s+)?\*\*(?P<name>[^*\n]{1,80}?)\*\*"
                      r"(?P<meta>[^:«»()\n]{0,40}(?:\([^()«»\n]{0,60}\))?[^:«»()\n]{0,40}?)(?::\s*(?P<rest>.*))?$")
_QUOTE_START = ("«", '"', "„", "“", "[")
_QUOTED_RE = re.compile(r"«[^«»]*»|„[^„“”]*[“”]|“[^“”]*”|\"[^\"\n]*\"")
_DATE_META_RE = re.compile(r"^[\s\d.,:–—-]*(?:\([^()]*\))?[\s\d.,:–—-]*$|^\D{0,3}\d{1,2}\s+[а-я]{3,8}\.?$", re.IGNORECASE)


def _inline(s: str) -> str:
    t = escape(human_terms(s.strip()), quote=True)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t, flags=re.S)
    t = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", t)
    return t.replace("\n", "<br>")


def _mask(s: str) -> str:
    """Цитаты → нули той же длины: стрелки и «оператор:» внутри чужих слов — не разметка."""
    for _ in range(4):  # вложенные кавычки
        s, n = _QUOTED_RE.subn(lambda m: "\x00" * len(m.group(0)), s)
        if not n:
            break
    return s


def _head(line: str):
    """Строка с именем собеседника; «**оператор:** «…»» — это реплика, а не имя."""
    m = _HEAD_RE.match(line)
    return None if m and m.group("name").strip(" :").lower() in _ROLES else m


def _known(name: str, names) -> bool:
    """Имя из этой группы; ИИ иногда пишет его короче: «Иван» вместо «Иван Петров»."""
    w = set(re.findall(r"\w+", name.lower().replace("ё", "е")))
    return bool(w) and any(o and (w <= o or o <= w) for o in
                           (set(re.findall(r"\w+", (n or "").lower().replace("ё", "е"))) for n in names or ()))


def _replicas(item: str) -> Optional[List[Tuple[str, str, str]]]:
    """Пункт списка → [(роль, дата, текст)]; кусок после стрелки без роли — ("note", "", текст).

    None — это не реплики или непонятно, чьи слова: лучше без подписи, чем с чужой."""
    item = item.strip()
    masked = _mask(item)
    out, pos = [], 0
    cuts = [(m.start(), m.end()) for m in _SPLIT_RE.finditer(masked)] + [(len(item), len(item))]
    for start, end in cuts:
        part, mpart = item[pos:start], masked[pos:start]
        pos = end
        lead = len(part) - len(part.lstrip())
        part, mpart = part[lead:], mpart[lead:]
        m = _ROLE_RE.match(mpart)
        if not m:
            if not out or not part.strip() or _ROLE_RE.search(mpart):
                return None
            out.append(("note", "", part.strip()))
            continue
        text = part[m.end():].strip()
        if part[:m.end()].count("**") % 2 and text.startswith("**"):  # «**Оператор:** «…»»
            text = text[2:].strip()
        if not text or _ROLE_RE.search(mpart, m.end()):
            return None
        extra = "" if m.group("role").lower() in ("лучше", "можно было") else (m.group("extra") or "").strip()
        when = (m.group("d1") or m.group("d2") or "").strip()
        out.append((_ROLES[re.sub(r"\s+", " ", m.group("role").lower())], " · ".join(x for x in (extra, when) if x), text))
    return out


def _is_quoted(reps) -> bool:
    return bool(reps) and any(t.lstrip("*").startswith(_QUOTE_START) for r, _d, t in reps if r != "note")


def _take_list(lines: List[str], i: int) -> Tuple[List[str], int]:
    """Список с позиции i: пункты верхнего уровня (вложенное — внутри пункта) и строка после него."""
    items: List[str] = []
    base = len(_ITEM_RE.match(lines[i]).group(1))
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            j = i
            while j < len(lines) and not lines[j].strip():
                j += 1
            nxt = _ITEM_RE.match(lines[j]) if j < len(lines) else None
            if not nxt or len(nxt.group(1)) < base:
                break
            i = j
            continue
        m = _ITEM_RE.match(line)
        if m and len(m.group(1)) <= base + 1:
            if _head(line) or len(m.group(1)) < base:
                if items:
                    break
            items.append(line[m.end():].rstrip())
        elif m or line[:1].isspace():
            items[-1] += "\n" + line.rstrip()
        else:
            break
        i += 1
    return items, i


def _split_meta(name: str, meta: str) -> Tuple[str, str]:
    name = name.strip().rstrip(":").strip()
    if not meta.strip(" \t—–-,()"):
        m = re.match(r"^(.*?\S)\s*\(([^()]*\d[^()]*)\)$", name)  # «**Имя (10.12):**»
        if m:
            name, meta = m.group(1), m.group(2)
    meta = meta.strip(" \t—–-,")
    if meta.startswith("(") and meta.endswith(")") and meta.count("(") == 1:
        meta = meta[1:-1]
    return name, meta.strip()


def _clean(line: str) -> str:
    """Длинные ряды пробелов и звёздочек (сбой модели) — короче: смысла в них нет, а разбор вязнет."""
    body = line.lstrip()
    pad = line[:len(line) - len(body)].replace("\t", "    ")[:12]
    return pad + re.sub(r"\*{4,}", "***", re.sub(r"\s{3,}", "  ", body.rstrip()))


def _unindent(lines: List[str]) -> str:
    """Абзац после карточки мог быть вложен в её пункт: без отступа, иначе markdown примет его за код."""
    k = 0
    while k < len(lines) and (not lines[k].strip() or lines[k][:1].isspace()):
        k += 1
    return (textwrap.dedent("\n".join(lines[:k])).rstrip() + "\n\n" + "\n".join(lines[k:])).strip("\n")


def parse_answer(md: str, names=()) -> List[dict]:
    """[{"kind": "md", "text"} | {"kind": "chat", "name", "meta", "items": [реплики | строка]}]"""
    lines = (md or "").replace("\r\n", "\n").split("\n")
    if any(ln.lstrip().startswith("```") for ln in lines):
        return [{"kind": "md", "text": md}]
    lines = [_clean(ln) for ln in lines]
    blocks: List[dict] = []
    buf: List[str] = []

    def flush():
        if any(x.strip() for x in buf):
            blocks.append({"kind": "md", "text": _unindent(buf) if blocks else "\n".join(buf).strip("\n")})
        buf.clear()

    def add(name, meta, raw):
        """Карточка — только если большинство пунктов действительно реплики."""
        reps = [_replicas(x) for x in raw]
        good = sum(1 for r in reps if _is_quoted(r))
        if not good or good * 2 < len(raw):
            return False
        flush()
        blocks.append({"kind": "chat", "name": name, "meta": meta,
                       "items": [r if r else x for r, x in zip(reps, raw)]})
        return True

    i = 0
    while i < len(lines):
        line = lines[i]
        h = _head(line)
        if h:
            rest = (h.group("rest") or "").strip()
            raw = [rest] if rest else []
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            end = i + 1
            if j < len(lines) and _ITEM_RE.match(lines[j]) and not _head(lines[j]):
                more, end = _take_list(lines, j)
                raw += more
            name, meta = _split_meta(h.group("name"), h.group("meta") or "")
            meta_ok = _DATE_META_RE.match(h.group("meta") or "")
            first = not blocks and not any(x.strip() for x in buf)
            # «**Да**, в двух переписках:» — это ответ, а не имя собеседника
            is_name = _known(name, names) or (meta_ok and (meta or not first or _replicas(rest)))
            if raw and is_name and add(name, meta, raw):
                i = end
                continue
        elif _ITEM_RE.match(line):
            raw, end = _take_list(lines, i)
            if add("", "", raw):
                i = end
                continue
            buf.extend(lines[i:end])
            i = end
            continue
        elif _ROLE_START_RE.match(line) and _is_quoted(_replicas(line)) and add("", "", [line]):
            i += 1
            continue
        buf.append(line)
        i += 1
    flush()
    return blocks


def _chat_link(name: str) -> str:
    n = escape(name, quote=True)
    return f'<button type="button" class="rp-chat-link" data-open-chat="{n}" title="Открыть разбор переписки">{n}</button>'


def _chat_html(b: dict, names=()) -> str:
    out = ['<div class="qa-chat">']
    if b["name"]:
        meta = f'<span class="qa-chat-meta">{_inline(b["meta"])}</span>' if b["meta"] else ""
        who = _chat_link(b["name"]) if _known(b["name"], names) else f"<b>{_inline(b['name'])}</b>"
        out.append(f'<div class="qa-chat-head">{who}{meta}</div>')
    for item in b["items"]:
        if isinstance(item, str):
            out.append(f'<div class="qa-ex"><div class="qa-note">{_inline(item)}</div></div>')
            continue
        out.append(f'<div class="qa-ex{" pair" if len(item) > 1 else ""}">')
        for role, date, text in item:
            if role == "note":
                out.append(f'<div class="qa-note">{_inline(text)}</div>')
                continue
            d = f'<span class="qa-rep-date">{_inline(date)}</span>' if date else ""
            out.append(f'<div class="qa-rep {role}"><div class="qa-rep-who">{_LABELS[role]}{d}</div>'
                       f'<div class="qa-rep-text">{_inline(text)}</div></div>')
        out.append("</div>")
    out.append("</div>")
    return "".join(out)


def _names_to_links(html: str, names) -> str:
    """Жирное имя собеседника в обычном тексте ответа — тоже ссылкой на его разбор."""
    known = {escape(n.strip(), quote=True) for n in names or () if n and n.strip()}
    return re.sub(r"<strong>([^<]+)</strong>",
                  lambda m: _chat_link(unescape(m.group(1)).strip()) if m.group(1).strip() in known else m.group(0), html)


def render_answer(md: str, names=()) -> str:
    """HTML ответа (безопасный): главный ответ крупнее, переписки — карточками, остальное — markdown."""
    out = []
    for k, b in enumerate(parse_answer(md, names)):
        if b["kind"] == "chat":
            out.append(_chat_html(b, names))
            continue
        html = _names_to_links(_phase_tags(_render_md(b["text"])), names)
        num = re.search(r"(?:\A|\n\n)(\d{1,2})\.\s", b["text"])
        if num and num.group(1) != "1":  # перечень прервала карточка — продолжаем нумерацию
            html = html.replace("<ol>", f'<ol start="{num.group(1)}">', 1)
        if k == 0 and html.startswith("<p>"):
            html = '<p class="qa-lead">' + html[3:]
        out.append(f'<div class="qa-text">{html}</div>')
    return "".join(out)
