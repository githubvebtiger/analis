"""«Обновить устаревшее» в админке: что устарело, почему, сколько это стоит — и обновление по порядку.

План (plan) считается бесплатно, по данным базы. Порядок — от основы к выводам: разборы → сводки, исходы, разметка →
выводы по продажникам (загрузки одного продажника по очереди: вывод смотрит на прошлый) → вывод по команде.
Обновление раннего шага делает устаревшим поздний, поэтому в план входят и те, кто устареет «следом» (follow) —
число на странице — верхняя граница. Перед каждым платным вызовом пункт проверяется ещё раз (still_needed):
то, что так и не устарело или уже обновлено рядом, пропускается бесплатно.
Сами собой следующие шаги за очередью не запускаются (ai_auto.no_auto_after): только отмеченное и посчитанное.
Очередь, остановка, прогресс и копия базы — app/regen.py; сравнения переписок и наборов сюда не входят.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Set, Tuple

from app import errors, regen
from app.db import (
    LLM_STALE_MINUTES,
    claim_outcome_running, claim_seller_note, claim_seller_tag, claim_team_note, get_group_history, get_group_summary,
    get_llm_usage_rows, get_outcome_rows, get_refresh_rows, get_seller_notes, get_seller_tags, get_team_note,
    get_transcript_ids, llm_has_result, llm_running_stale, llm_status_at, owner_alive,
)
from app.formatting import _model_name
from app.groups import scope_of
from app.services import llm_usage, outcomes as O, seller_base as B, seller_notes as N, seller_tags as S, team_notes as TN
from app.services.ai_auto import auto_ai, no_auto_after
from app.services.ai_jobs import _llm_from_row, _summary_usable
from app.services.group_view import summary_staleness
from app.services.llm_analysis import scale_era
from app.services.report_view import _ai_cost_estimate

logger = logging.getLogger("analis.stale")

TITLES = {
    "chats": "Разборы переписок", "chats_old": "Разборы набивщиков по старой шкале", "groups": "Сводки загрузок",
    "outcomes": "Исходы переписок", "tags": "Разметка базы продажников", "notes": "Выводы по продажникам",
    "team": "Вывод «что тренировать» по команде",
}
KINDS = tuple(TITLES)
# Старая шкала у набивщиков — не поломка: отчёты верны, просто их баллы не сравнить с новыми. Дорого — только по выбору
DEFAULT_KINDS = frozenset(KINDS) - {"chats_old"}
# Прикидка цены, пока в учёте мало прогонов (llm_usage.MIN_RUNS)
ROUGH = {"seller_tag": 0.13, "seller_check": 0.05, "seller_note": B.COST_PER_NOTE, "outcome": 0.03, "team_note": TN.COST}
PURPOSES = {"outcomes": ("outcome",), "tags": ("seller_tag", "seller_check"), "notes": ("seller_note",), "team": ("team_note",)}
WAIT_SECONDS, POLL_SECONDS = 20 * 60, 3        # ждём чужого исполнителя (автозапуск после разбора), не платим второй раз
_sleep = time.sleep                            # тесты подменяют


# ── Почему устарело ──────────────────────────────────────────────────────────

def _chat_why(row: dict, has_text: bool) -> Optional[Tuple[str, str]]:
    """(вид, причина) или None — разбор в порядке, идёт сейчас или разбирать нечего."""
    if not has_text:
        return None
    q, stage = _llm_from_row(row) or {}, int(row.get("stage") or 2)
    if q.get("status") == "running" and not llm_running_stale(q):
        return None
    broken = q.get("status") in ("running", "error")
    no_messages = str(q.get("error") or "").rstrip(".") == errors.CHAT_NO_MESSAGES.rstrip(".")     # раньше — без точки
    if q.get("status") == "error" and no_messages and llm_status_at(q) >= (row.get("text_updated_at") or ""):
        return None                                    # в файле нет сообщений — повтор дал бы то же самое
    if not llm_has_result(q):
        return "chats", "разбор не получился" if broken else "разбора ещё нет"
    if broken:
        return "chats", "прошлое обновление не получилось"
    if row.get("text_updated_at") and (q.get("created_at") or "") < row["text_updated_at"]:
        return "chats", "текст переписки обновился"
    era = scale_era(q.get("data"))
    if stage == 2 and era != "strict":
        return "chats", "старая шкала оценок"
    if stage == 1 and era == "old":
        return "chats_old", "старая шкала оценок"
    return None


def _group_why(key: tuple, rows: List[dict]) -> Optional[str]:
    op, stage, scope = key
    gs = get_group_summary(op, stage, scope)
    if not gs or len(rows) < 2:
        return None
    if gs.get("status") == "running" and owner_alive(gs.get("owner")) is not False \
            and (gs.get("created_at") or "") >= (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat():
        return None
    results = []
    for a in rows:
        q = _llm_from_row(a)
        results.append({"analysis_id": a["id"], "ai_state": "done" if llm_has_result(q) else "none", "ai_meta": q,
                        "ai_pending": (q or {}).get("status"), "interim_at": a.get("interim_at")})

    def usable(r):
        return _summary_usable(r.get("ai_meta"), stage)
    if sum(1 for r in results if r["ai_state"] == "done" and usable(r)) < 2:
        return None                                    # собирать не из чего — ошибка повторилась бы
    if gs.get("status") != "done":
        return "сводка не собралась"
    st = summary_staleness(gs, results, get_group_history(op, stage, scope, 5), usable=usable)
    if not st:
        return None
    return ("разборы новее сводки" if st["updated"] else "изменилось число переписок" if st["changed"]
            else "менялась отметка «ещё идёт»")


_TAG_WHY = {"none": "ещё не размечено", "error": "разметка не получилась", "interrupted": "разметка прервалась",
            "stale_text": "текст переписки обновился", "analysis_newer": "разбор пересоздан после разметки"}


def _tag_why(ch: dict) -> Optional[str]:
    if not ch["data"]:
        return None
    code = ch["tag_state"]["code"]
    if code in _TAG_WHY:
        return _TAG_WHY[code]
    return "обновились правила разметки" if code == "done" and B.rules_changed(ch) else None


def _outcome_why(ch: dict) -> Optional[str]:
    if not O.needs_ai(ch["row"]):
        return None
    return {"error": "исход не определился", "stale": "текст переписки обновился"}.get(ch["outcome"]["state"], "исхода ещё нет")


def _note_why(ups: List[dict], j: int, note: Optional[dict]) -> Optional[str]:
    if not any(c["tag_state"]["code"] == "done" for c in ups[j]["chats"]):
        return None
    if not note:
        return "вывода ещё нет" if N._tagged_enough(ups[j]["chats"]) else None
    if note["status"] == "running" and not note["dead"]:
        return None
    if note["status"] != "done":
        return "вывод не получился"
    return "отметки изменились" if note.get("src") != B.note_src(ups, j) else None


def _team_why() -> Optional[str]:
    """Только если вывод уже просили: первый раз его пишут кнопкой на вкладке «Команда»."""
    if not get_team_note():
        return None
    m = B.team_matrix(fresh=True)          # кэш мог остаться с цифрами до разметки
    st = TN.state(m["src"])
    if st["running"] or m["n_ops"] < TN.MIN_OPS:
        return None
    return "вывод не получился" if st["error"] else "цифры изменились" if st["stale"] else None


# ── План ─────────────────────────────────────────────────────────────────────

def _price(kind: str, items: List[dict]) -> Tuple[Optional[float], bool]:
    """(оценка в $ или None — цена модели неизвестна, примерная ли она)."""
    if kind in ("chats", "chats_old", "groups"):
        total, approx = 0.0, False
        for stage, n in Counter(i["stage"] for i in items).items():
            e = _ai_cost_estimate(stage, *((0, n) if kind == "groups" else (n, 0)))
            if e["cost"] is None:
                return None, True
            total, approx = total + e["cost"], approx or e["approx"]
        return total, approx
    per, approx = 0.0, False
    for p in PURPOSES[kind]:
        model = _model_name() if p == "outcome" else S.tag_model()
        if llm_usage.cost_usd(model) is None:
            return None, True
        avg, _, exact = llm_usage.avg_cost_now(get_llm_usage_rows(purpose=p), model)
        per, approx = per + (ROUGH[p] if avg is None else avg), approx or not exact
    return per * len(items), approx and bool(items)


def _groups(rows: List[dict]) -> Dict[tuple, List[dict]]:
    out: Dict[tuple, List[dict]] = {}
    for a in rows:
        out.setdefault((a["operator_id"], int(a.get("stage") or 2), scope_of(a)), []).append(a)
    return out


def plan(kinds) -> dict:
    """{rows: строки таблицы, phases: очереди для regen.start, items, cost, approx, known — для wake_new}.
    В строке: stale — устарело сейчас, follow — устареет следом за выбранными шагами, why — причины."""
    kinds = {k for k in kinds if k in TITLES}
    found: Dict[str, List[dict]] = {k: [] for k in KINDS}

    def add(kind, item, why):
        found[kind].append({**item, "group": kind, "why": why or "", "follow": not why})

    rows = get_refresh_rows()
    texts = get_transcript_ids([a["id"] for a in rows])
    redo: Set[int] = set()                             # разборы, которые пересоздадим: за ними устареет остальное
    sellers: Set[int] = set()                          # из них — переписки продажников
    for a in rows:
        w = _chat_why(a, a["id"] in texts)
        if not w:
            continue
        name = a.get("client_name") or "Собеседник"
        add(w[0], {"kind": "chat", "aid": a["id"], "stage": int(a.get("stage") or 2), "client_name": name,
                   "label": f"Разбор: {a.get('operator_name') or ''} · {name} (#{a['id']})"}, w[1])
        if w[0] in kinds:
            redo.add(a["id"])
            if int(a.get("stage") or 2) == 2:
                sellers.add(a["id"])
    for (op, stage, scope), g in _groups(rows).items():
        why = _group_why((op, stage, scope), g)
        if why or (any(a["id"] in redo for a in g) and len(g) >= 2 and get_group_summary(op, stage, scope)):
            add("groups", {"kind": "group", "op_id": op, "stage": stage, "scope": scope,
                           "label": f"Сводка: {g[0].get('operator_name') or ''} · {len(g)} переписок"}, why)

    by_op: Dict[int, List[dict]] = {}
    retag: Set[int] = set()
    for c in B._load(None):
        by_op.setdefault(c["operator_id"], []).append(c)
        label = f"{c['operator_name']} · {c['client_name']} (#{c['id']})"
        why = _outcome_why(c)
        if why:
            add("outcomes", {"kind": "outcome", "aid": c["id"], "stage": 2, "label": f"Исход: {label}"}, why)
        why = _tag_why(c)
        if why or c["id"] in redo:
            add("tags", {"kind": "tag", "aid": c["id"], "op_id": c["operator_id"], "stage": 2, "label": f"Разметка: {label}"}, why)
            if "tags" in kinds:
                retag.add(c["id"])
    changed = retag | sellers
    known: Set[tuple] = set()                          # загрузки, где сейчас никто не работает
    for op, chats in by_op.items():
        ups, notes, dirty = B._uploads(chats), get_seller_notes(op), False
        for j, u in enumerate(ups):
            if not N._waiting(u["chats"]):
                known.add((op, u["batch_id"]))
            dirty = dirty or any(c["id"] in changed for c in u["chats"])     # вывод смотрит на все загрузки до своей
            why = _note_why(ups, j, notes.get(u["batch_id"]))
            if why or dirty:
                add("notes", {"kind": "note", "op_id": op, "batch_id": u["batch_id"], "stage": 2, "order": j,
                              "label": f"Вывод: {chats[0]['operator_name']} · загрузка {u['num']}"}, why)
    why = _team_why()
    if why or (changed and get_team_note()):
        add("team", {"kind": "team", "stage": 2, "label": "Вывод по команде"}, why)

    out, total, approx, unknown = [], 0.0, False, False
    for k in KINDS:
        items = found[k]
        if not items:
            continue
        cost, appr = _price(k, items)
        on = k in kinds
        if on:
            total, approx, unknown = total + (cost or 0), approx or appr, unknown or cost is None
        n_follow = sum(1 for i in items if i["follow"])
        out.append({"key": k, "title": TITLES[k], "n": len(items), "stale": len(items) - n_follow, "follow": n_follow,
                    "on": on, "cost": None if cost is None else round(cost, 2),
                    "why": [{"text": t, "n": n} for t, n in Counter(i["why"] for i in items if i["why"]).most_common()]})
    take = lambda *ks: [i for k in ks if k in kinds for i in found[k]]
    notes = take("notes")
    phases = [take("chats", "chats_old"), take("groups", "outcomes", "tags"),
              *[[i for i in notes if i["order"] == j] for j in sorted({i["order"] for i in notes})], take("team")]
    phases = [p for p in phases if p]
    return {"rows": out, "phases": phases, "items": sum(map(len, phases)), "cost": None if unknown else round(total, 2),
            "approx": approx, "known": known}


# ── Обновление одного пункта ─────────────────────────────────────────────────

def still_needed(item: dict) -> bool:
    """Проверка прямо перед платным вызовом: пункт всё ещё устарел (за это время его могли обновить рядом)."""
    kind = item["kind"]
    if kind == "chat":
        rows = get_refresh_rows(ids=[item["aid"]])
        w = _chat_why(rows[0], bool(get_transcript_ids([item["aid"]]))) if rows else None
        return bool(w) and w[0] == item["group"]
    if kind == "group":
        key = (item["op_id"], item["stage"], item["scope"])
        g = _groups(get_refresh_rows(op_id=item["op_id"])).get(key)
        return bool(g and _group_why(key, g))
    if kind in ("tag", "outcome"):
        c = _seller_chat(item["aid"], item.get("op_id"))
        return bool(c and (_tag_why(c) if kind == "tag" else _outcome_why(c)))
    if kind == "note":
        ups = B._uploads(B._load(item["op_id"]))
        j = next((k for k, u in enumerate(ups) if u["batch_id"] == item["batch_id"]), None)
        return j is not None and bool(_note_why(ups, j, get_seller_notes(item["op_id"]).get(item["batch_id"])))
    return bool(_team_why())


def _seller_chat(aid: int, op_id: Optional[int]) -> Optional[dict]:
    return next((c for c in B._load(op_id) if c["id"] == aid), None)


def _wait(busy: Callable[[], bool]) -> Optional[str]:
    """Дождаться чужого исполнителя. → None — свободно; иначе почему не обновляем (не дождались, «Остановить»)."""
    left = WAIT_SECONDS
    while busy():
        if left <= 0:
            return errors.STALE_BUSY
        _sleep(POLL_SECONDS)
        left -= POLL_SECONDS
        if regen.status().get("stopping"):
            return errors.STALE_STOPPED
    return None


def _run_tag(item: dict) -> Optional[str]:
    aid = item["aid"]

    def running():
        t = get_seller_tags([aid]).get(aid) or {}
        return t.get("status") in ("queued", "running") and not t.get("dead")
    why = _wait(running)                               # разметку мог запустить кто-то другой (кнопка, загрузка)
    if why:
        return why
    if not still_needed(item):
        return None
    token = claim_seller_tag(aid)
    if token is None:
        return errors.STALE_BUSY
    with no_auto_after(aid):
        S._run_claimed([(aid, token)])
    t = get_seller_tags([aid]).get(aid) or {}
    return (t.get("error") or errors.AI_INTERNAL) if t.get("status") == "error" else None


def _run_outcome(item: dict) -> Optional[str]:
    aid = item["aid"]

    def running():
        e = O.effective((get_outcome_rows([aid]) or [{}])[0])
        return e["state"] == "running"

    why = _wait(running)                               # исход мог занять чужой исполнитель (кнопка, загрузка)
    if why:
        return why
    token = claim_outcome_running(aid, only_if_needed=True)
    if token is None:
        return None                                    # уже определён после ожидания
    with no_auto_after(aid):
        O._run_claimed([(aid, token)])
    e = O.effective((get_outcome_rows([aid]) or [{}])[0])
    return (e["error"] or errors.AI_INTERNAL) if e["state"] == "error" else None


def _run_note(item: dict) -> Optional[str]:
    op, batch = item["op_id"], item["batch_id"]

    def waiting():
        ups = B._uploads(B._load(op))
        j = next((k for k, u in enumerate(ups) if u["batch_id"] == batch), None)
        n = get_seller_notes(op).get(batch)
        return j is not None and (any(N._waiting(u["chats"]) for u in ups[:j + 1])
                                  or bool(n and n["status"] == "running" and not n["dead"]))
    why = _wait(waiting)
    if why:
        return why
    if not still_needed(item):
        return None
    token = claim_seller_note(op, batch)
    if token is None:
        return errors.STALE_BUSY
    N._run(op, batch, token)
    n = get_seller_notes(op).get(batch) or {}
    return (n.get("error") or errors.AI_INTERNAL) if n.get("status") == "error" else None


def wake_new(known: Set[tuple]) -> None:
    """После очереди: переписки, загруженные (или ещё разбиравшиеся) при её запуске, ждали конца разметки того же
    продажника, а наши исполнители никого не будят (no_auto_after) — пишем их первый вывод, как обычно после загрузки.
    Загрузки из плана не трогаем: там только отмеченное."""
    if not auto_ai():
        return
    by_op: Dict[int, List[dict]] = {}
    for c in B._load(None):
        by_op.setdefault(c["operator_id"], []).append(c)
    for op, chats in by_op.items():
        for u in B._uploads(chats):
            if (op, u["batch_id"]) not in known:
                N.maybe_start(op, u["batch_id"])


def _run_team(item: dict) -> Optional[str]:
    token = claim_team_note()
    if token is None:
        return errors.STALE_BUSY
    TN._run(token, B.team_matrix())                    # свежие: только что пересчитаны в still_needed
    n = get_team_note() or {}
    return (n.get("error") or errors.AI_INTERNAL) if n.get("status") == "error" else None


def run_item(item: dict, run_report: Callable[[dict], Optional[str]]) -> Optional[str]:
    """Один пункт очереди → текст ошибки или None (обновлён или обновлять уже не нужно).
    run_report — исполнитель разборов и сводок (тот же, что у «Пересоздать» в админке)."""
    if item["kind"] in ("tag", "note"):
        return (_run_tag if item["kind"] == "tag" else _run_note)(item)      # проверяют сами — после ожидания
    if not still_needed(item):
        return None
    if item["kind"] == "chat":
        with no_auto_after(item["aid"]):
            return run_report(item)
    return {"outcome": _run_outcome, "team": _run_team}.get(item["kind"], run_report)(item)
