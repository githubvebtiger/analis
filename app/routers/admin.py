"""Админка: обзор, страница оператора с динамикой, операторы и пароли, скрипты продажника."""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.db import (
    add_script, create_user, delete_operator, delete_script, ensure_operator, get_analyses_for_operator,
    get_analysis_by_id, get_batch_titles, get_conn, get_group_summary, get_operator_overall_stats,
    get_user_by_id, get_user_by_username, list_scripts, list_users_brief, set_user_seller_base,
    update_user_password,
)
from app.groups import batch_key
from app.services.dynamics import operator_dynamics
from app.services.reply_stats import load_replies
from app.web import (
    _admin_gate, _error_page, _qint, _render, _sees_all_reports, _uploader_filter, can_see_seller_base, get_current_user,
    require_admin,
)
from src.reply_pool import pool
from src.script_match import COPY_THRESHOLD

logger = logging.getLogger("analis")

router = APIRouter()


def _admin_overview_data(uploaded_by: int = None, replies: dict = None) -> dict:
    """Общие данные админки: список операторов (для сайдбара и лидерборда) +
    сводные показатели. Используется и общей сводкой, и страницей оператора,
    чтобы список операторов был единым и не дублировался. Скрытые (hidden=1)
    операторы в сводку не попадают — ими управляют в /admin/operators.

    uploaded_by задан → все счётчики и метрики считаются только по загрузкам
    этого администратора: админы не видят отчёты друг друга."""
    conn = get_conn()
    cur = conn.cursor()
    # Счётчики отчётов/чатов/клиентов у оператора — только по загрузкам uploaded_by.
    ub = uploaded_by
    cur.execute("""
        SELECT o.*,
               (SELECT COUNT(DISTINCT a.chat_id) FROM analyses a WHERE a.operator_id = o.id AND (? IS NULL OR a.uploaded_by = ?)) as chat_count,
               (SELECT COUNT(*) FROM analyses a WHERE a.operator_id = o.id AND (? IS NULL OR a.uploaded_by = ?)) as analysis_count,
               (SELECT COUNT(DISTINCT c.client_id) FROM analyses a JOIN chats c ON a.chat_id = c.id WHERE a.operator_id = o.id AND (? IS NULL OR a.uploaded_by = ?)) as client_count,
               (SELECT MAX(created_at) FROM analyses a WHERE a.operator_id = o.id AND (? IS NULL OR a.uploaded_by = ?)) as last_report_at
        FROM operators o
        WHERE o.hidden = 0
        ORDER BY analysis_count DESC, o.name COLLATE NOCASE ASC
    """, (ub, ub, ub, ub, ub, ub, ub, ub))
    operators = [dict(r) for r in cur.fetchall()]

    replies = load_replies(uploaded_by=ub) if replies is None else replies
    shown = {op["id"] for op in operators}
    ratio_all, ai_all = [], []
    op_chars_all = cl_chars_all = 0
    for op in operators:
        if op.get("created_at"):
            op["created_at_short"] = op["created_at"][:16].replace("T", " ")
        if op.get("last_report_at"):
            op["last_report_short"] = op["last_report_at"][:16].replace("T", " ")
        stats = get_operator_overall_stats(op["id"], uploaded_by=ub)
        op["reply"] = pool(c for c in replies.values() if c["operator_id"] == op["id"])
        op["avg_ratio"] = round(stats["overall_ratio"] or 0, 2) if stats["overall_ratio"] else 0
        op["avg_ai_score"] = round(stats["avg_ai_score"], 1) if stats.get("avg_ai_score") is not None else None
        if stats.get("overall_ratio"):
            ratio_all.append(stats["overall_ratio"])
        op_chars_all += stats.get("total_op_chars") or 0
        cl_chars_all += stats.get("total_cl_chars") or 0
        if stats.get("avg_ai_score") is not None:
            ai_all.append(stats["avg_ai_score"])

    active_ops = [o for o in operators if (o.get("analysis_count") or 0) > 0]
    idle_ops = [o for o in operators if not (o.get("analysis_count") or 0)]

    cur.execute("SELECT COUNT(*) FROM operators WHERE hidden = 0")
    total_operators = cur.fetchone()[0] or 0
    cur.execute("SELECT COUNT(DISTINCT chat_id) FROM analyses WHERE (? IS NULL OR uploaded_by = ?)", (ub, ub))
    total_chats = cur.fetchone()[0] or 0
    cur.execute("SELECT COUNT(*) FROM analyses WHERE (? IS NULL OR uploaded_by = ?)", (ub, ub))
    total_analyses = cur.fetchone()[0] or 0
    cur.execute("SELECT COUNT(DISTINCT c.client_id) FROM analyses a JOIN chats c ON a.chat_id = c.id WHERE (? IS NULL OR a.uploaded_by = ?)", (ub, ub))
    total_clients = cur.fetchone()[0] or 0
    conn.close()
    return {
        "operators": operators,
        "active_ops": active_ops,
        "idle_ops": idle_ops,
        "summary": {
            "total_operators": total_operators,
            "active_operators": len(active_ops),
            "total_chats": total_chats,
            "total_analyses": total_analyses,
            "total_clients": total_clients,
            "reply": pool(c for c in replies.values() if c["operator_id"] in shown),
            # Отношение сумм символов (как у оператора и в отчёте), а не среднее коэффициентов
            "avg_ratio": (op_chars_all / cl_chars_all) if cl_chars_all else None,
            "avg_ai_score": round(sum(ai_all) / len(ai_all), 1) if ai_all else None,
        },
    }


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") != "admin":
        return _error_page(request, 403)

    data = await run_in_threadpool(_admin_overview_data, _uploader_filter(current_user))
    return _render("admin.html", {
        "request": request,
        "current_user": current_user,
        "selected_op": None,
        **data,
    })


@router.get("/admin/operator/{operator_id}", response_class=HTMLResponse)
async def admin_operator_detail(request: Request, operator_id: int):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") != "admin":
        return _error_page(request, 403)

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM operators WHERE id = ?", (operator_id,))
    op_row = cur.fetchone()
    if not op_row:
        conn.close()
        return _error_page(request, 404, "Такого оператора нет: возможно, его удалили.", "Оператор не найден")

    op = dict(op_row)
    op["created_at_short"] = op["created_at"][:16].replace("T", " ") if op.get("created_at") else ""
    conn.close()

    # Общие данные (сайдбар + сводные показатели) — те же, что на общей странице.
    # Главный админ видит все отчёты оператора, остальные — только свои загрузки.
    uid = _uploader_filter(current_user)
    all_replies = await run_in_threadpool(load_replies, None, uid)
    data = _admin_overview_data(uploaded_by=uid, replies=all_replies)
    # Если выбран скрытый оператор — его нет в общем списке, добавим отдельно,
    # чтобы он подсветился в сайдбаре.
    if op.get("hidden") and op["id"] not in {o["id"] for o in data["operators"]}:
        st = get_operator_overall_stats(op["id"], uploaded_by=uid)
        data["operators"] = data["operators"] + [{
            "id": op["id"], "name": op["name"], "hidden": 1,
            "analysis_count": st.get("reports") or 0,
            "avg_ai_score": round(st["avg_ai_score"], 1) if st.get("avg_ai_score") is not None else None,
        }]

    rows = get_analyses_for_operator(operator_id, 500, uploaded_by=uid)

    def _pack(a: dict) -> dict:
        m = json.loads(a.get("metrics_json") or "{}")
        op_chars = m.get("chars_op") or 0
        cl_chars = m.get("chars_cl") or 0
        ai_score = None
        try:
            q = json.loads(a.get("llm_qualitative_json") or "{}")
            data = q.get("data") or {}
            if data.get("overall") is not None:
                ai_score = data["overall"]
        except Exception:
            pass
        return {
            "id": a["id"],
            "batch_id": a.get("batch_id"),
            "client_name": a.get("client_name") or "—",
            "filename": a.get("original_filename") or "—",
            "created": a.get("created_at") or "",   # ISO: сортируется; в шаблоне — фильтр dt
            "stage": a.get("stage") or 2,
            "reply": pool([replies.get(a["id"])]),
            "ratio": (op_chars / cl_chars) if cl_chars > 0 else None,
            "total_op_chars": op_chars,
            "total_cl_chars": cl_chars,
            "ai_score": ai_score,
            "interim": bool(a.get("interim")),
        }

    titles = get_batch_titles([a.get("batch_id") for a in rows])
    replies = {i: c for i, c in all_replies.items() if c["operator_id"] == operator_id}

    def _group_by_batch(items: list) -> list:
        """Переписки одной загрузки (общий batch_id) объединяются в группу;
        загруженные отдельно остаются отдельными карточками."""
        groups: dict = {}
        order: list = []
        for p in items:
            bid = p.get("batch_id") or f"solo{p['id']}"
            if bid not in groups:
                groups[bid] = []
                order.append(bid)
            groups[bid].append(p)
        out = []
        for bid in order:
            its = groups[bid]
            # Коэффициент группы — как в отчёте и шапке: сумма символов оператора / сумма символов клиента
            op_sum = sum(x["total_op_chars"] or 0 for x in its)
            cl_sum = sum(x["total_cl_chars"] or 0 for x in its)
            ais = [x["ai_score"] for x in its if x["ai_score"] is not None]
            out.append({
                "single": len(its) == 1,
                "title": titles.get(bid) or "",
                "count": len(its),
                "perepiski": its,
                "created": min(x["created"] for x in its),
                "link_id": its[0]["id"],
                "reply": pool(replies.get(x["id"]) for x in its),
                "ratio": (op_sum / cl_sum) if cl_sum > 0 else None,
                "ai_avg": round(sum(ais) / len(ais), 1) if ais else None,
            })
        return out

    packed = [_pack(a) for a in rows]
    stage1 = _group_by_batch([p for p in packed if p["stage"] == 1])
    stage2 = _group_by_batch([p for p in packed if p["stage"] != 1])

    stats = get_operator_overall_stats(operator_id, uploaded_by=uid)
    clients = {p["client_name"] for p in packed if p["client_name"] != "—"}
    ai_scores = [p["ai_score"] for p in packed if p["ai_score"] is not None]
    kpis = {
        "reports": len(packed),
        "clients": len(clients),
        "reply": pool(replies.values()),
        "ratio": stats.get("overall_ratio"),
        "ai_avg": round(sum(ai_scores) / len(ai_scores), 1) if ai_scores else None,
    }
    return _render("admin.html", {
        "request": request,
        "current_user": current_user,
        "selected_op": op,
        "op_stage1": stage1,
        "op_stage2": stage2,
        "op_kpis": kpis,
        # «Динамика» — _operator_dynamics ниже; разбор сводок — в пуле, не в цикле событий
        "op_dynamics": await run_in_threadpool(_operator_dynamics, current_user, operator_id),
        **data,
    })


@router.get("/admin/scripts", response_class=HTMLResponse)
async def admin_scripts_page(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") != "admin":
        return _error_page(request, 403)
    return _render("admin_scripts.html", {
        "request": request, "current_user": current_user,
        "scripts": list_scripts(2), "threshold": int(COPY_THRESHOLD * 100),
    })


@router.post("/admin/scripts", response_class=RedirectResponse)
async def admin_scripts_add(request: Request, title: str = Form(""), text: str = Form(""),
                            current_user: dict = Depends(require_admin)):
    text = (text or "").strip()
    if len(text.split()) < 10:
        return RedirectResponse(url="/admin/scripts?error=short", status_code=303)
    add_script(2, (title or "").strip()[:120] or "Скрипт", text)
    return RedirectResponse(url="/admin/scripts?added=1", status_code=303)


@router.post("/admin/scripts/{script_id}/delete", response_class=RedirectResponse)
async def admin_scripts_delete(script_id: int, request: Request, current_user: dict = Depends(require_admin)):
    delete_script(script_id)
    return RedirectResponse(url="/admin/scripts?deleted=1", status_code=303)


@router.get("/admin/operators", response_class=HTMLResponse)
async def admin_operators_page(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") != "admin":
        return _error_page(request, 403)

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT o.*,
               (SELECT COUNT(*) FROM chats WHERE operator_id = o.id) as chat_count,
               (SELECT COUNT(*) FROM analyses WHERE operator_id = o.id) as analysis_count,
               (SELECT COUNT(DISTINCT client_id) FROM chats WHERE operator_id = o.id) as client_count
        FROM operators o
        ORDER BY o.created_at DESC
    """)
    operators = [dict(r) for r in cur.fetchall()]
    for op in operators:
        if op.get("created_at"):
            op["created_at_short"] = op["created_at"][:16].replace("T", " ")
    conn.close()
    # Сброс паролей — только главному админу (как и сам роут /admin/users/{id}/password)
    can_reset = _sees_all_reports(current_user)
    users = list_users_brief() if can_reset else []
    pw_user = request.query_params.get("pw_user", "")
    pw_uid = _qint(pw_user)
    pw_name = next((u["username"] for u in users if pw_uid is not None and u["id"] == pw_uid), "")
    return _render("admin_operators.html", {
        "request": request,
        "operators": operators,
        "current_user": current_user,
        "users": users, "can_reset": can_reset, "pw_name": pw_name, "password_min": PASSWORD_MIN,
    })


@router.post("/admin/operators", response_class=HTMLResponse)
async def create_operator(request: Request, name: str = Form(...), password: str = Form(...)):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    if current_user.get("role") != "admin":
        return _error_page(request, 403)
    name = name.strip()
    if not name:
        return RedirectResponse(url="/admin/operators?error=empty", status_code=303)
    if len(password) < 10:
        return RedirectResponse(url="/admin/operators?error=short_password", status_code=303)
    oid = ensure_operator(name)
    if get_user_by_username(name):
        # Пользователь с таким именем уже есть: пароль не меняем — и говорим об этом, а не «создан»
        return RedirectResponse(url="/admin/operators?error=exists", status_code=303)
    create_user(name, password, role="operator", operator_id=oid)
    return RedirectResponse(url="/admin/operators?created=1", status_code=303)


@router.post("/admin/operators/{operator_id}/delete", response_class=RedirectResponse)
async def delete_operator_route(operator_id: int, request: Request):
    """Удаление оператора со всеми его переписками, разборами и логинами — только главный админ:
    затрагивает загрузки всех авторов, а админ, привязанный к оператору, видит лишь свои."""
    current_user, deny = _admin_gate(request, deny_text="Удалять операторов может только главный администратор.")
    if deny:
        return deny
    try:
        success = delete_operator(operator_id)
        if success:
            logger.info("Operator %s deleted by admin %s", operator_id, current_user.get("username"))
        else:
            return RedirectResponse(url="/admin/operators?error=delete_failed", status_code=303)
    except Exception as e:
        logger.error("Error deleting operator %s: %s", operator_id, e)
        return RedirectResponse(url="/admin/operators?error=delete_failed", status_code=303)
    return RedirectResponse(url="/admin/operators?deleted_op=1", status_code=303)


def _operator_dynamics(current_user: dict, operator_id: int) -> list:
    """Блоки «Динамика» по этапам (app.services.dynamics.operator_dynamics).
    Главный админ видит загрузки всех авторов, остальные — свои (как и отчёты)."""
    uid = _uploader_filter(current_user)
    if can_see_seller_base(current_user):
        # продажник здесь — строка со ссылкой на базу; цифры как на базе: загрузки всех авторов
        return operator_dynamics(operator_id, (1,), uid) + operator_dynamics(operator_id, (2,), None)
    return operator_dynamics(operator_id, (1, 2), uid)


PASSWORD_MIN = 10  # как при создании оператора и смене своего пароля


@router.post("/admin/users/{user_id}/password")
async def admin_reset_password(user_id: int, request: Request, password: str = Form(""), password2: str = Form("")):
    """Главный админ задаёт новый пароль любому пользователю. Сессии отозвать нечем
    (подписанная cookie без серверного хранилища) — меняется только хеш. Пароль не логируем."""
    user, deny = _admin_gate(request)
    if deny:
        return deny
    target = get_user_by_id(user_id)
    if not target:
        return RedirectResponse(url="/admin/operators?pw=nouser#users", status_code=303)
    if len(password) < PASSWORD_MIN:
        return RedirectResponse(url="/admin/operators?pw=short#users", status_code=303)
    if password != password2:
        return RedirectResponse(url="/admin/operators?pw=mismatch#users", status_code=303)
    update_user_password(user_id, password)
    logger.info("Password reset for user id=%s by %s", user_id, user.get("username"))
    return RedirectResponse(url=f"/admin/operators?pw=ok&pw_user={user_id}#users", status_code=303)


@router.post("/analysis/{analysis_id}/reprocess", response_class=RedirectResponse)
async def reprocess_upload_metrics(analysis_id: str, request: Request, all_chats: str = Form("0"),
                                   current_user: dict = Depends(require_admin)):
    """Пакетный переразбор метрик без файлов (п.26): время ответа, объём текста и вложения
    пересчитываются по сохранённому транскрипту — без обращения к ИИ. all_chats=1 — вся загрузка.
    Транскрипт обрезан или отсутствует — переписка пропускается (метрики были бы неверными).
    Только админ; возврат — на список анализов."""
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
    if not _sees_all_reports(current_user) and db_analysis.get("uploaded_by") != current_user.get("id"):
        return _error_page(request, 404, "Возможно, он загружен другим пользователем.", "Отчёт не найден")
    from app.services import reprocess
    if all_chats == "1":
        res = await run_in_threadpool(reprocess.recompute_batch, batch_key(db_analysis))
        logger.info("reprocess batch of analysis %s by %s: %s", aid, current_user.get("username"), res)
        return RedirectResponse(url="/analyses", status_code=303)
    res = await run_in_threadpool(reprocess.recompute_metrics, aid)
    logger.info("reprocess analysis %s by %s: %s", aid, current_user.get("username"), res)
    return RedirectResponse(url="/analyses", status_code=303)


@router.post("/admin/users/{user_id}/seller-base")
async def admin_seller_base(user_id: int, request: Request, on: str = Form("")):
    """Галочка «База продажников» — только главный админ и только администраторам."""
    user, deny = _admin_gate(request)
    if deny:
        return deny
    target = get_user_by_id(user_id)
    if not target or target.get("role") != "admin":
        return RedirectResponse(url="/admin/operators?sb=nouser#users", status_code=303)
    set_user_seller_base(user_id, on == "1")
    logger.info("seller_base for user id=%s set to %s by %s", user_id, on == "1", user.get("username"))
    return RedirectResponse(url="/admin/operators?sb=ok#users", status_code=303)
