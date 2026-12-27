"""Доступ ИИ-агентов по ссылке-пропуску: /a/<ключ>/…

Агент не входит на сайт: у него отдельный раздел только из страниц просмотра (routers/agents.py), без cookie и
без действий. Права — это сама ссылка: срок, один оператор или все, показывать ли имена клиентов и тексты.
Без галочки «имена и тексты» в данные страниц не попадает ничего, что написали люди или ИИ свободным текстом:
ни имён, ни цитат, ни названий загрузок — только цифры и подписи из справочников."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import secrets
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.db import (
    add_agent_link, find_agent_link, get_agent_rows, get_operator_by_id, get_outcome_rows, get_user_by_id,
)
from app.services import outcomes as O
from app.services.analyses_filter import upload_key
from app.services.llm_analysis import scale_era
from app.services.reply_stats import load_replies
from src.reply_pool import pool

logger = logging.getLogger("analis")

TERMS = (("1h", "1 час", timedelta(hours=1)), ("1d", "1 день", timedelta(days=1)), ("7d", "7 дней", timedelta(days=7)))
DEFAULT_TERM = "1d"
TITLE_MAX = 60

SCORES = (("emotion", "Эмоциональность"), ("human", "Человечность"), ("reactions", "Реакции"),
          ("balance", "Баланс"), ("finale", "Финал"), ("sale", "Продажа"))
PHASES = (("f2", "Ф2 · доверие и цели"), ("f3", "Ф3 · возражения"), ("f4", "Ф4 · желание купить"))
PHASE_RU = {"achieved": "пройдена", "partial": "частично", "failed": "провал", "not_reached": "не дошли"}
SCALE_RU = {"old": "старая", "new": "новая", "strict": "строгая"}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def create_link(title: str, created_by: int, term: str = DEFAULT_TERM, operator_id: Optional[int] = None,
                with_texts: bool = False) -> str:
    """Новый пропуск. Возвращает ключ — его видно только сейчас, в базе остаётся хеш."""
    delta = next((d for code, _, d in TERMS if code == term), None) or dict((c, d) for c, _, d in TERMS)[DEFAULT_TERM]
    token = secrets.token_urlsafe(32)
    add_agent_link(_hash(token), " ".join((title or "").split())[:TITLE_MAX] or "ИИ-агент", created_by,
                   (datetime.now() + delta).isoformat(), operator_id, with_texts)
    return token


_KEY_IN_PATH = re.compile(r"(/a/)[^/?\s]+")


def mask_key(path) -> str:
    """Адрес для журнала: ключ пропуска — это доступ, в журналы он не попадает."""
    return _KEY_IN_PATH.sub(r"\1***", str(path))


class MaskKeys(logging.Filter):
    """Фильтр журнала запросов uvicorn: адрес лежит в аргументах записи."""
    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(mask_key(a) if isinstance(a, str) and a.startswith("/a/") else a for a in record.args)
        return True


def state(link: dict) -> str:
    """on | revoked | expired | no_owner (выдавший больше не главный админ) | no_operator (оператор удалён)"""
    if link.get("revoked_at"):
        return "revoked"
    if (link.get("expires_at") or "") <= datetime.now().isoformat():
        return "expired"
    owner = get_user_by_id(link["created_by"])
    if not owner or owner.get("role") != "admin" or owner.get("operator_id"):
        return "no_owner"
    if link["operator_id"] is not None and not get_operator_by_id(link["operator_id"]):
        return "no_operator"
    return "on"


def open_link(token: str) -> Optional[dict]:
    """Действующий пропуск или None."""
    link = find_agent_link(_hash(token or ""))
    return link if link and state(link) == "on" else None


# ── Данные страниц ───────────────────────────────────────────────────────────

def _j(raw) -> dict:
    try:
        v = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _phase(phases: dict, key: str) -> str:
    p = phases.get(key)
    st = p.get("status") if isinstance(p, dict) else None
    return PHASE_RU.get(st, "") if isinstance(st, str) else ""


def _outcome(row: dict) -> dict:
    try:
        return O.effective(row)
    except Exception:           # испорченная запись одной переписки не должна закрывать весь раздел
        logger.exception("agent page: outcome failed for analysis %s", row["id"])
        return {}


def _avg(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 1) if xs else None


def chats(link: dict, operator_id: Optional[int] = None) -> List[dict]:
    """Переписки, которые видит пропуск (operator_id — ещё и только этого оператора), новые первыми."""
    scope = link["operator_id"]
    if scope is not None and operator_id is not None and scope != operator_id:
        return []
    op = operator_id if operator_id is not None else scope
    replies = load_replies(op)
    outcomes = {r["id"]: _outcome(r) for r in get_outcome_rows(operator_id=op)}
    out = []
    for r in get_agent_rows(op):
        m, d = _j(r["metrics_json"]), _j(r["llm_qualitative_json"]).get("data")
        d = d if isinstance(d, dict) else {}
        scores = d.get("scores") if isinstance(d.get("scores"), dict) else {}
        phases = d.get("phases") if isinstance(d.get("phases"), dict) else {}
        oc = outcomes.get(r["id"]) or {}
        c = {
            "id": r["id"], "operator_id": r["operator_id"], "operator": r["operator_name"], "stage": int(r["stage"]),
            "upload": upload_key(r), "created_at": r["created_at"] or "", "interim": bool(r["interim"]),
            "messages": r["parsed_messages"], "chars_op": _num(m.get("chars_op")) or 0, "chars_cl": _num(m.get("chars_cl")) or 0,
            "replies": replies.get(r["id"]), "reply": pool([replies.get(r["id"])]),
            "overall": _num(d.get("overall")), "chance": _num(d.get("continuation_chance")),
            "scores": {k: _num(scores.get(k)) for k, _ in SCORES}, "scale": SCALE_RU[scale_era(d)] if scores else "",
            "phases": {k: _phase(phases, k) for k, _ in PHASES},
            "outcome": oc.get("label") or "", "reason": oc.get("reason_label") or "",
        }
        c["ratio"] = c["chars_op"] / c["chars_cl"] if c["chars_cl"] else None
        if link["with_texts"]:
            c["client"] = r["client_name"]
        out.append(c)
    return out


def summary(items: List[dict]) -> dict:
    """Сводка по списку переписок: те же правила, что в отчётах и админке."""
    cl = sum(c["chars_cl"] for c in items)
    scales = {c["scale"] for c in items if c["scale"]}
    return {
        "n": len(items), "reply": pool(c["replies"] for c in items),
        "ratio": sum(c["chars_op"] for c in items) / cl if cl else None,
        "overall": _avg(c["overall"] for c in items), "chance": _avg(c["chance"] for c in items),
        "scores": {k: _avg(c["scores"][k] for c in items) for k, _ in SCORES},
        "scale": scales.pop() if len(scales) == 1 else ("разные" if scales else ""),
        "outcomes": {k: sum(c["outcome"] == lbl for c in items) for k, lbl in O.OUTCOMES.items()},
        "phases": {k: {lbl: sum(c["phases"][k] == lbl for c in items) for lbl in PHASE_RU.values()} for k, _ in PHASES},
    }


def group(items: List[dict], key: str) -> List[dict]:
    """[{key, items, stats, …}] в порядке первого появления."""
    by: Dict = {}
    for c in items:
        by.setdefault(c[key], []).append(c)
    return [{"key": k, "items": v, "stats": summary(v), "first": min(v, key=lambda c: c["id"]),
             "created_at": min(c["created_at"] for c in v)} for k, v in by.items()]


def seller_points(operator_id: int) -> List[dict]:
    """Ошибки и сильные стороны продажника из справочника: в скольких переписках из тех, где был повод."""
    from app.services import seller_base as S
    from app.services import seller_taxonomy as T
    loaded = S._load(operator_id)
    if not loaded:
        return []
    items = S.upload_stats(loaded)["items"]
    out = [{"title": it["title"], "kind": it["kind"], **{k: items[it["code"]][k] for k in ("yes", "applicable", "pct")}}
           for it in T.ITEMS if items[it["code"]]["applicable"]]
    return sorted(out, key=lambda x: (-x["yes"], -(x["pct"] or 0)))
