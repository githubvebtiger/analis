"""Поиск по текстам переписок (страница /search).

Ищем в Python, а не в SQL: lower() в SQLite не складывает регистр кириллицы.
Регистр и ё/е не различаются. Ищем только в тексте сообщения, не в имени
говорящего — иначе запрос с именем собеседника находил бы каждую его реплику.
Доступ (чьи переписки) решает вызывающий код — сюда приходят уже разрешённые строки.
"""
import re
from typing import Dict, List, Optional

from markupsafe import Markup, escape

from src.empty_mark import strip_marks

MAX_MATCHES = 200
_SNIPPET = 160      # символов вокруг совпадения в длинном сообщении
_CONTEXT_MAX = 160  # длина строки контекста

_HEADER_RE = re.compile(r"^Переписка:\s*Оператор\s*↔\s*(.+?)\s*$")
_MSG_RE = re.compile(r"^\[(?P<ts>[^\]]*)\]\s+(?P<who>[^:\n]{1,160}?):\s?(?P<text>.*)$")
_GAP_RE = re.compile(r"^\[\.\.\..*\.\.\.\]$")  # «[...середина переписки опущена...]»


def norm(s: str) -> str:
    """Нижний регистр + ё→е с сохранением длины: позиции совпадений = позиции в исходном тексте."""
    s = s or ""
    low = s.lower()
    if len(low) != len(s):  # редкие символы, у которых lower() длиннее (İ)
        low = "".join(c.lower() if len(c.lower()) == 1 else c for c in s)
    return low.replace("ё", "е")


def _no_ts_re(client: str):
    """Сообщение без времени: build_transcript опускает «[…]», если дата не распозналась.
    Без скобок шапку узнаём только по известным именам — иначе любая «фраза: …» стала бы сообщением."""
    names = "Оператор" + ("|" + re.escape(client) if client else "")
    return re.compile(r"^(?P<who>(?:" + names + r")(?:\s+\(переслал\(а\) от «[^»\n]*»\))?):\s?(?P<text>.*)$")


def parse_messages(transcript: str) -> List[Dict]:
    """Транскрипт → сообщения {ts, speaker, role, text}; строки без шапки — продолжение сообщения."""
    msgs: List[Dict] = []
    no_ts = _no_ts_re("")
    for line in (transcript or "").splitlines():
        s = line.strip()
        h = _HEADER_RE.match(s)
        if h:
            no_ts = _no_ts_re(h.group(1))
            continue
        if not s or _GAP_RE.match(s):
            continue
        m = _MSG_RE.match(s) or no_ts.match(s)
        if m:
            who = m.group("who").strip()
            ts = m.groupdict().get("ts") or ""
            msgs.append({"ts": ts.strip(), "speaker": who,
                         "role": "operator" if who.startswith("Оператор") else "client",
                         "text": m.group("text").strip()})
        elif msgs:
            msgs[-1]["text"] += "\n" + s
    return msgs


def _spans(ntext: str, nq: str) -> List[tuple]:
    out, i = [], ntext.find(nq)
    while i >= 0:
        out.append((i, i + len(nq)))
        i = ntext.find(nq, i + len(nq))
    return out


def highlight(text: str, nq: str) -> Markup:
    """Сообщение с <mark> вокруг совпадений; каждый кусок экранируется до обёртки — XSS не пройдёт."""
    spans = _spans(norm(text), nq)
    lo, hi = 0, len(text)
    if len(text) > 2 * _SNIPPET + len(nq) and spans:
        # Длинное сообщение — окно вокруг первого совпадения
        lo = max(0, spans[0][0] - _SNIPPET)
        hi = min(len(text), spans[0][1] + _SNIPPET)
    parts, pos = [], lo
    for a, b in spans:
        if a < lo or b > hi:
            continue
        parts.append(str(escape(text[pos:a])))
        parts.append("<mark>" + str(escape(text[a:b])) + "</mark>")
        pos = b
    parts.append(str(escape(text[pos:hi])))
    return Markup(("…" if lo > 0 else "") + "".join(parts) + ("…" if hi < len(text) else ""))


def _ctx(m: Optional[Dict]) -> Optional[Dict]:
    if not m:
        return None
    t = m["text"].replace("\n", " ")
    return {"speaker": m["speaker"], "text": t if len(t) <= _CONTEXT_MAX else t[:_CONTEXT_MAX].rstrip() + "…"}


def search_chats(rows: List[Dict], query: str, who: str = "all", limit: int = MAX_MATCHES,
                 offset: int = 0) -> Dict:
    """Совпадения по перепискам.

    rows — разрешённые переписки: {analysis_id, transcript, client_name, operator_name, stage, created_at, ...};
    who — 'all' | 'client' | 'operator'. Совпадений показываем не больше limit, начиная с offset
    (страница результатов), но считаем все. start/end — номера показанных совпадений (с 1).
    """
    nq = norm((query or "").strip())
    offset = max(0, int(offset or 0))
    groups, total, chats, shown, seen = [], 0, 0, 0, 0
    if len(nq) < 2:
        return {"groups": groups, "total": 0, "chats": 0, "capped": False, "shown": 0, "start": 0, "end": 0}
    for row in rows:
        msgs = parse_messages(row.get("transcript") or "")
        hits = []
        for i, m in enumerate(msgs):
            if who in ("client", "operator") and m["role"] != who:
                continue
            if nq in norm(strip_marks(m["text"])):   # пометку «[вложение без текста]» не ищем
                hits.append(i)
        if not hits:
            continue
        chats += 1
        # Совпадение = сообщение, а не вхождение: тогда «показаны первые 200» сходится с общим числом
        total += len(hits)
        found = []
        for i in hits:
            if shown >= limit:
                break
            seen += 1
            if seen <= offset:   # совпадения прошлых страниц
                continue
            shown += 1
            m = msgs[i]
            found.append({"ts": m["ts"], "speaker": m["speaker"], "role": m["role"],
                          "html": highlight(m["text"], nq),
                          "before": _ctx(msgs[i - 1] if i > 0 else None),
                          "after": _ctx(msgs[i + 1] if i + 1 < len(msgs) else None)})
        if found:
            groups.append({**{k: v for k, v in row.items() if k != "transcript"}, "matches": found})
    return {"groups": groups, "total": total, "chats": chats, "capped": total > offset + shown, "shown": shown,
            "start": offset + 1 if shown else 0, "end": offset + shown}
