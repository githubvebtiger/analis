"""Сравнение двух переписок: выбор пары, запуск ИИ, показ результата (services/chat_compare.py)."""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import errors, jobs
from app.db import claim_comparison, get_analysis_by_id, get_comparison
from app.services import chat_compare as cc
from app.services.llm_analysis import LLMConfigError, _api_key
from app.web import _budget_note, _can_access_analysis, _render, _sees_all_reports, get_current_user

logger = logging.getLogger("analis.compare")
router = APIRouter()


def _int(v) -> Optional[int]:
    s = str(v or "").strip()
    return int(s) if s.isascii() and s.isdigit() and len(s) < 12 else None


def _side(user: dict, raw) -> Optional[dict]:
    """Переписка для сравнения, если она есть и пользователю можно её открыть."""
    aid = _int(raw)
    side = cc.load_side(aid) if aid else None
    return side if side and _can_access_analysis(user, side["row"]) else None


def _pair_problem(a: Optional[dict], b: Optional[dict]) -> str:
    """Почему эту пару нельзя сравнить — словами; пусто, если можно."""
    if not a or not b:
        return "Одна из переписок не найдена — возможно, её удалили. Выберите пару заново."
    if a["id"] == b["id"]:
        return "Выбрана одна и та же переписка — для сравнения нужны две разные."
    if a["stage"] != b["stage"]:
        return "Сравнить можно только переписки одной роли: набивщика с набивщиком, продажника с продажником."
    return ""


def _job_key(a_id: int, b_id: int) -> str:
    lo, hi = sorted((int(a_id), int(b_id)))
    return f"compare-{lo}-{hi}"


@router.get("/compare", response_class=HTMLResponse)
async def compare_page(request: Request, a: str = "", b: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    sees_all = _sees_all_reports(user)
    chats = cc.picker_chats(None if sees_all else user.get("id"))
    left, right = (_side(user, a) if a else None), (_side(user, b) if b else None)
    ctx = {"request": request, "current_user": user, "chats": chats, "left": left, "right": right,
           "pick_a": left["id"] if left else None, "pick_b": right["id"] if right else None,
           "problem": "", "cmp": None, "result": None, "rows": [], "stale": False, "scale_note": "",
           "notice": request.query_params.get("notice") or "",
           "history": [], "history_by": sees_all, "history_limit": cc.HISTORY_LIMIT,
           # Бюджет ИИ на месяц превышен — предупреждаем в подтверждении (как у остальных платных кнопок)
           "budget_note": _budget_note(False) if sees_all else ""}
    if a and b:
        ctx["problem"] = _pair_problem(left, right)
    elif (a and not left) or (b and not right):
        ctx["problem"] = "Эта переписка не найдена — возможно, её удалили. Выберите другую."
    if left and right and not ctx["problem"]:
        cmp = get_comparison(left["id"], right["id"])
        result = (cmp or {}).get("result")
        if isinstance(result, dict) and result.get("a_id") == right["id"]:
            # ИИ писал «в А», «в Б» про другой порядок — открываем пару так, как она сравнивалась
            return RedirectResponse(url=f"/compare?a={right['id']}&b={left['id']}", status_code=303)
        ctx["cmp"] = cmp
        ctx["result"] = result if isinstance(result, dict) else None
        ctx["rows"] = cc.pair_rows(left, right)
        ctx["scale_note"] = cc.scale_note(left, right)
        # Текст или разбор одной из переписок с тех пор поменялся — вывод ИИ может не совпадать с ними
        ctx["stale"] = bool(cmp and cmp.get("result") and cmp.get("src_key")
                            and cmp["src_key"] != cc.src_key(left, right) and cmp.get("status") != "running")
    # История: сохранённые сравнения, которые этому пользователю можно открыть (после переадресации — не зря)
    ctx["history"] = cc.history(None if sees_all else user.get("id"))
    return _render("compare.html", ctx)


@router.post("/compare/run")
async def compare_run(request: Request, a: str = Form(""), b: str = Form(""), force: str = Form("")):
    """Запустить сравнение ИИ. Готовый результат без force не пересоздаётся — просто открывается."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    left, right = _side(user, a), _side(user, b)
    if _pair_problem(left, right):
        # Причину покажет сама страница: она проверяет пару теми же правилами
        return RedirectResponse(url=f"/compare?a={_int(a) or ''}&b={_int(b) or ''}", status_code=303)
    back = f"/compare?a={left['id']}&b={right['id']}"
    cmp = get_comparison(left["id"], right["id"])
    # Готовый результат без явного «Пересоздать» не трогаем — даже если последняя попытка обновить его не удалась
    if cmp and cmp.get("result") and force != "1":
        return RedirectResponse(url=back, status_code=303)
    if jobs.is_running(_job_key(left["id"], right["id"])):
        return RedirectResponse(url=back, status_code=303)
    for s in (left, right):
        if not s["transcript"].strip():
            return RedirectResponse(url=back + "&notice=no_text", status_code=303)
    try:
        _api_key()
    except LLMConfigError:
        return RedirectResponse(url=back + "&notice=no_key", status_code=303)
    if claim_comparison(left["id"], right["id"], left["stage"], user.get("id")):
        if not jobs.start(_job_key(left["id"], right["id"]), cc.run_compare, left["id"], right["id"]):
            logger.info("compare %s/%s: job already running in this worker", left["id"], right["id"])
    return RedirectResponse(url=back, status_code=303)


@router.get("/compare/status")
async def compare_status(request: Request, a: str = "", b: str = ""):
    """Состояние сравнения для опроса со страницы: running | done | error | none."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    # Опрос идёт раз в три секунды: тексты и цифры не грузим, только проверяем доступ к обеим перепискам
    rows = [get_analysis_by_id(i) if i else None for i in (_int(a), _int(b))]
    if not all(r and _can_access_analysis(user, r) for r in rows) or rows[0]["id"] == rows[1]["id"]:
        return JSONResponse({"error": errors.NOT_FOUND}, status_code=404)
    cmp = get_comparison(rows[0]["id"], rows[1]["id"])
    return JSONResponse({"status": (cmp or {}).get("status") or "none"})
