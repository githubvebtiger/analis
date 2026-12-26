"""Safe Markdown to HTML. Strips scripts/styles/event handlers."""
from __future__ import annotations

import re
from html import escape

from app.terms import human_terms
from html.parser import HTMLParser

import markdown as _md

ALLOWED_TAGS = {
    "p", "br", "hr", "strong", "em", "b", "i", "u", "code", "pre",
    "ul", "ol", "li", "blockquote",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "table", "thead", "tbody", "tr", "th", "td",
    "a", "span", "div",
}
ALLOWED_ATTRS = {
    "a": {"href", "title"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
}
VOID_TAGS = {"br", "hr"}
SAFE_HREF = re.compile(r"^(https?:|mailto:|/|#)", re.IGNORECASE)


def _esc(s: str) -> str:
    return escape(s, quote=True)


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style", "iframe", "object", "embed", "link", "meta"):
            self._skip += 1
            return
        if self._skip or tag not in ALLOWED_TAGS:
            return
        allowed = ALLOWED_ATTRS.get(tag, set())
        parts = [tag]
        for k, v in attrs:
            k = k.lower()
            if k.startswith("on"):
                continue
            if k not in allowed or v is None:
                continue
            if k == "href" and not SAFE_HREF.match(v.strip()):
                continue
            parts.append('%s="%s"' % (k, escape(v, quote=True)))
        self.out.append("<" + " ".join(parts) + ">")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "iframe", "object", "embed", "link", "meta"):
            self._skip = max(0, self._skip - 1)
            return
        # <br /> парсер отдаёт как start+end; «</br>» браузер читает как второй перенос
        if self._skip or tag not in ALLOWED_TAGS or tag in VOID_TAGS:
            return
        self.out.append("</%s>" % tag)

    def handle_data(self, data):
        if self._skip:
            return
        self.out.append(_esc(data))

    def handle_entityref(self, name):
        if not self._skip:
            self.out.append("&" + name + ";")

    def handle_charref(self, name):
        if not self._skip:
            self.out.append("&#" + name + ";")


def sanitize_html(html: str) -> str:
    if not html:
        return ""
    p = _Sanitizer()
    try:
        p.feed(html)
        p.close()
    except Exception:
        return _esc(html)
    return "".join(p.out)


# Нумерованный список — только с «1.»: «…на\n5. ноября» списком не делаем
_LIST_AFTER_TEXT_RE = re.compile(r"(?m)^(?!\s*(?:[-*+]|\d+\.)\s)(?!\s*\|)(\S.*)\n(?=[-*+]\s|1\.\s)")
# Строка без отступа сразу после пункта — новый абзац, а не хвост последнего пункта
_TEXT_AFTER_LIST_RE = re.compile(r"(?m)^(\s*(?:[-*+]|\d+\.)\s.*)\n(?=(?!\s*(?:[-*+]|\d+\.)\s)\S)")


def render_md_safe(md: str) -> str:
    if not md:
        return ""
    md = human_terms(md)  # старые подписи ИИ — едиными названиями (app/terms.py)
    # Список сразу после строки текста markdown не распознаёт (дефисы остаются текстом) —
    # ставим пустую строку перед первым пунктом
    md = _TEXT_AFTER_LIST_RE.sub(r"\1\n\n", _LIST_AFTER_TEXT_RE.sub(r"\1\n\n", md))
    raw = _md.markdown(md, extensions=["tables", "fenced_code", "nl2br", "sane_lists"])
    return sanitize_html(raw)


# UTF-8, прочитанный как DOS-кодировка cp866 (архив, распакованный в Windows): «Роман» → «╨а╨╛╨╝╨░╨╜».
# Признак — псевдографика U+2500–U+259F внутри слова; такое слово пробуем вернуть обратно.
_MOJIBAKE_WORD = re.compile(r"\S*[\u2500-\u259f]\S*")


def fix_mojibake(text):
    """Починить слова-кракозябры cp866 в имени файла или тексте; остальное не трогается."""
    import unicodedata
    if not text or not isinstance(text, str):
        return text

    def _fix(m):
        word = m.group(0)
        try:
            fixed = word.encode("cp866").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return word
        return unicodedata.normalize("NFC", fixed)
    if not _MOJIBAKE_WORD.search(text):
        return text
    try:                                   # строка целиком — так чинятся и «тАФ» (—), «тДЦ» (№) без псевдографики
        return unicodedata.normalize("NFC", text.encode("cp866").decode("utf-8"))
    except (UnicodeEncodeError, UnicodeDecodeError):
        return _MOJIBAKE_WORD.sub(_fix, text)
