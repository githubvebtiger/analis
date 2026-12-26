"""Кнопки ИИ в отчёте: разбор, сводка, «ИИ-отчёт», вопросы к ИИ, «Не согласен»."""
from __future__ import annotations

import logging
import os
from urllib.parse import quote

from app import errors
from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app import jobs
from app.db import (
    add_ai_feedback, add_group_qa, claim_group_running, claim_llm_running,
    get_analysis_by_id, get_chat_transcript, get_group_qa, get_group_summary, group_qa_running,
    list_ai_feedback_for_analyses, list_ai_feedback_for_group,
)
from app.services import ai_feedback as fbsvc
from app.services.ai_jobs import _gen_group_worker, _gen_report_worker, _gen_single_then_group, _qa_worker
from app.services.group_view import parse_group_md
from app.services.report_view import _fb_chat_data, _qa_view
from app.groups import batch_key, group_rows
from app.web import _can_access_analysis, _fb_json_error, _model_name, _scope_for, get_current_user

logger = logging.getLogger("analis")

router = APIRouter()


def _group_of(current_user: dict, db_analysis: dict):
    """(оператор, этап, scope, строки группы) — та же группа, что на странице отчёта: загрузка этой переписки."""
    return (db_analysis.get("operator_id"), db_analysis.get("stage") or 2,
            _scope_for(current_user, db_analysis), group_rows(db_analysis))


@router.post("/analysis/{analysis_id}/ask")
async def ask_ai(analysis_id: str, request: Request, question: str = Form("")):
    """Вопрос к ИИ по вердикту группы (только продажник)."""
    current_user = get_current_user(request)
    if not current_user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    try:
        db_analysis = get_analysis_by_id(int(analysis_id))
    except Exception:
        db_analysis = None
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        return JSONResponse({"error": "Нет доступа к этому отчёту."}, status_code=403)
    op_id, stage, scope, rows = _group_of(current_user, db_analysis)
    if stage != 2 or not op_id:
        return JSONResponse({"error": "Вопросы доступны только в анализе продажника"}, status_code=400)
    question = (question or "").strip()
    if len(question) < 3 or len(question) > 1000:
        return JSONResponse({"error": "Вопрос — от 3 до 1000 символов"}, status_code=400)
    gs = get_group_summary(op_id, stage, scope)
    if not (gs and gs.get("content_md")):
        return JSONResponse({"error": "Сначала нужна сводка по группе"}, status_code=400)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return JSONResponse({"error": errors.AI_NO_KEY}, status_code=400)
    if group_qa_running(op_id, stage, scope):
        return JSONResponse({"error": "ИИ ещё отвечает на прошлый вопрос — дождитесь ответа"}, status_code=429)
    qid = add_group_qa(op_id, stage, scope, question, current_user.get("id"))
    jobs.start(f"qa-{qid}", _qa_worker, qid, op_id, stage, scope, rows, question)
    q = get_group_qa(qid) or {}
    q["asked_by_name"] = current_user.get("username")
    return JSONResponse(_qa_view(q))


@router.get("/analysis/{analysis_id}/ask/{qid}")
async def ask_status(analysis_id: str, qid: int, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    try:
        db_analysis = get_analysis_by_id(int(analysis_id))
    except Exception:
        db_analysis = None
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        return JSONResponse({"error": "Нет доступа к этому отчёту."}, status_code=403)
    op_id, stage, scope, rows = _group_of(current_user, db_analysis)
    q = get_group_qa(qid)
    # Вопрос чужой группы по этому адресу не отдаём
    if not q or (q["operator_id"], q["stage"], q["scope"]) != (op_id, stage, scope):
        return JSONResponse({"error": "Вопрос не найден — обновите страницу."}, status_code=404)
    return JSONResponse(_qa_view(q, [a.get("client_name") for a in rows]))


@router.post("/analysis/{analysis_id}/ai-report", response_class=RedirectResponse)
async def generate_ai_report(analysis_id: str, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except Exception:
        return RedirectResponse(url="/analyses", status_code=303)
    db_analysis = get_analysis_by_id(aid)
    if not _can_access_analysis(current_user, db_analysis):
        return RedirectResponse(url="/analyses", status_code=303)

    op_id, stage, scope, rows = _group_of(current_user, db_analysis)
    key = f"report-{op_id}-{stage}-{scope}"
    back = RedirectResponse(url=f"/analysis/{aid}", status_code=303)
    if jobs.is_running(key):
        return back
    # Захват в БД — от второго клика в соседнем воркере gunicorn: сводку уже собирают — отчёт уже идёт
    group_owned = len(rows) >= 2
    if group_owned and not claim_group_running(op_id, stage, scope):
        return back
    # Переписки, которые прямо сейчас разбирают в другом месте, не трогаем
    own = {a["id"] for a in rows if claim_llm_running(a["id"])}
    if own or group_owned:
        jobs.start(key, _gen_report_worker, op_id, rows, _model_name(), True, stage, scope, own, group_owned)
    return back


@router.post("/analysis/{analysis_id}/qualitative", response_class=RedirectResponse)
async def generate_qualitative(analysis_id: str, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except Exception:
        return RedirectResponse(url="/analyses", status_code=303)

    db_analysis = get_analysis_by_id(aid)
    if not _can_access_analysis(current_user, db_analysis):
        return RedirectResponse(url="/analyses", status_code=303)

    back = f"/analysis/{aid}"
    transcript = get_chat_transcript(aid)
    if not transcript:
        return RedirectResponse(
            url=f"{back}?llm_error=no_text",
            status_code=303,
        )
    # Уже идёт (здесь или в соседнем воркере gunicorn) — второй клик ничего не запускает
    if jobs.is_running(f"single-{aid}") or not claim_llm_running(aid):
        return RedirectResponse(url=back, status_code=303)
    # После разбора сводка группы пересоберётся сама — без плашки «Сводка устарела»
    jobs.start(
        f"single-{aid}",
        _gen_single_then_group,
        aid, transcript, db_analysis.get("client_name") or "Собеседник", _model_name(), db_analysis.get("stage") or 2,
        db_analysis.get("operator_id"), _scope_for(current_user, db_analysis),
    )
    return RedirectResponse(url=back, status_code=303)


@router.post("/analysis/{analysis_id}/summary", response_class=RedirectResponse)
async def generate_group_summary(analysis_id: str, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except Exception:
        return RedirectResponse(url="/analyses", status_code=303)

    db_analysis = get_analysis_by_id(aid)
    if not _can_access_analysis(current_user, db_analysis):
        return RedirectResponse(url="/analyses", status_code=303)

    back = f"/analysis/{aid}"
    op_id, stage, scope, rows = _group_of(current_user, db_analysis)

    gkey = f"group-{op_id}-{stage}-{scope}"
    # Уже собирается (кнопкой, отчётом, здесь или в соседнем воркере) — второй клик ничего не запускает
    if (jobs.is_running(gkey) or jobs.is_running(f"report-{op_id}-{stage}-{scope}")
            or not claim_group_running(op_id, stage, scope)):
        return RedirectResponse(url=back, status_code=303)
    jobs.start(gkey, _gen_group_worker, op_id, rows, _model_name(), stage, scope)
    return RedirectResponse(url=back, status_code=303)


@router.post("/analysis/{analysis_id}/feedback")
async def ai_feedback_add(analysis_id: str, request: Request, kind: str = Form(""), aid: str = Form(""),
                          item_type: str = Form(""), item_text: str = Form(""), comment: str = Form("")):
    """«Не согласен» с пунктом отчёта. Пункт сверяем с текущим разбором/сводкой: оспорить можно только то, что видно."""
    current_user = get_current_user(request)
    if not current_user:
        return _fb_json_error("Вы вышли из системы — войдите заново", 401)
    try:
        db_analysis = get_analysis_by_id(int(analysis_id))
    except Exception:
        db_analysis = None
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        return _fb_json_error("Нет доступа к этому отчёту", 403)
    comment = (comment or "").strip()
    if not comment:
        return _fb_json_error("Напишите, что не так", 400)
    if len(comment) > fbsvc.MAX_COMMENT:
        return _fb_json_error(f"Комментарий — не длиннее {fbsvc.MAX_COMMENT} символов", 400)

    if kind == "group":
        if item_type not in fbsvc.GROUP_TYPES:
            return _fb_json_error("Этот пункт не найден в отчёте — обновите страницу", 400)
        op_id, stage, scope, _ = _group_of(current_user, db_analysis)
        gs = get_group_summary(op_id, stage, scope) if op_id else None
        items = fbsvc.group_items(parse_group_md(gs["content_md"])) if gs and gs.get("content_md") else []
        target_id = db_analysis["id"]
    elif kind == "analysis":
        if item_type not in fbsvc.CHAT_TYPES:
            return _fb_json_error("Этот пункт не найден в отчёте — обновите страницу", 400)
        try:
            target = get_analysis_by_id(int(aid))
        except Exception:
            target = None
        # Разбор — из той же группы, что и страница, и доступный пользователю
        if (not target or not _can_access_analysis(current_user, target)
                or batch_key(target) != batch_key(db_analysis)):
            return _fb_json_error("Нет доступа к этому отчёту", 403)
        op_id, stage, scope = target.get("operator_id"), target.get("stage") or 2, None
        items = fbsvc.chat_items(_fb_chat_data(target["id"]))
        target_id = target["id"]
    else:
        return _fb_json_error("Этот пункт не найден в отчёте — обновите страницу", 400)

    h = fbsvc.item_hash(item_type, item_text or "")
    match = next((o for t, o in items if t == item_type and fbsvc.item_hash(t, fbsvc.item_text(t, o)) == h), None)
    if match is None:
        return _fb_json_error("Этого пункта уже нет в отчёте — обновите страницу", 409)
    rows_of = lambda: (list_ai_feedback_for_group(op_id, stage, scope) if kind == "group"
                       else list_ai_feedback_for_analyses([target_id]))
    # Повторный клик/двойная отправка: открытый спор этого пользователя по пункту уже есть — не дублируем
    dup = next((r for r in rows_of() if r["item_hash"] == h and r["status"] == "open"
                and r["user_id"] == current_user.get("id")), None)
    if dup is None:
        add_ai_feedback(target_id, kind, op_id, stage, scope, item_type, h, fbsvc.item_text(item_type, match),
                        comment, current_user.get("id"))
    e = fbsvc.index_rows(rows_of()).get(h) or {}
    return JSONResponse({"ok": True, "duplicate": dup is not None, "id": dup["id"] if dup else None,
                         "comments": e.get("comments") or []})
