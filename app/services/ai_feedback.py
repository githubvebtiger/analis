"""«Не согласен»: споры пользователей с выводами ИИ в отчёте.

Пункт отчёта узнаём по хешу «тип + нормализованный текст»: пересозданный разбор
с новыми формулировками споров не наследует, а старые споры остаются в админке
с пометкой «пункт уже не в отчёте». Текст пункта собирается одной функцией
(item_text) и в шаблоне, и при проверке на сервере — иначе хеши разойдутся.
"""
import hashlib
import re
from typing import Dict, Iterable, List, Optional, Tuple

# Пункты разбора одной переписки и сводки группы
CHAT_TYPES = ("strength", "weakness", "signal", "rewrite", "slip", "phase_win", "phase_fail")
GROUP_TYPES = ("g_strength", "g_weak", "tip", "g_main")

TYPE_LABELS = {
    "strength": "Разбор · что хорошо",
    "weakness": "Разбор · что мешает",
    "signal": "Разбор · что оператор пропустил",
    "rewrite": "Разбор · фраза, которую стоит переписать",
    "slip": "Разбор · ошибка в легенде",
    "phase_win": "Разбор · фаза: получилось",
    "phase_fail": "Разбор · фаза: не получилось",
    "g_strength": "Сводка · сильная сторона",
    "g_weak": "Сводка · что мешает результату",
    "tip": "Сводка · совет оператору",
    "g_main": "Сводка · главное, что улучшить",
}

# outdated — «закрыт как устаревший»: пункта уже нет в пересозданном отчёте, решения по существу нет
STATUS_LABELS = {"open": "открыт", "accepted": "принят", "rejected": "отклонён", "outdated": "устарел"}

MAX_COMMENT = 1000


def _q(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    return s if s.startswith("«") else f"«{s}»"


def item_text(item_type: str, obj) -> str:
    """Текст пункта для админки и хеша: строка как есть, карточка — цитата + вывод ИИ."""
    if isinstance(obj, str):
        return obj.strip()
    if not isinstance(obj, dict):
        return str(obj or "").strip()
    g = lambda k: str(obj.get(k) or "").strip()
    if item_type == "signal":
        parts = [_q(g("quote")), g("note")]
    elif item_type == "rewrite":
        parts = [_q(g("original")) + (" → " + _q(g("suggested") or g("improved")) if (g("suggested") or g("improved")) else ""),
                 g("why")]
    elif item_type == "slip":
        parts = [_q(g("quote") or g("op_text")), g("note")]
    elif item_type == "tip":
        parts = [g("title"), g("desc")]
    else:
        parts = [g("text")]
    return " — ".join(p for p in parts if p)


def _norm(t: str) -> str:
    return " ".join((t or "").lower().replace("ё", "е").split())


def item_hash(item_type: str, text: str) -> str:
    return hashlib.sha1(f"{item_type}\n{_norm(text)}".encode("utf-8")).hexdigest()


def chat_items(d: Optional[dict]) -> List[Tuple[str, object]]:
    """Все спорные пункты разбора переписки: (тип, объект как в шаблоне)."""
    if not isinstance(d, dict):
        return []
    out: List[Tuple[str, object]] = []
    lst = lambda v: v if isinstance(v, list) else []
    for s in lst(d.get("strengths")):
        out.append(("strength", s))
    for s in lst(d.get("weaknesses")):
        out.append(("weakness", s))
    for s in lst(d.get("missed_signals")):
        out.append(("signal", s))
    for r in lst(d.get("recommendations")):
        if isinstance(r, dict) and (r.get("kind") or "rewrite") == "rewrite":
            out.append(("rewrite", r))
    for s in lst(d.get("legend_slips")):
        out.append(("slip", s))
    ph = d.get("phases") if isinstance(d.get("phases"), dict) else {}
    for k in ("f2", "f3", "f4"):
        f = ph.get(k) if isinstance(ph.get(k), dict) else {}
        for w in lst(f.get("wins")):
            out.append(("phase_win", w))
        for x in lst(f.get("fails")):
            out.append(("phase_fail", x))
    return out


def group_items(parsed: Optional[dict]) -> List[Tuple[str, object]]:
    """Спорные пункты сводки группы (parse_group_md)."""
    if not isinstance(parsed, dict):
        return []
    out: List[Tuple[str, object]] = []
    for x in (parsed.get("pros") or []) + (parsed.get("strengths") or []):
        out.append(("g_strength", x))
    for x in (parsed.get("cons") or []) + (parsed.get("weaknesses") or []):
        out.append(("g_weak", x))
    for t in parsed.get("tips") or []:
        out.append(("tip", t))
    if parsed.get("reserve"):
        out.append(("g_main", parsed["reserve"]))
    return out


def hashes_of(items: Iterable[Tuple[str, object]]) -> set:
    return {item_hash(t, item_text(t, o)) for t, o in items}


def _keep(item_type: str, hidden: set):
    return lambda o: item_hash(item_type, item_text(item_type, o)) not in hidden


def strip_hidden_chat(d: dict, hidden: set) -> dict:
    """Копия разбора без скрытых после спора пунктов (для не-админов и выгрузок).

    fb_stripped — какие списки похудели: пустой список тогда показываем «—», а не
    «Ничего не мешает» — это был бы вывод ИИ, который пользователь как раз оспорил."""
    if not hidden or not isinstance(d, dict):
        return d
    d = dict(d)
    stripped = set()

    def cut(key, t, items):
        kept = [o for o in items if _keep(t, hidden)(o)]
        if len(kept) != len(items):
            stripped.add(key)
        return kept

    removed_quotes = set()
    for key, t in (("strengths", "strength"), ("weaknesses", "weakness"),
                   ("missed_signals", "signal"), ("legend_slips", "slip")):
        if isinstance(d.get(key), list):
            if key == "missed_signals":
                removed_quotes = {_norm(s.get("quote")) for s in d[key]
                                  if isinstance(s, dict) and s.get("quote") and not _keep(t, hidden)(s)}
            d[key] = cut(key, t, d[key])
    # Цитата скрытого «пропущенного» не должна всплыть в «Удачных фразах»
    if removed_quotes:
        if isinstance(d.get("keep_phrases"), list):
            d["keep_phrases"] = [k for k in d["keep_phrases"] if not (
                isinstance(k, dict) and _norm(k.get("quote") or k.get("original")) in removed_quotes)]
        if isinstance(d.get("recommendations"), list):
            d["recommendations"] = [r for r in d["recommendations"] if not (
                isinstance(r, dict) and r.get("kind") == "leave" and _norm(r.get("original")) in removed_quotes)]
    if isinstance(d.get("recommendations"), list):
        recs = d["recommendations"]
        d["recommendations"] = [r for r in recs
                                if not (isinstance(r, dict) and (r.get("kind") or "rewrite") == "rewrite")
                                or _keep("rewrite", hidden)(r)]
        if len(d["recommendations"]) != len(recs):
            stripped.add("recommendations")
    if isinstance(d.get("phases"), dict):
        ph = dict(d["phases"])
        for k in ("f2", "f3", "f4"):
            if isinstance(ph.get(k), dict):
                f = dict(ph[k])
                if isinstance(f.get("wins"), list):
                    f["wins"] = cut("phases", "phase_win", f["wins"])
                if isinstance(f.get("fails"), list):
                    f["fails"] = cut("phases", "phase_fail", f["fails"])
                ph[k] = f
        d["phases"] = ph
    d["fb_stripped"] = sorted(stripped)
    return d


def strip_hidden_group(parsed: dict, hidden: set) -> None:
    """Убрать из разобранной сводки скрытые пункты (на месте; parse_group_md отдаёт свежий dict).

    fb_tip_phases — фазы, где скрыли советы: там не пишем «явных ошибок не видно»."""
    if not hidden or not isinstance(parsed, dict):
        return
    tips_before = list(parsed.get("tips") or [])
    for key, t in (("pros", "g_strength"), ("strengths", "g_strength"),
                   ("cons", "g_weak"), ("weaknesses", "g_weak"), ("tips", "tip")):
        if isinstance(parsed.get(key), list):
            parsed[key] = [o for o in parsed[key] if _keep(t, hidden)(o)]
    parsed["fb_tip_phases"] = sorted({t.get("phase") or "" for t in tips_before
                                      if isinstance(t, dict) and not _keep("tip", hidden)(t)})
    if parsed.get("reserve") and not _keep("g_main", hidden)(parsed["reserve"]):
        parsed["reserve"] = ""


def _plain(s) -> str:
    return _norm(re.sub(r"[*_`]", "", str(s or "")))


def strip_hidden_group_md(md: str, hidden: set) -> str:
    """Markdown сводки без скрытых пунктов — для выгрузок и полного текста на странице.

    Пункты разбираются из md (parse_group_md), а строки ищем обратно: пункт сводки —
    строка списка (с меткой «Получается:» и т. п.), «Главный резерв роста: …» или
    заголовок приёма с пояснением и строкой «Пример (…)». Многострочный пункт парсер
    склеивает — продолжение убираем, пока набранный текст короче пункта."""
    if not hidden or not md:
        return md
    from .group_view import (parse_group_md, _ITEM_RE, _LABEL_RE, _RESERVE_RE, _EXAMPLE_RE,
                             _PHASE_LINE_RE)
    targets = [(t, o) for t, o in group_items(parse_group_md(md)) if item_hash(t, item_text(t, o)) in hidden]
    if not targets:
        return md
    lines = md.splitlines()
    drop = set()

    def body_of(line: str) -> str:
        m = _ITEM_RE.match(line)
        if not m:
            return ""
        text = m.group(1).replace("**", "").strip()
        lab = _LABEL_RE.match(text)
        return _plain(lab.group(2) if lab else text)

    for t, o in targets:
        if t == "tip":
            needle = _plain(o.get("title") or o.get("desc") or "")
            for i, line in enumerate(lines):
                if i in drop or not needle or not (_ITEM_RE.match(line) or line.lstrip().startswith("**")):
                    continue
                if needle not in _plain(line):
                    continue
                drop.add(i)
                # Пояснение и пример приёма — до пустой строки или следующего пункта
                for j in range(i + 1, len(lines)):
                    nxt = lines[j]
                    if not nxt.strip() or _PHASE_LINE_RE.match(nxt) or (_ITEM_RE.match(nxt) and not _EXAMPLE_RE.match(nxt)):
                        break
                    drop.add(j)
                    if _EXAMPLE_RE.match(nxt):
                        break
            continue
        want = _plain(o)
        for i, line in enumerate(lines):
            if i in drop or not want:
                continue
            if t == "g_main":
                r = _RESERVE_RE.match(line)
                if r and r.group(1).strip() and _plain(r.group(1)) == want:
                    drop.add(i)
                continue
            body = body_of(line)
            if not body or not want.startswith(body):
                continue
            drop.add(i)
            got = body
            for j in range(i + 1, len(lines)):
                nxt = lines[j]
                if len(got) >= len(want) or not nxt.strip() or _ITEM_RE.match(nxt) or _RESERVE_RE.match(nxt):
                    break
                drop.add(j)
                got = _plain(got + " " + nxt)
    out = "\n".join(l for i, l in enumerate(lines) if i not in drop)
    # Пункт посреди абзаца («…Главный резерв роста — …» внутри вердикта) строкой не найти — вырезаем сам текст
    left = hashes_of(group_items(parse_group_md(out)))
    for t, o in targets:
        if t == "tip" or item_hash(t, item_text(t, o)) not in left:
            continue
        label = r"(?:Главный резерв(?: роста)?\s*\**\s*[—–:-]\s*\**\s*)?" if t == "g_main" else ""
        out = re.sub(label + re.escape(str(o).strip()), "", out, count=1, flags=re.I)
    return out


def index_rows(rows: List[dict]) -> Dict[str, dict]:
    """Споры одного отчёта/сводки → {хеш: {hidden, comments, ids}} для шаблона."""
    out: Dict[str, dict] = {}
    for r in rows:
        e = out.setdefault(r["item_hash"], {"hidden": False, "comments": [], "ids": [], "open": 0})
        e["ids"].append(r["id"])
        if r.get("hidden"):
            e["hidden"] = True
        if r.get("status") == "open":
            e["open"] += 1
        who = r.get("username") or "пользователь"
        e["comments"].append(f"{who}: {r.get('comment') or ''}")
    return out
