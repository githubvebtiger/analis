"""Разбор Markdown-сводки группы на части для страницы отчёта.

Структуру сводки задаёт промпт (qual_prompts.SYSTEM_GROUP*). Сводка в новом
формате («Получается / Мешает / Главный резерв роста») показывается на странице
по частям, без полного текста; если части не распознались (старый формат или
нет разбора по критериям у набивщика) — страница показывает полный текст.
"""
import re
from typing import Dict, List, Optional

from src.empty_mark import strip_marks
from src.reply_check import OBJECTION, copies_reply
from src.transcript_msgs import parse_messages

_LEVEL_RE = re.compile(r"\*\*Общий уровень группы:\s*([\d.,]+)\s*/\s*10\.?\*\*\.?\s*[—–-]?\s*(.*)")
_EXAMPLE_RE = re.compile(r"^\s*(?:[-*]\s*)?Пример\s*\(([^)]*)\)\s*:\s*(.*)$")
_ITEM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(.*)$")
_PHASE_HEAD_RE = re.compile(r"^\s*\*\*Ф([234])\b")
_BOLD_LEAD_RE = re.compile(r"^\*\*(.+?)\*\*\s*[.:—–-]?\s*(.*)$")


def _sections(md: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    title = ""
    buf: List[str] = []
    for line in md.splitlines():
        if line.startswith("### ") and not _PHASE_LINE_RE.match(line):
            out[title] = "\n".join(buf).strip()
            title, buf = line[4:].strip(), []
        else:
            buf.append(line)
    out[title] = "\n".join(buf).strip()
    return out


def _find(secs: Dict[str, str], prefix: str) -> str:
    for k, v in secs.items():
        if k.lower().startswith(prefix.lower()):
            return v
    return ""


def _bullets(body: str) -> List[str]:
    return [m.group(1).strip() for m in map(_ITEM_RE.match, body.splitlines()) if m and m.group(1).strip()]


def _unquote(s: str) -> str:
    s = s.strip()
    if s.startswith("«") and s.endswith("»"):
        inner = s[1:-1]
        # «а» и «б» — не одна цитата: снимаем внешние кавычки, только если внутри они сбалансированы
        depth = 0
        for ch in inner:
            depth += (ch == "«") - (ch == "»")
            if depth < 0:
                return s
        if depth == 0:
            return inner.strip()
    return s


def _parse_example(who: str, rest: str) -> Optional[dict]:
    """«собеседник: «…» → оператор: «…» → лучше: «…»» → поля карточки."""
    parts = [p.strip() for p in re.split(r"\s*→\s*", rest.replace("**", ""))]
    ex = {"who": who.strip(), "client": "", "was": "", "better": "", "how": ""}
    for p in parts:
        low = p.lower()
        for key, label in (("client", "собеседник:"), ("was", "оператор:"), ("better", "лучше:")):
            if low.startswith(label):
                ex[key] = _unquote(p[len(label):])
    ex["how"], ex["better"] = _split_better(ex["better"])
    # «оператор: … → собеседник: …» — реплика собеседника не повод, а реакция на ответ оператора
    labels = [p.lower().split(":", 1)[0] for p in parts]
    ex["op_first"] = ("оператор" in labels and "собеседник" in labels
                      and labels.index("оператор") < labels.index("собеседник"))
    return ex if ex["client"] or ex["was"] else None


_HOW_PHRASE_RE = re.compile(r"^([^«»]{3,140}?)\s*:\s*«(.+)»\s*\.?$")


def _split_better(b: str) -> tuple:
    """«лучше» → (как действовать, готовая фраза).

    «отозваться на путь: «Ничего себе путь)»» — подсказка и фраза отдельно;
    просто фраза — без подсказки; инструкция с цитатой внутри («написать «…» и
    не спрашивать») — целиком подсказкой, фразы нет (подсвечивать разницу не с чем)."""
    b = (b or "").strip()
    m = _HOW_PHRASE_RE.match(b)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    if "«" in b:
        return b, ""
    return "", b


_PHASE_LINE_RE = re.compile(r"^\s*(?:(?:[-*]\s+)?(?:#+\s*)?\*\*\s*Ф([234])\b[^*\n]{0,60}\*\*[^*\n]{0,60}|#+\s*Ф([234])\b[^*\n]{0,60})$")
_MAIN_RE = re.compile(r"^\s*\**\s*Главн(?:ое|ая фаза)\s*\**\s*[—–:-]\s*\**\s*Ф([234])", re.I)
_TITLE_LINE_RE = re.compile(r"^\s*(?:\d+[.)]\s+|[-*]\s+\*\*|\*\*|(?:Приём|Прием)\s*\d)", re.I)
_RESERVE_RE = re.compile(r"^\s*(?:[-*]\s+)?\**\s*Главный резерв(?: роста)?\s*\**\s*[:—–-]\s*\**\s*(.*)$", re.I)
_CONS = ("мешает", "минус", "не получается", "тормоз", "слаб")
_LABEL_RE = re.compile(r"^(получается|мешает|плюсы?|минусы?|не получается|сильн\w*(?:\s+сторон\w*)?"
                       r"|слаб\w*(?:\s+(?:сторон|мест)\w*)?|тормоз\w*)\s*[:—–-]\s*(.*)$", re.I)
_TIP_PREFIX_RE = re.compile(r"^(?:\d+[.)]\s*|[-*]\s+)?(?:\*\*)?\s*(?:Приём|Прием)\s*\d*\s*[.:—–-]\s*", re.I)


def _tip_title(line: str) -> dict:
    """«**Приём 1. Заголовок.** пояснение» / «1. **Заголовок** пояснение» → title + desc."""
    t = line.strip()
    t = re.sub(r"^(?:\d+[.)]|[-*])\s+", "", t)
    m = _TIP_PREFIX_RE.match(t)
    if m:
        t = ("**" if m.group(0).count("**") else "") + t[m.end():]
    b = _BOLD_LEAD_RE.match(t)
    if b:
        return {"title": b.group(1).strip(), "desc": b.group(2).strip()}
    return {"title": t.replace("**", "").strip(), "desc": ""}


def _tips(body: str) -> (str, List[dict]):
    """Вердикт до первого приёма и приёмы с примерами.

    Приём — строка «Пример (Имя): …»; заголовок приёма — непустая строка прямо
    перед ней. Всё до первого приёма (включая списки причин) — вердикт.
    """
    lines = body.splitlines()
    tips: List[dict] = []
    first = len(lines)
    prev_end = -1
    phase = None
    used = set()
    for i, line in enumerate(lines):
        ph = _PHASE_LINE_RE.match(line)
        if ph:
            # «**Ф3**» — подзаголовок группы приёмов: дальше приёмы этой фазы
            phase = "f" + (ph.group(1) or ph.group(2))
            first = min(first, i)
            prev_end = i
            continue
        if _MAIN_RE.match(line) and len(line.strip()) < 60:
            first = min(first, i)
            prev_end = i
            continue
        ex = _EXAMPLE_RE.match(line)
        if not ex:
            continue
        parsed = _parse_example(ex.group(1), ex.group(2))
        # Абзац прямо над примером; заголовок приёма — первая «заголовочная» строка в нём
        j = i - 1
        while j > prev_end and not lines[j].strip():
            j -= 1
        para = []
        while j > prev_end and lines[j].strip():
            para.insert(0, j)
            j -= 1
        tip = {"title": "", "desc": ""}
        start = i
        for k, idx in reversed(list(enumerate(para))):
            if _TITLE_LINE_RE.match(lines[idx]):
                tip = _tip_title(lines[idx])
                extra = " ".join(lines[x].strip() for x in para[k + 1:])
                tip["desc"] = " ".join(x for x in (tip["desc"], extra) if x)
                start = idx
                break
        first = min(first, start)
        tip["phase"] = phase
        if parsed:
            tip["example"] = parsed
        else:
            tip["desc"] = " ".join(x for x in (tip["desc"], line.strip()) if x)
        tip["_at"] = start
        tips.append(tip)
        used.update(range(start, i + 1))
        prev_end = i
    # Нумерованный приём без строки «Пример» — тоже карточка (иначе пропал бы со страницы)
    # Только формат промпта «1. **Приём.**» и только внутри блока фаз — не нумерованные причины вердикта
    phase, after_reserve = None, False
    for i, line in enumerate(lines):
        ph = _PHASE_LINE_RE.match(line)
        if ph:
            phase = "f" + (ph.group(1) or ph.group(2))
        elif _RESERVE_RE.match(line):
            after_reserve = True
        elif ((phase and re.match(r"^\s*\d+[.)]\s+\*\*", line))
              or (after_reserve and re.match(r"^\s*\d+[.)]\s+\S", line))) and i not in used:
            tip = _tip_title(line)
            extra = []
            for nxt in lines[i + 1:]:
                if (not nxt.strip() or _ITEM_RE.match(nxt) or _PHASE_LINE_RE.match(nxt)
                        or _EXAMPLE_RE.match(nxt) or _MAIN_RE.match(nxt)):
                    break
                extra.append(nxt.strip())
            tip["desc"] = " ".join(x for x in [tip["desc"]] + extra if x)
            tip.update(phase=phase, _at=i)
            tips.append(tip)
            first = min(first, i)
    tips.sort(key=lambda t: t.pop("_at"))
    verdict = [l for l in lines[:first]]
    # Хвост вида «Приёмы для Ф4:» / «Практический вывод — 2–3 приёма:» — подпись к карточкам
    tail = lambda l: l.replace("*", "").strip()  # «**Приёмы:**» — та же подпись
    while verdict and (not tail(verdict[-1]) or (tail(verdict[-1]).endswith(":") and "приём" in verdict[-1].lower())
                       or tail(verdict[-1]).rstrip(":").lower().startswith(("приёмы", "приемы"))):
        verdict.pop()
    if not tips:
        # Приёмы без примеров: нумерованный список после вердикта
        return "\n".join(lines).strip(), []
    return "\n".join(verdict).strip(), tips


_BAD_LABELS = ("проваливается", "не получ", "провал", "недоработ", "мешает")
_BAD_WORDS = r"(?:Проваливается|Не получается|Недоработка|Провал|Мешает)"
_SPLIT_BAD_RE = re.compile(r"(?<=[.!?»)])\s+(?=" + _BAD_WORDS + r"\b)")
_OK_LABEL_RE = re.compile(r"^Получается\s*[:—–-]\s*")


def _phase_notes(body: str) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    cur = None
    cap = lambda t: t[:1].upper() + t[1:]

    def label_body(text):
        # Метку «Получается:» снимаем, но двоеточие дальше в тексте («держит троих: …») — часть фразы
        head, sep, tail = text.partition(":")
        return cap(tail.strip() if sep and len(head) <= 25 else text)

    for line in body.splitlines():
        plain = re.sub(r"^\s*[-*]\s+", "", line)
        m = _PHASE_HEAD_RE.match(plain)
        if m:
            cur = out.setdefault("f" + m.group(1), {"ok": "", "bad": ""})
            # Абзац сразу после заголовка без пунктов: «**Ф2 …** Дошли… Получается… Проваливается…»
            after = re.sub(r"^\s*\*\*.*?\*\*\s*[.:—–-]?\s*", "", plain).strip()
            parts = _SPLIT_BAD_RE.split(after, maxsplit=1)
            if len(parts) == 2:
                ok = parts[0].strip()
                ok_sents = re.split(r"(?<=[.!?])\s+", ok, maxsplit=1)
                if re.match(r"(?i)дошл", ok_sents[0]):
                    ok = ok_sents[1].strip() if len(ok_sents) == 2 else ""  # первое предложение — счёт, не итог
                cur["ok"] = cap(_OK_LABEL_RE.sub("", ok))
                cur["bad"] = cap(re.sub("^" + _BAD_WORDS + r"\w*\s*[:—–-]?\s*", "", parts[1].strip()))
            continue
        item = _ITEM_RE.match(line)
        if cur is None or not item:
            continue
        text = item.group(1).replace("**", "").strip()
        low = text.lower()
        # Несколько пунктов одного вида — склеиваем, а не берём последний
        if low.startswith(_BAD_LABELS):
            cur["bad"] = " ".join(x for x in (cur["bad"], label_body(text)) if x)
        elif low.startswith("получ"):
            cur["ok"] = " ".join(x for x in (cur["ok"], label_body(text)) if x)
    return out


def _verdict_parts(rest: str) -> dict:
    """«- Получается: …» / «- Мешает: …» / «Главный резерв роста: …» → части вердикта.

    Метка снимается, только если заголовок пункта целиком — метка («Мешает в основном Ф3: …»
    остаётся пунктом как есть). Чего не узнали — остаётся в «rest» и показывается текстом.
    """
    out = {"pros": [], "cons": [], "reasons": [], "reserve": "", "rest": ""}
    left = []
    cur = None    # корзина для подпунктов после метки без текста («- Получается:»)
    last = None   # (список, индекс) — куда приклеить продолжение многострочного пункта
    for line in rest.splitlines():
        r = _RESERVE_RE.match(line)
        if r and r.group(1).strip():
            out["reserve"] = r.group(1).replace("**", "").strip()
            cur = last = None
            continue
        item = _ITEM_RE.match(line)
        if not item:
            if line.strip() and last:
                lst, i = last
                lst[i] = (lst[i] + " " + line.replace("**", "").strip()).strip()
            else:
                left.append(line)
                last = None
            continue
        text = item.group(1).replace("**", "").strip()
        m = _LABEL_RE.match(text)
        if m:
            bucket = out["cons"] if m.group(1).lower().startswith(_CONS) else out["pros"]
            body = m.group(2).strip()
            cur = None if body else bucket
            if not body:
                last = None
                continue
        else:
            bucket, body = (cur if cur is not None else out["reasons"]), text
        bucket.append(body)
        last = (bucket, len(bucket) - 1)
    if not (out["pros"] or out["cons"] or out["reserve"]):
        # Старый формат — без меток: показываем как есть
        return {"pros": [], "cons": [], "reasons": [], "reserve": "", "rest": rest}
    out["rest"] = "\n".join(left).strip()
    cap = lambda t: t[:1].upper() + t[1:]
    for k in ("pros", "cons", "reasons"):
        out[k] = [cap(x) for x in out[k] if x]
    out["reserve"] = cap(out["reserve"])
    return out


_CRIT_KEYS = (("тип личн", None), ("эмоц", "emotion"), ("человеч", "human"), ("переход к личн", "human"),
              ("личност", "human"), ("реакц", "reactions"), ("баланс", "balance"), ("финал", "finale"))
_CRIT_LEAD_RE = re.compile(r"^\s*(?:[-*]\s+)?\*\*(.+?)\*\*\s*[.:—–-]?\s*(.*)$", re.S)


def _criteria(body: str) -> List[dict]:
    """«**Эмоциональность.** текст» → [{label, key, text}]; «Тип личности» — не критерий оценки."""
    out: List[dict] = []
    # Блок — от строки «**Метка.**» (абзац или пункт списка) до следующей такой строки
    blocks: List[str] = []
    for line in body.splitlines():
        if _CRIT_LEAD_RE.match(line):
            blocks.append(line.strip())
        elif blocks and line.strip():
            blocks[-1] += "\n" + line.rstrip()  # подпункты сохраняем — текст выводится как markdown
    for para in blocks:
        m = _CRIT_LEAD_RE.match(re.sub(r"^\s*[-*]\s+", "", para))
        if not m:
            continue
        label = m.group(1).strip().rstrip(".:")
        low = label.lower()
        key = next((k for pre, k in _CRIT_KEYS if low.startswith(pre)), None)
        text = m.group(2).strip()
        # Список сразу после строки markdown не распознаёт — нужна пустая строка
        text = re.sub(r"(?m)^(?!\s*[-*]\s)(.+)\n(?=\s*[-*]\s)", r"\1\n\n", text)
        if key and text:
            out.append({"label": label, "key": key, "text": text})
    return out


def _top(body: str) -> Dict[str, str]:
    """«1. **Имя (7.8)** — почему» → {имя: почему}."""
    out = {}
    for line in body.splitlines():
        m = re.match(r"^\s*\d+[.)]\s+\*\*(.+?)\*\*\s*[—–:-]?\s*(.*)$", line)
        if m:
            name = re.sub(r"\s*\(.*?\)\.?\s*$", "", m.group(1)).strip().rstrip(".")
            out[name] = m.group(2).strip()
    return out


def parse_group_md(md: str) -> dict:
    md = md or ""
    secs = _sections(md)
    level, intro = None, ""
    for para in re.split(r"\n\s*\n", md):
        # Заголовок или таблица без пустой строки перед ними — уже не вступление
        para = "\n".join(re.split(r"\n(?=\s*[#|])", para)[:1])
        m = _LEVEL_RE.search(para.replace("\n", " "))
        if m:
            try:
                level = float(m.group(1).replace(",", "."))
            except ValueError:
                level = None
            intro = m.group(2).strip()
            intro = intro[:1].upper() + intro[1:]
            break
    vbody = _find(secs, "Общий вердикт")
    mm = next((m for m in map(_MAIN_RE.match, vbody.splitlines()) if m), None)
    verdict, tips = _tips(vbody)
    lead, rest = "", verdict
    first_line = verdict.split("\n", 1)[0]
    if verdict and not _ITEM_RE.match(first_line):
        # Конец предложения — знак и затем заглавная буква/кавычка/цифра: «т. е.» не режем
        m = re.match(r"(.+?[.!?])(?:\s+(?=[А-ЯЁA-Z«\"(\d])|$)(.*)", first_line)
        if m and len(m.group(1)) <= 200:
            lead = m.group(1)
            rest = (m.group(2) + verdict[len(first_line):]).strip()
    # Список сразу после абзаца Markdown не распознаёт — нужна пустая строка
    parts = _verdict_parts(rest)
    rest = re.sub(r"(?m)^(?!\s*(?:\d+[.)]|[-*])\s)(.+)\n(?=\s*(?:\d+[.)]|[-*])\s)", r"\1\n\n", parts.pop("rest"))
    return {
        **parts,
        "verdict_lead": lead,
        "verdict_rest": rest,
        "level": level,
        "intro": intro,
        "verdict": verdict,
        "tips": [t for t in tips if t.get("title") or t.get("example")],
        "main_phase": ("f" + mm.group(1)) if mm else None,
        "strengths": _bullets(_find(secs, "Сильные стороны")),
        "weaknesses": _bullets(_find(secs, "Слабые стороны")),
        "phase_notes": _phase_notes(_find(secs, "Фазы продажника")),
        "criteria": _criteria(_find(secs, "Разбор по ключевым")),
        "top_why": _top(_find(secs, "Топ диалогов")),
    }


def _norm_text(t: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", (t or "").lower().replace("ё", "е")).split())


_MSG_HEAD_RE = re.compile(r"^\s*\[[^\]]*\]\s*[^:\n]{1,120}:\s*", re.M)


def _quote_found(quote: str, corpus: str) -> bool:
    """Цитата есть в переписках: каждый кусок между «» и «…» найден в тексте.

    Пересказ («ушёл в тему вахт», «(ответа не было)») в кавычки не взят и целиком в тексте не встречается."""
    parts = re.findall(r"«([^«»]+)»", quote) or [quote]
    checked = False
    for part in parts:
        for frag in re.split(r"…|\.\.\.", part):
            n = _norm_text(frag)
            if not n:
                continue
            checked = True
            if f" {n} " not in corpus:
                return False
    return checked


def _frag_positions(quote: str, text: str) -> List[int]:
    """Где в нормализованном тексте встречается первый кусок цитаты (между «» и «…»)."""
    for part in re.findall(r"«([^«»]+)»", quote) or [quote]:
        for frag in re.split(r"…|\.\.\.", part):
            n = _norm_text(frag)
            if n:
                needle = f" {n} "
                pos, out = text.find(needle), []
                while pos >= 0:
                    out.append(pos)
                    pos = text.find(needle, pos + 1)
                return out
    return []


def _said_before(first: str, second: str, texts: List[str]) -> bool:
    """Реплика first идёт раньше second хотя бы в одной переписке.

    «собеседник: X → оператор: Y» читается как «на X оператор ответил Y». Модель порой ставит
    в X реакцию собеседника на Y («А ты женат?» → «Не хочу обсуждать личное») — порядок наоборот."""
    for t in texts:
        a, b = _frag_positions(first, t), _frag_positions(second, t)
        if a and b and min(a) < max(b):
            return True
    return False


def drop_unverified_examples(md: str, transcripts: List[str]) -> (str, int):
    """Строку «Пример (…): собеседник: «…» → оператор: «…» → лучше: «…»» убираем, если цитаты
    собеседника или оператора нет в текстах переписок (модель подставила пересказ вместо цитаты)
    или реплика собеседника идёт уже после ответа оператора. Совет остаётся — без примера."""
    # Метки «[дата] Имя:» убираем — цитата из нескольких сообщений подряд читается сплошным текстом
    # Пометка «[вложение без текста]» — не текст переписки: цитатой быть не может
    texts = [" " + _norm_text(strip_marks(_MSG_HEAD_RE.sub("", t or ""))) + " " for t in transcripts]
    corpus = " " + _norm_text(" ".join(strip_marks(_MSG_HEAD_RE.sub("", t or "")) for t in transcripts)) + " "
    if not corpus.strip():
        return md, 0
    # Кто сказал — для примера с одной репликой: порядок реплик там не проверить, а чужая фраза
    # под подписью «оператор:» вводит в заблуждение
    said = {"was": [], "client": []}
    for t in transcripts:
        for _ts, author, text in parse_messages(t or ""):
            said["was" if author.startswith("Оператор") else "client"].append(strip_marks(text))
    said = {k: " " + _norm_text(" ".join(v)) + " " for k, v in said.items()}
    out, dropped = [], 0
    for line in (md or "").splitlines():
        m = _EXAMPLE_RE.match(line)
        ex = _parse_example(m.group(1), m.group(2)) if m else None
        # «оператор: … → собеседник: …» — пример наоборот: реакция собеседника на реплику оператора
        if ex:
            first, second = (ex["was"], ex["client"]) if ex["op_first"] else (ex["client"], ex["was"])
        else:
            first = second = ""
        wrong_order = bool(first and second) and not _said_before(first, second, texts)
        role = "was" if ex and ex["was"] else "client"
        wrong_author = bool(ex) and bool(first) != bool(second) and any(v.strip() for v in said.values()) \
            and not _quote_found(ex[role], said[role])
        if ex and (wrong_author or any(q and not _quote_found(q, corpus) for q in (ex["client"], ex["was"])) or wrong_order):
            dropped += 1
            continue
        out.append(line)
    return "\n".join(out), dropped


def no_dash_in_better(md: str) -> str:
    """В «лучше: «…»» примеров тире заменяем запятой — в чате их не печатают (как и в разборах)."""
    def fix(m):
        t = re.sub(r"\s*[—–]\s*|\s+-\s+", ", ", m.group(2))
        t = re.sub(r",\s*([,.!?)»])", r"\1", re.sub(r"«\s*,\s*", "«", t))
        return m.group(1) + t
    out = []
    for line in (md or "").splitlines():
        if _EXAMPLE_RE.match(line):
            line = re.sub(r"(лучше:\**\s*)(.*)$", fix, line, flags=re.I)
        out.append(line)
    return "\n".join(out)


def drop_copied_better(md: str) -> (str, int):
    """Пример по возражению, где «лучше» — почти та же фраза оператора с приставкой: довода нет,
    «лучше» убираем, пример (собеседник → оператор) остаётся."""
    out, n = [], 0
    for line in (md or "").splitlines():
        m = _EXAMPLE_RE.match(line)
        ex = _parse_example(m.group(1), m.group(2)) if m else None
        if (ex and not ex["op_first"] and ex["better"] and ex["was"] and OBJECTION.search(ex["client"] or "")
                and copies_reply(ex["was"], ex["better"])):
            cut = re.sub(r"\s*→\s*\**\s*лучше\s*\**\s*:.*$", "", line, flags=re.I)
            if cut != line:
                line, n = cut, n + 1
        out.append(line)
    return "\n".join(out), n


PHASE_KEYS = ("f2", "f3", "f4")


def funnel(results: list) -> List[dict]:
    """Воронка фаз по разборам: сколько дошли до фазы и с каким статусом."""
    rows = []
    for k in PHASE_KEYS:
        cnt = {"achieved": 0, "partial": 0, "failed": 0, "reached": 0}
        for r in results:
            ph = (r.get("ai_data") or {}).get("phases") if isinstance(r.get("ai_data"), dict) else None
            st = ((ph or {}).get(k) or {}).get("status")
            if st in ("achieved", "partial", "failed"):
                cnt["reached"] += 1
                cnt[st] += 1
        rows.append({"key": k, **cnt})
    return rows


def summary_staleness(summary: Optional[dict], results: list, history: Optional[list] = None,
                      usable=None) -> Optional[dict]:
    """Сводка устарела: после неё пересоздавали разборы или изменилось число готовых разборов.

    summary — строка llm_group_summaries; results — переписки группы с ai_state/ai_meta (main._attach_ai);
    history — последние сводки группы (get_group_history), новые первыми.
    Время разбора — created_at в llm_qualitative_json (ставится при сохранении готового разбора).
    Разборы без даты не считаем: неизвестно — значит без плашки.
    usable(r) — тот же отбор разборов, что у сборщика сводки (main._summary_usable):
    у продажника разбор без фаз в сводку не идёт — не считаем и его.
    """
    if not summary or not summary.get("content_md"):
        return None
    # created_at строки сдвигается при статусе running/error — тогда время сводки берём из истории
    at = summary.get("created_at") if summary.get("status") == "done" else None
    if not at:
        at = next((h.get("created_at") for h in history or []
                   if h.get("content_md") == summary.get("content_md")), None)
    done = {}
    for r in results or []:
        meta = r.get("ai_meta") or {}
        if r.get("ai_state") == "done" and r.get("analysis_id") and (usable is None or usable(r)):
            done[r["analysis_id"]] = meta.get("created_at")
    updated = sum(1 for ts in done.values() if at and ts and ts > at)
    # Отметку «промежуточная» меняли после сводки — в ней диалог учтён по-старому
    marked = sum(1 for r in results or [] if at and r.get("interim_at") and r["interim_at"] > at)
    n_then = summary.get("n")
    # Сравниваем только с готовыми разборами: сводка собирается из них, а переписка без
    # разбора (нет текста, ошибка ИИ) в неё не попадает — иначе плашка висела бы вечно
    # Пока разбор пересоздаётся, он не «готов» — число не сравниваем, чтобы не мигать плашкой
    running = any(r.get("ai_state") == "running" or r.get("ai_pending") == "running" for r in results or [])
    changed = isinstance(n_then, int) and not running and n_then != len(done)
    if not updated and not changed and not marked:
        return None
    out = {"updated": updated, "n_then": n_then, "n_now": len(done), "changed": changed}
    if marked:
        out["marked"] = marked
    return out
