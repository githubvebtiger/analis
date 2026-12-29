"""Списки и обзоры: анализы, статистика, поиск, «На что обратить внимание», кабинет, методичка."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.config import BASE_DIR
from app.db import (
    get_analyses_for_uploader, get_attention_rows, get_batch_titles, get_batch_curated, get_operator_overall_stats,
    get_overall_stats_all, get_search_corpus, get_search_groups, get_transcript_rows, get_upload_rows,
)
from app.services import analyses_filter as afilter, attention as attn, dropped as drp, export_csv
from app.services.ai_feedback import strip_hidden_chat
from app.services.chat_search import search_chats
from app.services.llm_analysis import _normalize_recs, _strip_leaks
from app.services.reply_stats import load_replies
from app.services.report_view import _fb_hidden_chat
from app.web import (
    _analyses_visible, _csv_response, _is_admin, _qint, _render, _render_md, _uploader_filter,
    get_current_user, require_login,
)
from src.reply_pool import pool

logger = logging.getLogger("analis")

router = APIRouter()


STATS_ROWS_MAX = 500


def _stats_rows(current_user: dict, op: str) -> tuple:
    """(строки переписок для /statistics и CSV, операторы, выбранный op_id) — по видимости пользователя."""
    all_rows = _analyses_visible(current_user, 100_000)
    ops = _search_ops(all_rows)
    op_id = _qint(op) if any(o["id"] == _qint(op) for o in ops) else None
    rows = [a for a in all_rows if a.get("operator_id") == op_id] if op_id else all_rows
    replies = load_replies(op_id, _uploader_filter(current_user))
    per_analysis = []
    for a in rows:
        try:
            m = json.loads(a.get("metrics_json") or "{}")
        except Exception:
            m = {}
        per_analysis.append({
            "id": a.get("id"),
            "client_name": a.get("client_name"),
            "operator_id": a.get("operator_id"),
            "operator_name": a.get("operator_name") or "—",
            "filename": a.get("original_filename"),
            "stage": a.get("stage") or 2,
            "created_at": a.get("created_at"),
            "median": m.get("median"),
            "reply": pool([replies.get(a.get("id"))]),
            "min": m.get("min"),
            "max": m.get("max"),
            "n": m.get("n"),
            "chars_op": m.get("chars_op"),
            "chars_cl": m.get("chars_cl"),
            "ratio": (m["chars_op"] / m["chars_cl"]) if m.get("chars_cl") else None,
        })
    return per_analysis, ops, op_id, pool(replies.values())


@router.get("/statistics", response_class=HTMLResponse)
async def statistics_page(request: Request, op: str = ""):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") == "operator":
        return RedirectResponse(url="/my", status_code=302)
    uf = _uploader_filter(current_user)
    per_analysis, ops, op_id, reply = await run_in_threadpool(_stats_rows, current_user, op)
    if op_id:
        overall = get_operator_overall_stats(op_id, uploaded_by=uf)
    else:
        overall = get_overall_stats_all(uploaded_by=uf)
    overall["reply"] = reply
    total_rows = len(per_analysis)
    per_analysis = per_analysis[:STATS_ROWS_MAX]
    return _render("statistics.html", {
        "request": request, "current_user": current_user,
        "overall": overall, "client_profiles": {},
        "per_analysis": per_analysis,
        "ops": ops, "op": op_id, "total_rows": total_rows,
    })


@router.get("/statistics.csv")
async def statistics_csv(request: Request, op: str = ""):
    """CSV переписок со страницы /statistics (все строки, с учётом фильтра оператора). Права — как у страницы."""
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") == "operator":
        return RedirectResponse(url="/my", status_code=302)
    per_analysis, _, op_id, _ = await run_in_threadpool(_stats_rows, current_user, op)
    name = f"statistics_op{op_id}_{datetime.now():%Y-%m-%d}.csv" if op_id else f"statistics_{datetime.now():%Y-%m-%d}.csv"
    return _csv_response(export_csv.STATS_HEADERS, export_csv.stats_rows(per_analysis), name)


@router.get("/analyses", response_class=HTMLResponse)
async def list_analyses(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") == "operator":
        return RedirectResponse(url="/my", status_code=302)
    qp = request.query_params
    uf = _uploader_filter(current_user)
    # Операторы для фильтра — только из доступных пользователю загрузок
    ops = _search_ops(await run_in_threadpool(get_search_groups, uf))
    flt = afilter.parse_params(qp.get("op", ""), qp.get("stage", ""), qp.get("from", ""), qp.get("to", ""),
                               qp.get("sort", ""), ops)
    # Строка списка — одна загрузка; фильтры применяем к загрузкам целиком (пакет не режется по границе дат)
    rows = await run_in_threadpool(get_upload_rows, uf)
    uploads = afilter.group_uploads(rows, await run_in_threadpool(get_batch_titles),
                                    await run_in_threadpool(get_batch_curated))
    # Сколько всего загрузок у оператора — для текста подтверждения удаления
    per_op: dict = {}
    for g in uploads:
        per_op[g["operator_id"]] = per_op.get(g["operator_id"], 0) + 1
    for g in uploads:
        g["op_uploads_n"] = per_op[g["operator_id"]]
    months = afilter.month_sections(afilter.filter_rows(uploads, flt), flt["sort"])
    overall = get_overall_stats_all(uploaded_by=uf)
    overall["reply"] = pool((await run_in_threadpool(load_replies, None, uf)).values())
    # Куда вернуться после переименования: тот же список с теми же фильтрами
    back = {k: v for k, v in (("op", flt["op"]), ("stage", flt["stage"]), ("from", flt["date_from"]),
                              ("to", flt["date_to"]), ("sort", flt["sort"] if flt["sort"] != "date" else "")) if v}
    return _render("analyses.html", {"request": request, "months": months, "current_user": current_user,
                                     "overall": overall, "ops": ops, "flt": flt, "sorts": afilter.SORTS,
                                     "title_max": afilter.TITLE_MAX,
                                     "back_url": "/analyses" + ("?" + urlencode(back) if back else "")})


@router.get("/my", response_class=HTMLResponse)
async def my_cabinet(request: Request, current_user: dict = Depends(require_login)):
    if _is_admin(current_user):
        return RedirectResponse(url="/analyses", status_code=302)
    my_analyses = get_analyses_for_uploader(current_user["id"], 300)
    replies = await run_in_threadpool(load_replies, None, current_user["id"])
    opc, clc, tn = 0, 0, 0
    profs: dict = {}
    for a in my_analyses:
        m = json.loads(a.get("metrics_json") or "{}")
        opc += m.get("chars_op") or 0
        clc += m.get("chars_cl") or 0
        tn += m.get("n") or 0
        nm = a.get("client_name") or "—"
        p = profs.setdefault(nm, {"total_chats": 0, "_chats": []})
        p["total_chats"] += 1
        p["_chats"].append(replies.get(a["id"]))
    for p in profs.values():
        p["reply"] = pool(p.pop("_chats"))
    overall = {
        "reply": pool(replies.get(a["id"]) for a in my_analyses),
        "overall_ratio": (opc / clc) if clc else None,
        "total_op_chars": opc, "total_cl_chars": clc, "total_n": tn, "reports": len(my_analyses),
    }
    report_id = my_analyses[0]["id"] if my_analyses else None
    return _render("my_cabinet.html", {
        "request": request,
        "analyses": my_analyses,
        "client_profiles": profs,
        "current_user": current_user,
        "total_analyses": len(my_analyses),
        "total_chats": len(my_analyses),
        "report_id": report_id,
        "overall": overall,
    })


@router.get("/methodology", response_class=HTMLResponse)
async def methodology(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)

    def _md_html(fname: str) -> str:
        try:
            text = (BASE_DIR / fname).read_text(encoding="utf-8")
        except OSError:
            return "<p>Файл методички не найден.</p>"
        return _render_md(text)

    return _render("methodology.html", {
        "request": request, "current_user": current_user,
        "content_stage1": _md_html("docs/methodology/Методичка_этап1.md"),
        "content_stage2": _md_html("docs/methodology/Методичка_этап2.md"),
    })


_SEARCH_WHO = (("all", "все"), ("client", "собеседник"), ("operator", "оператор"))


def _search_ops(rows: list) -> list:
    ops = {r["operator_id"]: r.get("operator_name") or "—" for r in rows if r.get("operator_id")}
    return sorted(({"id": k, "name": v} for k, v in ops.items()), key=lambda o: o["name"].lower())


SEARCH_PAGE = 50


def _search_run(uploaded_by, op_id, stage, q: str, who: str, page: int = 1) -> dict:
    """Тяжёлая часть /search: транскрипты грузим только под запрос и уже с фильтрами в SQL.
    Страница — по SEARCH_PAGE совпадений; номер за пределами — последняя страница."""
    rows = get_search_corpus(uploaded_by, op_id, stage)
    res = search_chats(rows, q, who, limit=SEARCH_PAGE, offset=(page - 1) * SEARCH_PAGE)
    pages = max(1, -(-res["total"] // SEARCH_PAGE))
    if page > pages:
        page = pages
        res = search_chats(rows, q, who, limit=SEARCH_PAGE, offset=(page - 1) * SEARCH_PAGE)
    res["page"], res["pages"] = page, pages
    return res


@router.get("/search", response_class=HTMLResponse)
async def search_page(request: Request, q: str = "", who: str = "all", op: str = "", stage: str = "",
                      page: str = "1"):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    q = (q or "").strip()[:200]
    who = who if who in dict(_SEARCH_WHO) else "all"
    st = int(stage) if stage in ("1", "2") else None
    is_admin = _is_admin(current_user)
    op_id = _qint(op) if is_admin else None
    # Доступ как в списках: главный админ — все загрузки, остальные — только свои
    uf = _uploader_filter(current_user)
    groups = await run_in_threadpool(get_search_groups, uf)
    # Размер группы — как на странице отчёта: переписки одной загрузки
    group_n = {r.get("batch_id"): r["n"] for r in groups if r.get("batch_id")}
    ops = _search_ops(groups) if is_admin else []
    error, res = "", None
    if q and len(q) < 2:
        error = "Введите хотя бы 2 символа."
    elif q:
        pg = max(1, min(_qint(page) or 1, 10_000))
        res = await run_in_threadpool(_search_run, uf, op_id, st, q, who, pg)
        for g in res["groups"]:
            g["group_n"] = group_n.get(g.get("batch_id"), 1)
        # Ссылки «Назад / Далее» сохраняют фильтры
        from urllib.parse import urlencode
        base = {"q": q, "who": who, "op": op_id or "", "stage": st or ""}
        res["prev_url"] = "/search?" + urlencode({**base, "page": res["page"] - 1}) if res["page"] > 1 else None
        res["next_url"] = ("/search?" + urlencode({**base, "page": res["page"] + 1})
                           if res["page"] < res["pages"] else None)
    return _render("search.html", {
        "request": request,
        "current_user": current_user,
        "q": q, "who": who, "op": op_id, "stage": st,
        "who_options": _SEARCH_WHO,
        "ops": ops,
        "is_admin": is_admin,
        "error": error,
        "res": res,
    })


PUBLIC_URL = (os.getenv("ANALIS_PUBLIC_URL") or "http://185.237.206.142:8082").strip().rstrip("/")


def _attention_ctx(current_user: dict, op: str, stage: str) -> dict:
    """Переписки с проблемами по разбору ИИ — только из загрузок, доступных пользователю."""
    rows = get_attention_rows(_uploader_filter(current_user))
    ops = attn.operators_of(rows)
    op_q = _qint(op)
    op_id = op_q if op_q is not None and any(o["id"] == op_q for o in ops) else None
    st = int(stage) if stage in ("1", "2") else None
    hidden = _fb_hidden_chat(rows)

    def clean(aid, data):
        """Разбор в том виде, как в отчёте: нормализованный и без пунктов, скрытых после спора."""
        return strip_hidden_chat(_normalize_recs(_strip_leaks(dict(data))), hidden.get(aid) or set())
    items = attn.attention_items(rows, op_id, st, clean)
    # Сколько переписок с готовым разбором попало под фильтры — для подписи и пустого состояния
    n_with_ai = sum(1 for r in rows if (op_id is None or r.get("operator_id") == op_id)
                    and (st is None or int(r.get("stage") or 2) == st) and attn.ai_data(r) is not None)
    # Брошенные чаты (п.10): последнее слово за собеседником — по сохранённому тексту
    dropped = drp.dropped_rows(get_transcript_rows(_uploader_filter(current_user)))
    if op_id is not None:
        dropped = [r for r in dropped if r.get("operator_id") == op_id]
    return {"items": items, "ops": ops, "op": op_id, "stage": st, "n_with_ai": n_with_ai,
            "low_chance": attn.LOW_CHANCE, "low_overall": attn.LOW_OVERALL,
            "dropped": dropped}


@router.get("/attention", response_class=HTMLResponse)
async def attention_page(request: Request, op: str = "", stage: str = ""):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    ctx = await run_in_threadpool(_attention_ctx, current_user, op, stage)
    return _render("attention.html", {"request": request, "current_user": current_user, **ctx})


@router.get("/attention.csv")
async def attention_csv(request: Request, op: str = "", stage: str = ""):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    ctx = await run_in_threadpool(_attention_ctx, current_user, op, stage)
    # Абсолютные ссылки — из настройки: nginx шлёт Host без порта, request.base_url дал бы чужой адрес
    base = PUBLIC_URL
    return _csv_response(export_csv.ATTENTION_HEADERS, export_csv.attention_rows(ctx["items"], base),
                         f"attention_{datetime.now():%Y-%m-%d}.csv")
