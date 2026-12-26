"""О каких переписках пункт сводки: имена собеседников в тексте ИИ (в любом падеже) → сами переписки.

Неверная ссылка хуже отсутствующей: сверяем с точными падежными формами имени, а не «основа + что угодно»
(иначе «Тон ровный» — это Тоня, «Люди» — Люда); имя, подходящее двум перепискам, и имя с чужой фамилией
не привязываем. Имена внутри цитат не считаем: там могут быть посторонние. Ещё одно доказательство —
сама цитата, если она нашлась ровно в одной переписке."""
import re
from typing import Callable, Dict, List, Set

_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_GENERIC = {"собеседник", "оператор", "продажник", "набивщик", "клиент", "имени", "без", "имя", "vk", "вк", "tg", "pdf"}
# Обычные слова, с которых начинаются пункты: имя это только рядом со вторым словом того же имени («Вера Котова»)
_COMMON = {"вера", "веры", "вере", "веру", "верой", "надежда", "надежды", "любовь", "тема", "темы", "теме", "тему",
           "темой", "мир", "мира", "миру", "живой", "живая", "живого", "белый", "белая", "черный", "новый", "новая",
           "тая", "лев", "роза", "майя", "воля", "добрый", "добрая", "теплый", "теплая", "ровный", "мягкий", "сухой"}
QUOTE_ALONE = 5     # цитата от 5 слов, найденная ровно в одной переписке, — доказательство и рядом с именами
QUOTE_MIN = 3       # 3–4 слова — только если имён в пункте нет


def _low(s: str) -> str:
    return s.lower().replace("ё", "е")


def _forms(token: str) -> Set[str]:
    """Падежные формы имени или фамилии (единственное число)."""
    t = _low(token)
    if not re.fullmatch(r"[а-я]+", t):
        return {t}
    b1, b2 = t[:-1], t[:-2]
    add = lambda b, ends: {b + e for e in ends.split()}
    out = {t}
    if t.endswith("ий"):                    # Григорий → Григория; Лиманский → Лиманского
        out |= add(b1, "я ю ем и") | add(b2, "ого его ому ему им ом ем")
    elif t.endswith(("ый", "ой")):
        out |= add(b2, "ого ому ым им ом")
    elif t.endswith(("ая", "яя")) and len(t) > 4:
        out |= add(b2, "ой ую ей юю")
    elif t.endswith("й"):
        out |= add(b1, "я ю ем е")
    elif t.endswith("ь"):
        out |= add(b1, "я ю ем е и ью")
    elif t.endswith("а"):
        out |= add(b1, "е у ой") | add(b1, "и ей" if b1[-1:] in "гкхжшчщц" else "ы")
    elif t.endswith("я"):
        out |= add(b1, "и е ю ей")
    elif t[-1] not in "оеиуыэю":
        bases = [t]
        m = re.match(r"^(.*[бвгджзклмнпрстфхцчшщ])[ео]([лкц])$", t)     # Павел → Павла
        if m and len(m.group(1)) > 1:
            bases.append(m.group(1) + m.group(2))
        for b in bases:
            out |= add(b, "а у ом ем е")
        if t.endswith(("ов", "ев", "ин", "ын")):
            out.add(t + "ым")
    return out


def _split_quotes(text: str):
    """(текст с пробелами вместо цитат, [цитаты верхнего уровня]). Понимает «…» с вложенными, "…" и „…“."""
    out, quotes, buf, depth, close = [], [], [], 0, ""
    for ch in text:
        if not depth:
            if ch in "«„\"":
                depth, close, buf = 1, {"«": "»", "„": "“", "\"": "\""}[ch], []
                out.append("|")             # граница: слова по разные стороны цитаты — не соседи
            else:
                out.append(ch)
            continue
        if ch == "«" and close == "»":
            depth += 1
        elif ch == close:
            depth -= 1
            if not depth:
                quotes.append("".join(buf))
                out.append("|")
                continue
        buf.append(ch)
    if depth:                               # незакрытая кавычка — дальше имён не ищем
        quotes.append("".join(buf))
    return "".join(out), quotes


def _norm(s: str) -> str:
    return " ".join(re.findall(r"[0-9a-zа-я]+", _low(s)))


def _named(text: str, chats: List[dict]):
    """([id упомянутых], {id тех, на кого указывает неоднозначное имя})."""
    forms = {c["id"]: [_forms(t) for t in _WORD.findall(c["name"] or "") if len(t) >= 2 and _low(t) not in _GENERIC]
             for c in chats}
    runs, end = [], -9                      # подряд идущие слова с заглавной через один пробел
    for m in _WORD.finditer(text):
        if m.group(0)[0].isupper():
            if m.start() - end == 1 and text[end] == " ":
                runs[-1].append(_low(m.group(0)))
            else:
                runs.append([_low(m.group(0))])
            end = m.end()
    found, unsure = [], set()
    for run in runs:
        cands = [{cid for cid, fs in forms.items() if any(w in f for f in fs)} for w in run]
        i = 0
        while i < len(run):
            cur, n = cands[i], 1
            if not cur:
                i += 1
                continue
            while i + n < len(run) and cur & cands[i + n]:
                cur, n = cur & cands[i + n], n + 1
            nxt = run[i + n] if i + n < len(run) else ""
            if len(nxt) > 2 and nxt not in _GENERIC:    # имя с чужой фамилией — не наш человек («Магомед Д» — наш)
                i += n + 1
                continue
            if n > 1 or run[i] not in _COMMON:
                if len(cur) == 1:
                    found += [c for c in cur if c not in found]
                else:
                    unsure |= cur
            i += n
    return found, unsure


def chats_in_text(text: str, chats: List[dict], texts: Callable[[], Dict[int, str]] = None) -> List[dict]:
    """[{id, name}] переписок, о которых говорит пункт. chats — [{id, name}] этой загрузки,
    texts — функция, отдающая {id: текст переписки} (зовём, только если в пункте есть подходящая цитата)."""
    plain, quotes = _split_quotes(str(text or "").replace("**", ""))
    found, unsure = _named(plain, chats)
    least = QUOTE_ALONE if found else QUOTE_MIN
    quotes = [q for q in map(_norm, quotes) if len(q.split()) >= least]
    if quotes and texts:
        hay = {cid: f" {_norm(t)} " for cid, t in (texts() or {}).items()}
        for q in quotes:
            hits = [c["id"] for c in chats if f" {q} " in hay.get(c["id"], "")]
            if unsure and not found:        # «Дмитрию на «…»» — цитата выбирает, который из Дмитриев
                hits = [h for h in hits if h in unsure]
            if len(hits) == 1 and hits[0] not in found:
                found.append(hits[0])
    names = {c["id"]: c["name"] for c in chats}
    return [{"id": i, "name": names[i]} for i in found]


def group_refs(parsed: dict, chats: List[dict], texts: Callable[[], Dict[int, str]] = None) -> Dict[str, List[dict]]:
    """{текст пункта: [переписки]} для пунктов сводки группы (group_view.parse_group_md)."""
    points = [x for k in ("pros", "cons", "reasons", "strengths", "weaknesses") for x in (parsed.get(k) or [])]
    points += [n[k] for n in (parsed.get("phase_notes") or {}).values() if isinstance(n, dict)
               for k in ("ok", "bad") if n.get(k)]
    out = {}
    for x in points:
        if isinstance(x, str):
            hit = chats_in_text(x, chats, texts)
            if hit:
                out[x] = hit
    return out
