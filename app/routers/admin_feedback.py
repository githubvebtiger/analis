"""Админка споров «Не согласен»: список, решения, закрытие устаревших."""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.groups import scope_batch, scope_rows
from app.db import (
    count_open_ai_feedback, get_ai_feedback, get_group_summary, list_ai_feedback,
    resolve_ai_feedback,
)
from app.services import ai_feedback as fbsvc
from app.services.group_view import parse_group_md
from app.services.report_view import _fb_chat_data, _fb_group_uploader
from app.web import (
    _error_page, _fb_json_error, _render, _sees_all_reports, _uploader_filter, fmt_dt, get_current_user,
    require_admin,
)

logger = logging.getLogger("analis")

router = APIRouter()


def _fb_group_link(row: dict) -> Optional[str]:
    """Ссылка на «Итог» группы: страница спора, а если её переписку удалили — отчёт той же загрузки."""
    if row.get("analysis_exists"):
        return f"/analysis/{row['analysis_id']}#itog"
    rows = scope_rows(row.get("scope"))
    return f"/analysis/{rows[0]['id']}#itog" if rows else None


def _fb_row_allowed(user: dict, row: dict) -> bool:
    # Главный админ — все споры, остальные админы — по своим загрузкам (как и отчёты).
    # Спор по сводке — по группе (scope), а не по странице: страницу могли удалить
    owner = _fb_group_uploader(row)
    return _sees_all_reports(user) or (owner is not None and owner == user.get("id"))


@router.get("/admin/feedback", response_class=HTMLResponse)
async def admin_feedback_page(request: Request, status: str = "open"):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") != "admin":
        return _error_page(request, 403)
    if status not in FB_TABS:
        status = "open"
    uf = _uploader_filter(current_user)
    items = _fb_admin_items(list_ai_feedback(None if status == "all" else status, uploaded_by=uf))
    return _render("admin_feedback.html", {
        "request": request, "current_user": current_user, "items": items, "status": status,
        "open_count": count_open_ai_feedback(uf),
        # Открытые споры, пункта которых уже нет в отчёте — их можно закрыть разом
        "outdated_open": sum(1 for f in items if f["status"] == "open" and f["in_report"] is False),
    })


FB_TABS = ("open", "accepted", "rejected", "outdated", "all")


def _fb_admin_items(rows: list) -> list:
    """Споры для админки + «пункт уже не в отчёте» (in_report=False) и ссылка на отчёт.

    Хеш пункта сверяем с текущим разбором/сводкой (с кэшем на отчёт и группу)."""
    chat_cache: dict = {}
    group_cache: dict = {}
    items = []
    for row in rows:
        in_report, link = None, None
        try:
            if row["scope_kind"] == "group":
                # Сводка живёт по группе — страница спора могла быть удалена
                key = (row["operator_id"], row["stage"], row["scope"])
                if key not in group_cache:
                    gs = get_group_summary(*key) if row["operator_id"] else None
                    group_cache[key] = (fbsvc.hashes_of(fbsvc.group_items(parse_group_md(gs["content_md"])))
                                        if gs and gs.get("content_md") else set(), _fb_group_link(row))
                hashes, link = group_cache[key]
                # Сводка старого формата (одна на все загрузки оператора) — архив: в отчётах её нет
                in_report = scope_batch(row["scope"]) is not None and row["item_hash"] in hashes
            elif row.get("analysis_exists"):
                aid = row["analysis_id"]
                if aid not in chat_cache:
                    chat_cache[aid] = fbsvc.hashes_of(fbsvc.chat_items(_fb_chat_data(aid)))
                in_report = row["item_hash"] in chat_cache[aid]
                link = f"/analysis/{aid}#detail"
        except Exception:
            logger.exception("feedback presence check failed for %s", row.get("id"))
        items.append({
            **row,
            "type_label": fbsvc.TYPE_LABELS.get(row["item_type"], row["item_type"]),
            "status_label": fbsvc.STATUS_LABELS.get(row["status"], row["status"]),
            "in_report": in_report,
            "link": link,
            "created": fmt_dt(row.get("created_at")),
        })
    return items


@router.post("/admin/feedback/close-outdated")
async def admin_feedback_close_outdated(request: Request, current_user: dict = Depends(require_admin)):
    """«Закрыть все устаревшие»: открытые споры, пункта которых уже нет в отчёте, → статус outdated."""
    uf = _uploader_filter(current_user)
    uid = current_user.get("id")
    n = 0
    for f in _fb_admin_items(list_ai_feedback("open", uploaded_by=uf)):
        if f["in_report"] is False and _fb_row_allowed(current_user, f):
            resolve_ai_feedback(f["id"], "outdated", None, uid)
            n += 1
    return RedirectResponse(url=f"/admin/feedback?status=open&closed={n}", status_code=303)


@router.post("/admin/feedback/{fid}/{action}")
async def admin_feedback_action(fid: int, action: str, request: Request, back: str = Form("open"),
                                current_user: dict = Depends(require_admin)):
    row = get_ai_feedback(fid)
    wants_json = "application/json" in (request.headers.get("accept") or "")
    if not row or not _fb_row_allowed(current_user, row) or action not in ("accept", "reject", "unhide", "outdate"):
        if wants_json:
            return _fb_json_error("Спор не найден", 404)
        return RedirectResponse(url="/admin/feedback", status_code=303)
    uid = current_user.get("id")
    if action == "accept":
        resolve_ai_feedback(fid, "accepted", True, uid)
    elif action == "reject":
        resolve_ai_feedback(fid, "rejected", False, uid)
    elif action == "outdate":
        # Только если пункта действительно уже нет в отчёте (проверяем на сервере, не верим кнопке)
        if _fb_admin_items([row])[0]["in_report"] is not False:
            if wants_json:
                return _fb_json_error("Пункт ещё в отчёте — закрыть как устаревший нельзя", 409)
            back = back if back in FB_TABS else "open"
            return RedirectResponse(url=f"/admin/feedback?status={back}&error=not_outdated", status_code=303)
        # Закрываем без решения по существу, скрытие не трогаем
        resolve_ai_feedback(fid, "outdated", None, uid)
    else:
        resolve_ai_feedback(fid, None, None, uid, unhide_item=True)
    if wants_json:
        return JSONResponse({"ok": True})
    back = back if back in FB_TABS else "open"
    return RedirectResponse(url=f"/admin/feedback?status={back}", status_code=303)
