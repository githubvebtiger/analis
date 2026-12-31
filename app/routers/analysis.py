"""Страница отчёта и всё, что из неё читается: выгрузки, выдержка PDF, опрос ai-status, удаление."""
from __future__ import annotations

import json
import logging
import re
from typing import Optional
from urllib.parse import quote

from app import errors
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app.db import (
    delete_batch, get_analysis_by_id, get_analyses_for_batch, get_batch_titles, get_group_summary, get_operator_by_id,
    get_operator_uploads, get_transcript_ids, list_ai_feedback_for_analyses, list_ai_feedback_for_group,
    list_group_qa, list_scripts, set_batch_title, set_batch_curated, set_interim, set_batch_stage,
)
from app.groups import batch_key, group_rows
from app.security import csrf_from_request
from app.services import analyses_filter as afilter
from app.services.ai_jobs import _llm_from_row
from app.services.export_md import build_export_markdown
from app.terms import human_terms
from app.services.export_pdf import build_digest_html, html_to_pdf
from app.services.llm_analysis import qual_md_from_llm
from app.services.reply_stats import load_replies
from app.services.report_view import (
    _ai_busy, _ai_missing, _attach_ai, ai_progress, _fb_export_llm, _fb_group_md, _fb_hidden_chat, _group_ctx,
    _group_meta, _group_ver, _history_view, _panel_vers, _prev_upload, _qa_view, _report_ai_cost, _report_feedback,
    attach_daily,
)
from app.web import (
    _analyses_visible, _budget_note, _can_access_analysis, _error_page, _is_admin, _qint, _render, _render_md,
    _scope_for, _sees_all_reports, _uploader_filter, get_current_user, require_admin, templates,
)
from src.reply_pool import pool

logger = logging.getLogger("analis")

router = APIRouter()


def _skipped_notice(raw, refreshed_raw=None) -> str:
    try:
        n = int(raw or 0)
        k = int(refreshed_raw or 0)
    except ValueError:
        return ""
    if n <= 0:
        return ""
    text = (f"Пропущено файлов: {n} — они уже были загружены раньше "
            "(вами или к этому оператору). Остальные добавлены в анализ.")
    if k > 0:
        text += (f" У {k} из них обновлён текст переписки: теперь в нём видны голосовые, фото и стикеры. "
                 "Чтобы ИИ учёл новый текст, нажмите «Пересоздать разбор» у этих переписок.")
    return text


def _attach_similar_clients(results: list, operator_id) -> None:
    """П.23: варианты написания одного имени разбивают профиль клиента на два.
    Для каждой переписки — самое похожее имя клиента этого оператора (не точное совпадение,
    сходство ≥ 0.85): в карточке покажем «похоже на …»."""
    import difflib
    if not operator_id:
        return
    from app.db import get_client_names
    from src.vk_parser import _name_key
    names = get_client_names(operator_id)
    if not names:
        return
    generic = ("", "неизвестный клиент", "клиент", "собеседник", "default_operator", "клиент 1")
    for r in results:
        cn = ((r.get("chat") or {}).get("client_name") or "").strip()
        r["similar_client"] = None            # ключ есть у всех строк — шаблон и тесты читают его напрямую
        if _name_key(cn) in generic:
            continue
        key = _name_key(cn)
        best_name, best_ratio = "", 0.0
        for name in names:
            nk = _name_key(name)
            if nk == key:
                continue                      # тот же клиент — не «похожий»
            ratio = difflib.SequenceMatcher(None, key, nk).ratio()
            if ratio >= 0.85 and ratio > best_ratio:
                best_name, best_ratio = name, ratio
        r["similar_client"] = best_name or None


def _old_notice(raw) -> str:
    """Переписки длиннее ~2 лет: «круги по дням» их не считает — предупреждение после загрузки (п.25)."""
    try:
        n = int(raw or 0)
    except ValueError:
        return ""
    if n <= 0:
        return ""
    return (f"Среди загруженных переписок {n} длиннее двух лет: у таких «круги по дням» не считаются — "
            "дневная активность в отчёте может быть неполной.")


def _upload_info(current_user: dict, db_analysis: dict, op_rows: list) -> dict:
    """Шапка отчёта: название и дата загрузки, дата дозагрузки, сколько ещё анализов оператора
    на этом этапе видит пользователь (столько же строк покажет список по ссылке)."""
    key = batch_key(db_analysis)
    others = [u for u in get_operator_uploads(db_analysis.get("operator_id"), db_analysis.get("stage") or 2,
                                              _uploader_filter(current_user))
              if u["batch_id"] != key] if db_analysis.get("operator_id") else []
    dates = sorted(a.get("created_at") or "" for a in op_rows)
    return {"title": get_batch_titles([key]).get(key) or "",
            "at": dates[0] if dates else "",
            # Дозагрузка в другой день — показываем, чтобы дата анализа не вводила в заблуждение
            "added_at": dates[-1] if dates and dates[-1][:10] != dates[0][:10] else "",
            "others": len(others)}


@router.get("/analysis/{analysis_id}", response_class=HTMLResponse)
async def view_analysis(request: Request, analysis_id: str):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)

    try:
        db_analysis = get_analysis_by_id(int(analysis_id))
    except Exception:
        db_analysis = None

    # Нет такого и чужой — одинаково 404: не раскрываем, что отчёт существует
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        return _error_page(request, 404, "Возможно, его удалили или он загружен другим пользователем.",
                           "Отчёт не найден")

    op_id = db_analysis.get("operator_id")
    cur_stage = db_analysis.get("stage") or 2
    # Отчёт — по одной загрузке: её переписки, её сводка ИИ, вопросы и споры (app/groups.py)
    op_rows = group_rows(db_analysis)

    def _normalize_elaboration(qual: dict) -> dict:
        if not qual:
            return qual
        q = dict(qual)
        elab = q.get("elaboration")
        if isinstance(elab, str) and "turn_index" in elab:
            m = re.search(r"turn_index=(\d+)", elab)
            if m:
                q["elaboration"] = {"turn_index": int(m.group(1)), "text": elab}
        return q

    results = []
    declared_total = parsed_total = 0
    active_index = 0
    # Тексты переписок читаем, только если нужен значок скрипта; иначе — флаги одним запросом
    if cur_stage == 1:
        from src.nabiv_scripts import nabiv_scripts
        need_script = bool(nabiv_scripts()) or bool(list_scripts(1))
    else:
        need_script = bool(list_scripts(2))
    with_text = get_transcript_ids([a.get("id") for a in op_rows])
    for a in op_rows:
        if a.get("id") == int(analysis_id):
            active_index = len(results)
        try:
            fa = json.loads(a.get("full_analysis_json") or "{}")
        except Exception:
            fa = {}
        declared_total += a.get("declared_messages") or 0
        parsed_total += a.get("parsed_messages") or 0
        fa_results = fa.get("results", [])
        for r in fa_results:
            chat = r.get("chat") if isinstance(r, dict) else None
            chat_dict = chat if isinstance(chat, dict) else {"client_name": getattr(chat, "client_name", "клиент") if chat else "клиент"}
            nr = dict(r) if isinstance(r, dict) else {}
            nr["chat"] = chat_dict
            if "qualitative" in nr:
                nr["qualitative"] = _normalize_elaboration(nr["qualitative"])
            # Счётчик сообщений хранится на строке анализа — он относится к чату,
            # только если в строке одна переписка
            if len(fa_results) == 1:
                nr["msg_count"] = a.get("parsed_messages")
                # Сколько сообщений из заявленных в файле распознать не удалось (до 5% — файл всё равно принимаем)
                nr["msg_missed"] = max(0, (a.get("declared_messages") or 0) - (a.get("parsed_messages") or 0))
            results.append(_attach_ai(nr, a.get("id"), a.get("stage") or 2, with_script=need_script,
                                      llm=_llm_from_row(a), has_transcript=a.get("id") in with_text,
                                      interim=bool(a.get("interim")), interim_at=a.get("interim_at"),
                                      text_updated_at=a.get("text_updated_at")))

    attach_daily(results, op_rows)
    _attach_similar_clients(results, op_id)

    op_chars = sum((r.get("metrics") or {}).get("chars_operator") or 0 for r in results)
    cl_chars = sum((r.get("metrics") or {}).get("chars_client") or 0 for r in results)
    ns = [(r.get("metrics") or {}).get("n_response") or 0 for r in results]
    total_n = sum(ns)
    mins = [(r.get("metrics") or {}).get("min_response_seconds") for r in results
            if (r.get("metrics") or {}).get("min_response_seconds") is not None]
    maxs = [(r.get("metrics") or {}).get("max_response_seconds") for r in results
            if (r.get("metrics") or {}).get("max_response_seconds") is not None]
    missed = [r for r in results if r.get("msg_missed")]
    unique_clients = len({((r.get("chat") or {}).get("client_name") or "").strip()
                          for r in results if (r.get("chat") or {}).get("client_name")})
    analysis = {
        "results": results,
        # По всем ответам загрузки сразу — как в админке и статистике (не медиана медиан)
        "reply": pool(r["replies"] for r in results),
        "avg_min_response": (sum(mins) / len(mins)) if mins else None,
        "avg_max_response": (sum(maxs) / len(maxs)) if maxs else None,
        "total_op_chars": op_chars,
        "total_cl_chars": cl_chars,
        "avg_ratio": (op_chars / cl_chars) if cl_chars else None,
        "total_n": total_n,
        "missed": missed,
        "missed_n": sum(r["msg_missed"] for r in missed),
        "declared_messages": declared_total,
        "parsed_messages": parsed_total,
        "client_profiles": {},
        "unique_clients": unique_clients,
    }

    scope = _scope_for(current_user, db_analysis)
    group_summary = get_group_summary(op_id, cur_stage, scope) if op_id else None
    group_meta, group_state, group_pending = _group_meta(group_summary, op_id, cur_stage, scope)
    ai_running = "running" in (group_state, group_pending) or any(_ai_busy(r) for r in results)

    op = get_operator_by_id(op_id) if op_id else None
    chat_names = [(r.get("chat") or {}).get("client_name") for r in results]
    qa_items = ([_qa_view(q, chat_names) for q in list_group_qa(op_id, cur_stage, _scope_for(current_user, db_analysis))]
                if op_id and cur_stage == 2 else [])
    gv = (_group_ctx(results, cur_stage, group_summary.get("content_md"),
                     _history_view(op_id, cur_stage, _scope_for(current_user, db_analysis), group_summary),
                     prev_upload=_prev_upload(db_analysis))
          if group_state == "done" else None)
    # Споры «Не согласен» и плашка устаревшей сводки (services/report_view.py)
    chat_fb_rows = list_ai_feedback_for_analyses([r.get("analysis_id") for r in results])
    group_fb_rows = list_ai_feedback_for_group(op_id, cur_stage, scope) if op_id else []
    fb = _report_feedback(current_user, results, gv, op_id, cur_stage, scope, group_summary,
                          chat_rows=chat_fb_rows, group_rows=group_fb_rows)
    # Версии блоков ИИ: опрос статуса присылает только изменившиеся
    ai_vers = _panel_vers(results, chat_fb_rows, _is_admin(current_user))
    group_ver = _group_ver(group_meta, group_state, group_pending, results, group_fb_rows,
                           _is_admin(current_user), len(op_rows))
    return _render("dashboard.html", {
        "fb": fb,
        "qa_items": qa_items,
        "request": request,
        "analysis": analysis,
        "analysis_id": analysis_id,
        "operator_name": (op or {}).get("name") or "",
        "stage_label": "Набивщик" if cur_stage == 1 else "Продажник",
        # Дозагрузка кладёт файлы в группу загрузившего — кнопку даём только в своей группе
        "can_add": bool(op) and db_analysis.get("uploaded_by") == current_user.get("id"),
        # Текст собираем на сервере — по ссылке нельзя подсунуть произвольную надпись
        "notice": _skipped_notice(request.query_params.get("skipped"), request.query_params.get("refreshed")),
        # П.25: слишком старые переписки ломают «круги по дням» — предупреждаем при загрузке
        "old_notice": _old_notice(request.query_params.get("old")),
        # Разбор не запустился (кнопка без скрипта): причина — фиксированным текстом, не из адреса
        "ai_notice": ("Разбор не запущен: текст этой переписки не сохранён. Загрузите её файл заново."
                      if request.query_params.get("llm_error") else ""),
        "active_index": active_index,
        "upload": _upload_info(current_user, db_analysis, op_rows),
        "operator_id": op_id,
        "current_user": current_user,
        # Полный текст сводки — без скрытых после спора пунктов (кроме админа)
        "group_summary_html": _render_md(_fb_group_md(current_user, op_id, cur_stage, _scope_for(current_user, db_analysis),
                                                      group_summary.get("content_md"))) if group_state == "done" else "",
        "gv": gv,
        "group_summary_meta": group_meta,
        "group_state": group_state,
        "group_pending": group_pending,
        "ai_running": ai_running,
        "ai_vers": ai_vers,
        "group_ver": group_ver,
        "cur_stage": cur_stage,
        # Счётчики для подтверждений «Пересоздать / Сгенерировать» (data-атрибуты #ai-cost), без цен.
        # Предупреждение о превышении бюджета ИИ — только главному админу и без сумм.
        "ai_cost": {**_report_ai_cost(cur_stage, op_rows, with_text),
                    "budget_note": _budget_note(False) if _sees_all_reports(current_user) else ""},
    })


@router.get("/analysis/{analysis_id}/export")
async def export_analysis(analysis_id: str, request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except Exception:
        raise HTTPException(404)
    db_analysis = get_analysis_by_id(aid)
    if not _can_access_analysis(current_user, db_analysis):
        raise HTTPException(404)
    op_id = db_analysis.get("operator_id")
    cur_stage = db_analysis.get("stage") or 2
    rows = group_rows(db_analysis)
    gs = get_group_summary(op_id, cur_stage, _scope_for(current_user, db_analysis)) if op_id else None
    # Скрытые после спора пункты в выгрузку не попадают ни у кого (споры — services/report_view.py)
    body = human_terms(build_export_markdown(
        cur_stage,
        rows,
        _fb_export_llm(_fb_hidden_chat(rows)),
        group_md=_fb_group_md(None, op_id, cur_stage, _scope_for(current_user, db_analysis),
                              (gs.get("content_md") or "") if gs else ""),
        replies=await run_in_threadpool(load_replies, op_id, None),
    ))
    filename = f"analis-{aid}.md"
    return Response(
        content=body.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analysis/{analysis_id}/digest.pdf")
async def digest_pdf(analysis_id: str, request: Request, chats: int = 0):
    """Выдержка для сейлов (только продажник): сводка группы, по желанию — разборы переписок."""
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        db_analysis = get_analysis_by_id(int(analysis_id))
    except Exception:
        db_analysis = None
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        raise HTTPException(404)
    cur_stage = db_analysis.get("stage") or 2
    if cur_stage != 2:
        raise HTTPException(404)
    op_id = db_analysis.get("operator_id")
    rows = group_rows(db_analysis)
    gs = get_group_summary(op_id, cur_stage, _scope_for(current_user, db_analysis)) if op_id else None
    # Во время пересборки отдаём прошлую версию сводки, если она есть
    group_md = (gs or {}).get("content_md") or ""
    # Скрытые после спора пункты в выдержку не попадают ни у кого
    group_md = _fb_group_md(None, op_id, cur_stage, _scope_for(current_user, db_analysis), group_md)
    get_llm = _fb_export_llm(_fb_hidden_chat(rows))
    chat_mds = []
    # Сводки нет (одна переписка) — без разборов выдержка была бы пустой
    if chats or not group_md:
        for a in rows:
            name = a.get("client_name") or "Собеседник"
            chat_mds.append((name, qual_md_from_llm(get_llm(a.get("id")), name)))
    op = get_operator_by_id(op_id) if op_id else None
    op_name = (op or {}).get("name") or ""
    gmeta = _group_meta(gs, op_id, cur_stage, _scope_for(current_user, db_analysis))[0]
    date = ((gmeta or {}).get("created_at") or db_analysis.get("created_at") or "")[:10]
    qa = [{"question": q["question"], "answer_md": q["answer_md"]}
          for q in list_group_qa(op_id, cur_stage, _scope_for(current_user, db_analysis))
          if q["status"] == "done"] if op_id and group_md else []
    html = build_digest_html(op_name, "Продажник", len(rows), date, group_md, chats=chat_mds, qa=qa)
    pdf = await run_in_threadpool(html_to_pdf, html)
    fname = f"{op_name or 'analis'}_продажник_{date or analysis_id}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=\"analis-{analysis_id}.pdf\"; filename*=UTF-8''{quote(fname, safe='')}"},
    )


@router.api_route("/analysis/{analysis_id}/ai-status", methods=["GET", "POST"])
async def ai_status(analysis_id: str, request: Request):
    """Состояние блоков ИИ для точечного обновления страницы.

    POST {"have": {analysis_id: версия}, "group": версия} — отдаём HTML только панелей
    с другой версией (и «Итог», если он изменился) + версии всех. GET — все панели, как раньше.
    """
    current_user = get_current_user(request)
    if not current_user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    try:
        aid = int(analysis_id)
    except Exception:
        return JSONResponse({"error": errors.NOT_FOUND}, status_code=400)
    db_analysis = get_analysis_by_id(aid)
    if not _can_access_analysis(current_user, db_analysis):
        return JSONResponse({"error": "Нет доступа к этому отчёту."}, status_code=403)
    have, have_group = None, None
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            if isinstance(body.get("have"), dict):
                have = {str(k): str(v) for k, v in body["have"].items()}
            if isinstance(body.get("group"), str):
                have_group = body["group"]
    payload = await run_in_threadpool(_ai_status_payload, current_user, db_analysis, analysis_id,
                                      csrf_from_request(request), have, have_group)
    return JSONResponse(payload)


def _ai_status_payload(current_user: dict, db_analysis: dict, analysis_id: str, csrf: str,
                       have: Optional[dict], have_group: Optional[str]) -> dict:
    op_id = db_analysis.get("operator_id")
    cur_stage = db_analysis.get("stage") or 2
    scope = _scope_for(current_user, db_analysis)
    op_rows = group_rows(db_analysis)

    def _render_partial(name, ctx):
        ctx.setdefault("csrf_token", csrf)
        return templates.env.get_template(name).render(**ctx)

    # Разбор — из уже загруженных строк (a.* содержит llm_qualitative_json), наличие текста — одним запросом
    with_text = get_transcript_ids([a.get("id") for a in op_rows])
    attached = [
        # Панели разбора значок скрипта не показывают — при опросе не считаем
        _attach_ai({"analysis_id": a.get("id"), "client_name": a.get("client_name")}, a.get("id"),
                   a.get("stage") or 2, with_script=False, llm=_llm_from_row(a),
                   has_transcript=a.get("id") in with_text, interim=bool(a.get("interim")),
                   interim_at=a.get("interim_at"), text_updated_at=a.get("text_updated_at"))
        for a in op_rows
    ]
    any_running = any(_ai_busy(r) for r in attached)
    admin = _is_admin(current_user)
    chat_fb_rows = list_ai_feedback_for_analyses([a.get("id") for a in op_rows])
    group_fb_rows = list_ai_feedback_for_group(op_id, cur_stage, scope) if op_id else []
    vers = _panel_vers(attached, chat_fb_rows, admin)

    # Статус сводки считаем как на странице отчёта (при любом числе переписок),
    # иначе страница и опрос расходятся во мнении, идёт ли работа ИИ
    gs = get_group_summary(op_id, cur_stage, scope) if op_id else None
    gmeta, gstate, gpending = _group_meta(gs, op_id, cur_stage, scope)
    if "running" in (gstate, gpending):
        any_running = True
    is_group = len(op_rows) > 1
    gver = _group_ver(gmeta, gstate, gpending, attached, group_fb_rows, admin, len(op_rows))

    changed = [r for r in attached if have is None or have.get(str(r["analysis_id"])) != vers[r["analysis_id"]]]
    group_changed = is_group and (have_group is None or have_group != gver)
    panels, group_html = {}, ""
    if changed or group_changed:
        gv = (_group_ctx(attached, cur_stage, gs.get("content_md"), _history_view(op_id, cur_stage, scope, gs),
                         prev_upload=_prev_upload(db_analysis))
              if group_changed and gstate == "done" else None)
        # Споры считаем до отрисовки панелей: не-админам скрытые пункты вырезаются из данных
        fb = _report_feedback(current_user, attached, gv, op_id, cur_stage, scope, gs,
                              chat_rows=chat_fb_rows, group_rows=group_fb_rows)
        for r in changed:
            panels[str(r["analysis_id"])] = _render_partial("_ai_panel.html", {"r": r, "fb": fb})
        if group_changed:
            group_html = _render_partial("_ai_group.html", {
                "group_state": gstate,
                "group_pending": gpending,
                "group_summary_html": _render_md(_fb_group_md(current_user, op_id, cur_stage, scope,
                                                              gs.get("content_md"))) if gstate == "done" else "",
                "gv": gv,
                "group_summary_meta": gmeta,
                "analysis_id": analysis_id,
                "fb": fb,
            })

    head = _render_partial("_ai_head.html", {"ai_running": any_running, "analysis_id": analysis_id})
    return {"running": any_running, "head": head, "panels": panels, "group": group_html,
            "progress": ai_progress(attached, gstate, gpending, is_group),
            "vers": {str(k): v for k, v in vers.items()}, "gver": gver if is_group else "",
            # Для подтверждения «Собрать сводку»: сколько разборов доделает сборка (#ai-cost data-missing)
            "ai_missing": _ai_missing(cur_stage, op_rows, with_text)}


@router.get("/qualitative")
async def qualitative_index(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if not _is_admin(current_user):
        rows = _analyses_visible(current_user, 1)
        if rows:
            return RedirectResponse(url=f"/analysis/{rows[0]['id']}", status_code=302)
        return RedirectResponse(url="/my", status_code=302)
    return RedirectResponse(url="/analyses", status_code=302)


@router.get("/qualitative/{analysis_id}")
async def view_qualitative(request: Request, analysis_id: str):
    return RedirectResponse(url=f"/analysis/{analysis_id}", status_code=301)


@router.post("/analysis/{analysis_id}/interim", response_class=RedirectResponse)
async def toggle_interim(analysis_id: str, request: Request, value: str = Form("")):
    """Пометка «промежуточная переписка»: ещё идёт — ИИ не снижает оценку за отсутствие финала; баллы считаются как обычно."""
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except ValueError:
        return RedirectResponse(url="/analyses", status_code=303)
    db_analysis = get_analysis_by_id(aid)
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        return _error_page(request, 404, "Возможно, его удалили или он загружен другим пользователем.",
                           "Отчёт не найден")
    changed = set_interim(aid, value == "1")
    logger.info("analysis %s interim=%s by %s", aid, value == "1", current_user.get("username"))
    if changed and int(db_analysis.get("stage") or 2) == 2:
        _recheck_after_interim(aid)
    return RedirectResponse(url=f"/analysis/{aid}", status_code=303)


def _recheck_after_interim(aid: int) -> None:
    """Отметка «ещё идёт» сменилась — исход и разметку продажника ИИ определял при другой: заново,
    при тех же условиях, что после загрузки (автоматический ИИ включён; у разметки — и бюджет не исчерпан)."""
    from app.services import outcomes, seller_tags
    from app.services.ai_auto import auto_ai
    if not auto_ai():
        return
    try:
        outcomes.start_outcomes([aid])
    except Exception:
        logger.exception("outcome recheck after interim failed: %s", aid)
    try:
        seller_tags.after_analysis(aid)
    except Exception:
        logger.exception("seller tags recheck after interim failed: %s", aid)


_TITLE_NEXT_RE = re.compile(r"/analyses(\?[^\s#]{0,400})?")


@router.post("/analysis/{analysis_id}/title", response_class=RedirectResponse)
async def set_upload_title(analysis_id: str, request: Request, title: str = Form(""), next: str = Form("")):
    """Название загрузки (общее для всех её переписок). Пустое — убрать. Права — как на сам отчёт."""
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except ValueError:
        return RedirectResponse(url="/analyses", status_code=303)
    if not 0 < aid < 2 ** 63:   # за пределами целого SQLite — такого анализа нет
        return RedirectResponse(url="/analyses", status_code=303)
    db_analysis = get_analysis_by_id(aid)
    if not db_analysis or not _can_access_analysis(current_user, db_analysis):
        return _error_page(request, 404, "Возможно, его удалили или он загружен другим пользователем.",
                           "Отчёт не найден")
    set_batch_title(batch_key(db_analysis), afilter.clean_title(title))
    logger.info("upload title of analysis %s set by %s", aid, current_user.get("username"))
    # Возврат — только на список анализов (с теми же фильтрами), не на произвольный адрес
    return RedirectResponse(url=next if _TITLE_NEXT_RE.fullmatch(next or "") else "/analyses", status_code=303)


@router.post("/analysis/{analysis_id}/curated", response_class=RedirectResponse)
async def set_upload_curated(analysis_id: str, request: Request, value: str = Form("0"), next: str = Form(""),
                             current_user: dict = Depends(require_admin)):
    """Пометка «выборочная загрузка» (curated): батч набран вручную (например, «неудачные переписки»).
    Сравнение на странице продажника предупредит: часть разницы — артефакт отбора, а не динамика.
    Только админ; возврат — на список анализов (с теми же фильтрами), не на произвольный адрес."""
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except ValueError:
        return RedirectResponse(url="/analyses", status_code=303)
    if not 0 < aid < 2 ** 63:
        return RedirectResponse(url="/analyses", status_code=303)
    db_analysis = get_analysis_by_id(aid)
    if not db_analysis:
        return _error_page(request, 404, "Возможно, его удалили.", "Отчёт не найден")
    set_batch_curated(batch_key(db_analysis), value == "1")
    logger.info("upload %s curated=%s set by %s", aid, value, current_user.get("username"))
    return RedirectResponse(url=next if _TITLE_NEXT_RE.fullmatch(next or "") else "/analyses", status_code=303)


@router.post("/analysis/{analysis_id}/stage", response_class=RedirectResponse)
async def set_upload_stage(analysis_id: str, request: Request, value: str = Form("2"), next: str = Form(""),
                           current_user: dict = Depends(require_admin)):
    """Смена этапа загрузки (набивщик ↔ продажник) — п.7 плана: этап при загрузке выбирали
    вручную, ошибка отравляет статистику навсегда. Меняется вся загрузка (одна роль на весь батч).
    Только админ; возврат — на список анализов (с теми же фильтрами), не на произвольный адрес."""
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    try:
        aid = int(analysis_id)
    except ValueError:
        return RedirectResponse(url="/analyses", status_code=303)
    if not 0 < aid < 2 ** 63:
        return RedirectResponse(url="/analyses", status_code=303)
    db_analysis = get_analysis_by_id(aid)
    if not db_analysis:
        return _error_page(request, 404, "Возможно, его удалили.", "Отчёт не найден")
    new_stage = 1 if str(value).strip() == "1" else 2
    n = set_batch_stage(batch_key(db_analysis), new_stage)
    logger.info("upload %s stage=%s (%s row(s)) set by %s", aid, new_stage, n, current_user.get("username"))
    # Стали продажниками — исход и разметку ИИ определяли при другой роли: переразметить в фон,
    # при тех же условиях, что после загрузки (автоматический ИИ включён)
    if n and new_stage == 2:
        from app.services import outcomes, seller_tags
        from app.services.ai_auto import auto_ai
        if auto_ai():
            rows = get_analyses_for_batch(batch_key(db_analysis))
            try:
                outcomes.start_outcomes([r["id"] for r in rows])
            except Exception:
                logger.exception("outcome recheck after stage change failed")
            for r in rows:
                try:
                    seller_tags.after_analysis(r["id"])
                except Exception:
                    logger.exception("seller tags recheck after stage change failed: %s", r.get("id"))
    return RedirectResponse(url=next if _TITLE_NEXT_RE.fullmatch(next or "") else "/analyses", status_code=303)


@router.post("/analysis/{analysis_id}/delete", response_class=RedirectResponse)
async def delete_analysis_route(analysis_id: str, request: Request, current_user: dict = Depends(require_admin)):
    try:
        aid = int(analysis_id)
        # Удалить можно только загрузку, отчёт которой доступен: главный админ — любую, остальные — свою.
        # Вместе с загрузкой уходят её сводка, вопросы к ИИ и споры — чужое по подобранному id не трогаем
        target = get_analysis_by_id(aid) if 0 < aid < 2 ** 63 else None
        if not target or not _can_access_analysis(current_user, target):
            return _error_page(request, 404, "Возможно, его удалили или он загружен другим пользователем.",
                               "Отчёт не найден")
        n = delete_batch(aid)
        if n:
            logger.info("Batch of %s analyses deleted by admin %s (via %s)", n, current_user.get("username"), aid)
        return RedirectResponse(url="/analyses?deleted=1", status_code=303)
    except Exception as e:
        logger.error("Failed to delete analysis %s: %s", analysis_id, e)
        return RedirectResponse(url="/analyses?error=delete_failed", status_code=303)
