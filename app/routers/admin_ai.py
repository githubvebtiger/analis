"""Админка ИИ (только главный админ): расходы, бюджет месяца, массовая перегенерация."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from app import errors
from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app import db as _app_db
from app import jobs, regen
from app.config import BASE_DIR
from app.db import (
    claim_group_running, claim_llm_running, get_chat_transcript, get_group_summary, get_llm_qualitative,
    get_llm_usage_rows, get_regen_rows, save_group_status, save_llm_status,
)
from app.groups import scope_of
from app.services import budget as ai_budget, llm_usage, stale_refresh
from app.services.ai_jobs import _gen_group_worker, _gen_single_worker, _scope_rows
from app.services.report_view import _ai_cost_estimate
from app.web import _admin_gate, _budget_note, _model_name, _qint, _render, fmt_dt

logger = logging.getLogger("analis")

router = APIRouter()


REGEN_BACKUP_DIR = BASE_DIR / "data" / "backups"


REGEN_WHAT = {"chats": "разборы переписок", "groups": "сводки групп", "both": "разборы, затем сводки"}


@router.get("/admin/usage", response_class=HTMLResponse)
async def admin_usage_page(request: Request):
    user, deny = _admin_gate(request)
    if deny:
        return deny
    ctx = await run_in_threadpool(_usage_ctx)
    return _render("admin_usage.html", {"request": request, "current_user": user, **ctx})


def _usage_ctx() -> dict:
    from datetime import timedelta
    now = datetime.now()
    # 62 дня назад — заведомо раньше начала прошлого месяца и окна в 30 дней
    rows = get_llm_usage_rows(since=(now - timedelta(days=62)).date().isoformat())
    avg_chat, n_chat = llm_usage.avg_run_cost(get_llm_usage_rows(purpose="analysis"))
    avg_group, n_group = llm_usage.avg_run_cost(get_llm_usage_rows(purpose="group"))
    return {
        "r": llm_usage.usage_report(rows, now),
        "avg_chat": avg_chat, "n_chat": n_chat, "avg_group": avg_group, "n_group": n_group,
        "model": _model_name(), "model_priced": llm_usage.cost_usd(_model_name()) is not None,
        "budget": ai_budget.status(now), "budget_limit": ai_budget.get_budget(),
    }


def _regen_items(stage: int, op_ids: Optional[set]) -> tuple:
    """(переписки, группы, операторы этапа) для массовой перегенерации.

    Группа = одна загрузка: (оператор, этап, scope загрузки) — как у сводки в отчёте (app/groups.py).
    """
    rows = [a for a in get_regen_rows() if int(a.get("stage") or 2) == stage]
    ops: dict = {}
    for a in rows:
        o = ops.setdefault(a["operator_id"], {"id": a["operator_id"], "name": a.get("operator_name") or "", "n": 0})
        o["n"] += 1
    chosen = [a for a in rows if op_ids is None or a["operator_id"] in op_ids]
    chats = [{"kind": "chat", "aid": a["id"], "stage": stage, "client_name": a.get("client_name") or "Собеседник",
              "label": f"{a.get('operator_name') or ''} · {a.get('client_name') or 'Собеседник'} (#{a['id']})"}
             for a in sorted(chosen, key=lambda a: a["id"])]
    by_group: dict = {}
    for a in chosen:
        g = by_group.setdefault((a["operator_id"], scope_of(a)),
                                {"name": a.get("operator_name") or "", "n": 0, "at": a.get("created_at") or ""})
        g["n"] += 1
        g["at"] = min(g["at"], a.get("created_at") or g["at"])
    groups = [{"kind": "group", "op_id": op, "stage": stage, "scope": scope,
               "label": f"Сводка: {g['name']} · загрузка от {fmt_dt(g['at'])} ({g['n']} переписок)"}
              for (op, scope), g in sorted(by_group.items(), key=lambda kv: (kv[1]["name"], kv[1]["at"])) if g["n"] >= 2]
    return chats, groups, sorted(ops.values(), key=lambda o: o["name"].lower())


def _regen_estimate(stage: int, op_ids: Optional[set], what: str) -> dict:
    chats, groups, ops = _regen_items(stage, op_ids)
    n_chats = len(chats) if what in ("chats", "both") else 0
    n_groups = len(groups) if what in ("groups", "both") else 0
    e = _ai_cost_estimate(stage, n_chats, n_groups)
    return {
        "stage": stage, "what": what, "chats": n_chats, "groups": n_groups, "items": n_chats + n_groups,
        "cost": e["cost"], "approx": e["approx"], "parts": e["parts"],
        "operators": ops,
    }


def _regen_params(stage, ops_raw: list, what) -> tuple:
    try:
        stage = 1 if int(stage) == 1 else 2
    except (TypeError, ValueError):
        stage = 2
    what = what if what in REGEN_WHAT else "chats"
    vals = [str(v).strip() for v in ops_raw if str(v).strip()]
    if not vals or "all" in vals:
        return stage, None, what
    op_ids = set()
    for v in vals:
        for part in v.split(","):
            if _qint(part) is not None:
                op_ids.add(_qint(part))
    return stage, op_ids, what


def _regen_run_item(item: dict) -> Optional[str]:
    """Один элемент очереди — теми же воркерами, что кнопки «Пересоздать». → текст ошибки или None."""
    # jobs — только этот процесс; от кнопки или авторазбора в соседнем воркере gunicorn
    # страхует атомарный захват статуса 'running' в БД (claim_*)
    model = _model_name()
    if item["kind"] == "chat":
        aid = item["aid"]
        if jobs.is_running(f"single-{aid}"):
            return "уже пересоздаётся вручную — пропущено"
        transcript = get_chat_transcript(aid)
        if not transcript:
            return "Текст этой переписки не сохранён — загрузите её файл заново."
        if not claim_llm_running(aid):
            return "уже пересоздаётся (кнопка или авторазбор) — пропущено"
        try:
            _gen_single_worker(aid, transcript, item["client_name"], model, item["stage"])
        except Exception:
            save_llm_status(aid, "error", errors.AI_INTERNAL)
            raise
        q = get_llm_qualitative(aid) or {}
        return (q.get("error") or "Разбор не получился, причина не записана.") if q.get("status") == "error" else None
    op_id, stage, scope = item["op_id"], item["stage"], item["scope"]
    if jobs.is_running(f"group-{op_id}-{stage}-{scope}") or jobs.is_running(f"report-{op_id}-{stage}-{scope}"):
        return "сводка уже собирается вручную — пропущено"
    rows = _scope_rows(op_id, stage, scope)   # до захвата: упадёт — статус сводки не завис в 'running'
    if not claim_group_running(op_id, stage, scope):
        return "сводка уже собирается (кнопка или авторазбор) — пропущено"
    try:
        # «Обновить устаревшее» берёт только готовые разборы: недостающие стоили бы больше, чем показано
        _gen_group_worker(op_id, rows, model, stage, scope, **({"analyze_missing": False} if item.get("group") else {}))
    except Exception:
        save_group_status(op_id, stage, scope, "error", errors.AI_SUMMARY_INTERNAL)
        raise
    gs = get_group_summary(op_id, stage, scope) or {}
    return (gs.get("error") or "Сводка не собралась, причина не записана.") if gs.get("status") == "error" else None


@router.get("/admin/regen", response_class=HTMLResponse)
async def admin_regen_page(request: Request):
    user, deny = _admin_gate(request)
    if deny:
        return deny
    est = await run_in_threadpool(_regen_estimate, 2, None, "chats")
    return _render("admin_regen.html", {
        "request": request, "current_user": user, "est": est, "what_options": REGEN_WHAT,
        "status": await run_in_threadpool(regen.status),
        "budget_note": _budget_note(True),
    })


@router.get("/admin/regen/estimate")
async def admin_regen_estimate(request: Request, stage: int = 2, ops: str = "all", what: str = "chats"):
    _, deny = _admin_gate(request, as_json=True)
    if deny:
        return deny
    stage, op_ids, what = _regen_params(stage, [ops], what)
    return JSONResponse(await run_in_threadpool(_regen_estimate, stage, op_ids, what))


@router.get("/admin/regen/status")
async def admin_regen_status(request: Request):
    _, deny = _admin_gate(request, as_json=True)
    if deny:
        return deny
    return JSONResponse(await run_in_threadpool(regen.status))


@router.post("/admin/regen/start")
async def admin_regen_start(request: Request):
    user, deny = _admin_gate(request, as_json=True)
    if deny:
        return deny
    form = await request.form()
    if form.get("confirm") != "1":
        return JSONResponse({"error": "Подтвердите запуск"}, status_code=400)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return JSONResponse({"error": errors.AI_NO_KEY}, status_code=400)
    stage, op_ids, what = _regen_params(form.get("stage"), form.getlist("ops"), form.get("what"))
    chats, groups, _ = await run_in_threadpool(_regen_items, stage, op_ids)
    phases = [chats if what in ("chats", "both") else [], groups if what in ("groups", "both") else []]
    if not any(phases):
        return JSONResponse({"error": "Нечего перегенерировать — проверьте выбор"}, status_code=400)
    src = Path(_app_db.DB_PATH)  # тот же файл, что у приложения (в тестах — временный)
    # Бэкап большой БД — секунды; в пуле потоков, чтобы не держать event loop
    ok, info = await run_in_threadpool(
        regen.start, phases, _regen_run_item,
        {"stage": stage, "what": REGEN_WHAT[what], "started_by": user.get("username")},
        lambda: regen.backup_db(src, REGEN_BACKUP_DIR),
    )
    if not ok:
        return JSONResponse({"error": info}, status_code=409)
    logger.info("mass regen started by %s: stage=%s ops=%s what=%s backup=%s",
                user.get("username"), stage, sorted(op_ids) if op_ids else "all", what, info)
    return JSONResponse({"ok": True, "backup": info, "status": await run_in_threadpool(regen.status)})


def _stale_kinds(raw) -> set:
    """Выбранные строки «Обновить устаревшее»: 'chats,tags'; параметра нет — всё, что включено по умолчанию."""
    return set(stale_refresh.DEFAULT_KINDS) if raw is None else {k.strip() for k in str(raw).split(",")} & set(stale_refresh.KINDS)


@router.get("/admin/regen/stale")
async def admin_stale_plan(request: Request, kinds: Optional[str] = None):
    """Что устарело и сколько стоит обновить. Бесплатно: только чтение базы."""
    _, deny = _admin_gate(request, as_json=True)
    if deny:
        return deny
    p = await run_in_threadpool(stale_refresh.plan, _stale_kinds(kinds))
    return JSONResponse({k: v for k, v in p.items() if k not in ("phases", "known")})


def _stale_agreed(p: dict, shown) -> bool:
    """Согласие давали на показанный список: ни в одной строке не стало больше, и цена не выросла заметно.
    shown — JSON {"rows": {строка: сколько}, "cost": цена или null} со страницы."""
    try:
        d = json.loads(str(shown or ""))
        rows, cost = dict(d["rows"]), d.get("cost")
        if any(r["n"] > int(rows.get(r["key"]) or 0) for r in p["rows"] if r["on"]):
            return False
        return p["cost"] == cost or (None not in (cost, p["cost"]) and p["cost"] <= float(cost) * 1.1 + 0.05)
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


@router.post("/admin/regen/stale/start")
async def admin_stale_start(request: Request):
    user, deny = _admin_gate(request, as_json=True)
    if deny:
        return deny
    form = await request.form()
    if form.get("confirm") != "1":
        return JSONResponse({"error": "Подтвердите запуск"}, status_code=400)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return JSONResponse({"error": errors.AI_NO_KEY}, status_code=400)
    kinds = _stale_kinds(form.get("kinds") or "")
    p = await run_in_threadpool(stale_refresh.plan, kinds)
    if not p["items"]:
        return JSONResponse({"error": errors.STALE_NOTHING}, status_code=400)
    if not _stale_agreed(p, form.get("shown")):
        return JSONResponse({"error": errors.STALE_CHANGED, "changed": True}, status_code=409)
    src = Path(_app_db.DB_PATH)
    ok, info = await run_in_threadpool(
        regen.start, p["phases"], lambda item: stale_refresh.run_item(item, _regen_run_item),
        {"stage": None, "what": "обновление устаревшего", "started_by": user.get("username")},
        lambda: regen.backup_db(src, REGEN_BACKUP_DIR), lambda: stale_refresh.wake_new(p["known"]),
    )
    if not ok:
        return JSONResponse({"error": info}, status_code=409)
    logger.info("stale refresh started by %s: kinds=%s items=%s backup=%s", user.get("username"), sorted(kinds), p["items"], info)
    return JSONResponse({"ok": True, "status": await run_in_threadpool(regen.status)})


@router.post("/admin/regen/stop")
async def admin_regen_stop(request: Request):
    _, deny = _admin_gate(request, as_json=True)
    if deny:
        return deny
    if not await run_in_threadpool(regen.request_stop):
        return JSONResponse({"error": "Перегенерация не идёт"}, status_code=400)
    return JSONResponse({"ok": True, "status": await run_in_threadpool(regen.status)})


@router.post("/admin/usage/budget")
async def admin_usage_budget(request: Request, budget: str = Form("")):
    user, deny = _admin_gate(request)
    if deny:
        return deny
    try:
        value = ai_budget.parse_amount(budget)
    except ValueError:
        return RedirectResponse(url="/admin/usage?budget=error", status_code=303)
    ai_budget.set_budget(value)
    logger.info("AI budget set to %s by %s", value, user.get("username"))
    return RedirectResponse(url="/admin/usage?budget=" + ("saved" if value else "cleared"), status_code=303)
