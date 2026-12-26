"""Наборы переписок продажника: список, состав, исходы, разбор ИИ (services/outcome_sets.py)."""
from __future__ import annotations

from typing import List
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import errors
from app.db import create_set, delete_set, get_set, get_set_reports, remove_set_item, rename_set
from app.services import outcome_sets as S
from app.services import outcomes as O
from app.web import _budget_note, _error_page, _qint, _render, _sees_all_reports, can_see_seller_base, get_current_user

router = APIRouter()
TITLE_MAX = 80


def _title(raw) -> str:
    return " ".join(str(raw or "").split())[:TITLE_MAX]


def _load(request: Request, sid: int):
    """(пользователь, набор, ответ): ответ — вход или страница «набор не найден»."""
    user = get_current_user(request)
    if not user:
        return None, None, RedirectResponse(url="/login", status_code=302)
    s = get_set(sid)
    if not S.can_view(user, s):
        return user, None, _error_page(request, 404, errors.SET_NOT_FOUND, "Набор не найден")
    return user, s, None


def _home(user: dict) -> str:
    """Куда вести вместо списка наборов: к продажникам, а без доступа к ним — в «Сравнение» (не на «нет доступа»)."""
    return "/sellers" if can_see_seller_base(user) else "/compare"


def _only_owner(request: Request):
    return _error_page(request, 403, errors.SET_ONLY_OWNER, "Недоступно")


@router.get("/compare/sets")
async def sets_page(request: Request):
    """Список наборов переехал к продажникам: набор собирается сам на странице продажника
    («Сравнить успешные и неуспешные»), там же прошлые сравнения. Сами наборы живут по своим адресам."""
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return RedirectResponse(url=_home(user), status_code=302)


@router.post("/compare/sets")
async def sets_create(request: Request, title: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    t = _title(title)
    if not t:
        return RedirectResponse(url=_home(user), status_code=303)       # формы создания больше нет — пустое название ни к чему
    return RedirectResponse(url=f"/compare/sets/{create_set(t, user.get('id'))}", status_code=303)


@router.get("/compare/sets/{sid}", response_class=HTMLResponse)
async def set_page(request: Request, sid: int):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    rows = S.set_rows(sid)
    sees_all = _sees_all_reports(user)
    can_edit = S.can_edit_items(user, s)
    def _pos(name):
        n = _qint(request.query_params.get(name))
        return n if n and n > 0 else 0

    ctx = {
        "existing": _pos("existing"), "stage1": _pos("stage1"), "foreign": _pos("foreign"),
        "error": request.query_params.get("error") or "",
        "request": request, "current_user": user, "s": s, "rows": rows,
        "can_edit": can_edit, "picker": S.picker_rows(user, sid) if can_edit else [],
        "set_max": S.SET_MAX, "notice": errors.SET_FULL if request.query_params.get("notice") == "full" else "",
        "OUTCOMES": O.OUTCOMES, "REASONS_FAIL": O.REASONS_FAIL, "REASONS_BUY": O.REASONS_BUY,
        "counts": {"ok": sum(1 for r in rows if O.is_success(r["e"])), "fail": sum(1 for r in rows if O.is_fail(r["e"])),
                   "other": sum(1 for r in rows if not (O.is_success(r["e"]) or O.is_fail(r["e"])))},
        "back": f"/compare/sets/{sid}", "budget_note": _budget_note(False) if sees_all else "",
        "report": None, "attempt": None, "history": [], "run_problem": "", "stale": False,   # заполняет часть D
        "can_run": True,   # видеть набор = можно запускать разбор (владелец или главный админ)
        # «← к продажнику»: наборы живут в разделе «Продажники»; продажники состава, по порядку появления
        "sellers": list(dict.fromkeys((r["operator_id"], r.get("operator_name") or "Без имени")
                                      for r in rows if r.get("operator_id") is not None)),
    }
    S.fill_report_ctx(ctx, user, report_id=_qint(request.query_params.get("report")))   # разбор набора (?report= — прошлый)
    return _render("outcome_set.html", ctx)


@router.post("/compare/sets/{sid}/rename")
async def set_rename(request: Request, sid: int, title: str = Form("")):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    if not _title(title):
        return RedirectResponse(url=f"/compare/sets/{sid}?error=" + quote(errors.SET_TITLE_EMPTY), status_code=303)
    rename_set(sid, _title(title))
    return RedirectResponse(url=f"/compare/sets/{sid}", status_code=303)


@router.post("/compare/sets/{sid}/delete")
async def set_delete(request: Request, sid: int):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    delete_set(sid)
    return RedirectResponse(url=_home(user), status_code=303)


@router.post("/compare/sets/{sid}/add")
async def set_add(request: Request, sid: int, ids: List[str] = Form([])):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    if not S.can_edit_items(user, s):
        return _only_owner(request)
    res = S.add_chats(user, s, [i for i in (_qint(x) for x in ids) if i and 0 < i < 2 ** 63])
    return RedirectResponse(url=f"/compare/sets/{sid}" + ("?notice=full" if res["full"] else ""), status_code=303)


@router.post("/compare/sets/{sid}/remove")
async def set_remove(request: Request, sid: int, aid: str = Form("")):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    if not S.can_edit_items(user, s):
        return _only_owner(request)
    if _qint(aid) and 0 < _qint(aid) < 2 ** 63:
        remove_set_item(sid, _qint(aid))
    return RedirectResponse(url=f"/compare/sets/{sid}", status_code=303)


@router.post("/compare/sets/{sid}/run")
async def set_run(request: Request, sid: int):
    """«Разобрать набор» / «Пересоздать»: платный запрос к ИИ в фоне. Нельзя — причина словами на странице набора."""
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    problem = S.start_report(user, s)["problem"]      # доступ, состав, ключ ИИ, «уже идёт» — проверяет сервис
    return RedirectResponse(url=f"/compare/sets/{sid}" + ("?error=" + quote(problem) if problem else ""),
                            status_code=303)


@router.get("/compare/sets/{sid}/status")
async def set_status(request: Request, sid: int):
    """Статус последней попытки разбора — для опроса со страницы набора: running | done | error | none."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    if not S.can_view(user, get_set(sid)):
        return JSONResponse({"error": errors.SET_NOT_FOUND}, status_code=404)
    reps = get_set_reports(sid, limit=1, all_done=False)
    return JSONResponse({"status": reps[0]["status"] if reps else "none"})
