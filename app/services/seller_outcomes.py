"""Исходы и причины на странице продажника и «Сравнить успешные и неуспешные» — набор, собранный сам.

Видимость — как у страницы причин (services/outcomes, routers/reasons): главный админ — все переписки,
остальные — свои загрузки. Наборы — те, в которых есть переписки этого продажника и которые пользователь видит.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Tuple

from app import errors
from app.db import create_set, get_outcome_rows, get_transcript_lengths, list_sets, set_items_by_set
from app.services import outcome_sets as S
from app.services import outcomes as O
from app.access import _sees_all_reports

TITLE_MAX = 80
PAST_SETS = 5          # столько прошлых сравнений показываем на странице продажника


def seller_rows(user: dict, operator_id: int) -> List[dict]:
    """Переписки продажника, видимые пользователю, с эффективным исходом (поле e), новые первыми."""
    rows = get_outcome_rows(operator_id=int(operator_id),
                            uploaded_by=None if _sees_all_reports(user) else user.get("id"))
    for r in rows:
        r["e"] = O.effective(r)
    return rows


def pick_for_set(rows: List[dict], text_len: Dict[int, int]) -> List[dict]:
    """Переписки для сравнения: успешные и неуспешные с текстом, свежие первыми, поровну — по очереди
    из двух списков, пока не наберётся S.SET_MAX или не кончится объём текста одного разбора (S.TEXT_MAX)."""
    ok = [r for r in rows if O.is_success(r["e"]) and r.get("has_text", 1)]
    bad = [r for r in rows if O.is_fail(r["e"]) and r.get("has_text", 1)]
    order: List[dict] = []
    for i in range(max(len(ok), len(bad))):
        order += [x[i] for x in (ok, bad) if i < len(x)]
    out, total = [], 0
    for r in order:
        n = text_len.get(r["id"], 0)
        if total + n > S.TEXT_MAX:
            continue                     # длинная не влезает — пробуем следующие, покороче
        out.append(r)
        total += n
        if len(out) >= S.SET_MAX:
            break
    return out


def _candidates(user: dict, operator_id: int) -> Tuple[List[dict], List[dict]]:
    """(видимые переписки продажника, отобранные для сравнения)."""
    rows = seller_rows(user, operator_id)
    want = [r["id"] for r in rows if O.is_success(r["e"]) or O.is_fail(r["e"])]
    lens = get_transcript_lengths(want) if want else {}
    return rows, pick_for_set(rows, lens)


def set_problem(picked: List[dict]) -> str:
    """Почему сравнение собрать нельзя — словами; пусто, если можно."""
    n_ok = sum(1 for r in picked if O.is_success(r["e"]))
    n_bad = len(picked) - n_ok
    if len(picked) < S.RUN_MIN or not n_ok or not n_bad:
        return errors.SELLER_SET_FEW.format(need=S.RUN_MIN, ok=n_ok, bad=n_bad)
    return ""


def _past_sets(user: dict, operator_id: int) -> List[dict]:
    """Наборы с переписками этого продажника, которые пользователь видит, — свежие первыми."""
    sets = list_sets(None if _sees_all_reports(user) else user.get("id"))
    comp = set_items_by_set([s["id"] for s in sets])
    ids = list(dict.fromkeys(i for v in comp.values() for i in v))
    ops = {r["id"]: r["operator_id"] for r in get_outcome_rows(ids)} if ids else {}
    mine = [s for s in sets if any(ops.get(i) == int(operator_id) for i in comp.get(s["id"], []))]
    return S.with_counts(mine[:PAST_SETS]) if mine else []


def block(user: dict, operator_id: int) -> dict:
    """Всё для блока «Исходы и причины»: итоги, причины, кнопка сравнения и прошлые сравнения."""
    rows, picked = _candidates(user, operator_id)
    n_ok = sum(1 for r in picked if O.is_success(r["e"]))
    return {"n": len(rows), "summary": O.reasons_summary(rows),
            "pick_n": len(picked), "pick_ok": n_ok, "pick_bad": len(picked) - n_ok,
            "problem": set_problem(picked), "sets": _past_sets(user, operator_id)}


def make_set(user: dict, operator_id: int) -> Tuple[Optional[int], str]:
    """«Сравнить успешные и неуспешные»: набор из отобранных переписок продажника. → (id набора, проблема).
    Такой же набор (тот же состав, тот же владелец) уже есть — возвращаем его, не плодим копии."""
    rows, picked = _candidates(user, operator_id)
    problem = set_problem(picked)
    if problem:
        return None, problem
    ids = [r["id"] for r in picked]
    own = [s for s in list_sets(user.get("id")) if s.get("owner_id") == user.get("id")]
    comp = set_items_by_set([s["id"] for s in own])
    for s in own:
        if sorted(comp.get(s["id"], [])) == sorted(ids):
            return s["id"], ""
    name = next((r.get("operator_name") for r in rows if r.get("operator_name")), "") or "Продажник"
    title = f"{name} · успешные и неуспешные · {datetime.now():%d.%m.%Y}"
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX - 1].rstrip() + "…"
    sid = create_set(title, user.get("id"))
    S.add_chats(user, {"id": sid, "owner_id": user.get("id")}, ids)
    return sid, ""
