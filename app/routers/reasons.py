"""База причин: исход и причина у каждой переписки продажника (services/outcomes.py).
Страница — в разделе «Продажники» (/sellers/reasons); старый адрес /compare/reasons ведёт туда."""
from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import errors
from app.db import get_analysis_by_id, get_outcome_rows, set_outcome_user
from app.services import outcomes as O
from app.services import seller_base as SB
from app.web import (_budget_note, _can_access_analysis, _error_page, _qint, _render, _sees_all_reports,
                     can_see_seller_base, get_current_user)

router = APIRouter()


PAGE = "/sellers/reasons"


def _back(raw: str, default: str = PAGE) -> str:
    """Куда вернуться после формы — только свой адрес (причины, страница продажника, набор), не внешний."""
    raw = str(raw or "")
    ok = raw.startswith(("/compare/", "/sellers/", "/sellers?")) or raw == "/sellers"
    return raw if ok and "//" not in raw and "\\" not in raw else default


def _page_url(request: Request) -> str:
    """Адрес страницы для возврата после формы — без одноразовых пометок (bf, oc), иначе плашка повторится."""
    q = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k not in ("bf", "oc")]
    return str(request.url.path) + ("?" + urlencode(q) if q else "")


def _not_found(request: Request):
    return _error_page(request, 404, errors.OUTCOME_CHAT_NOT_FOUND, "Переписка не найдена")


def _own_seller_chat(user: dict, aid: int):
    a = get_analysis_by_id(aid)
    ok = a and int(a.get("stage") or 2) == 2 and _can_access_analysis(user, a)
    return a if ok else None


@router.get("/compare/reasons")
async def reasons_old(request: Request):
    """Старый адрес (раздел «Сравнение») — страница переехала к продажникам; параметры сохраняем."""
    q = request.url.query
    return RedirectResponse(url=PAGE + ("?" + q if q else ""), status_code=302)


@router.get(PAGE, response_class=HTMLResponse)
async def reasons_page(request: Request, op: str = "", days: str = "", bf: str = "", oc: str = "",
                       show: str = "", reason: str = "", tag: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    if not can_see_seller_base(user):      # раздел «Продажники» — как сама база продажника
        return _error_page(request, 403, errors.SELLER_NO_ACCESS)
    sees_all = _sees_all_reports(user)
    op_id, n_days = _qint(op), _qint(days) if days in ("30", "90") else None
    since = (datetime.now() - timedelta(days=n_days)).isoformat() if n_days else None
    # Видимые пользователю строки — одним запросом; фильтры — здесь. Операторы и «для всех» — по всем видимым
    visible = get_outcome_rows(uploaded_by=None if sees_all else user.get("id"))
    ops = sorted({(r["operator_id"], r["operator_name"] or "Без имени") for r in visible if r["operator_id"] is not None},
                 key=lambda x: x[1].lower())
    rows = [r for r in visible if (op_id is None or r["operator_id"] == op_id)
            and (not since or (r["created_at"] or "") >= since)]
    for r in rows:
        r["e"] = O.effective(r)
    pending = [r for r in rows if r["e"]["state"] not in ("ok", "no_text")]   # = счётчик «Без исхода»
    # Окно хода «для всех»: пока идёт; прервалась и осталось что определять; «готово» — один раз после конца (bf=finished)
    prog = O.backfill_progress() if sees_all else None
    if prog and not (prog["state"] == "running" or (prog["state"] == "interrupted" and prog["left"])
                     or (prog["state"] == "done" and bf == "finished")):
        prog = None
    no_text = [r for r in rows if r["e"]["state"] == "no_text"]
    # Таблица: вкладка (show) и причина (reason — код внутри своей группы: «другое» есть и там, и там)
    kinds = {
        "all": rows,
        "fail": [r for r in rows if O.is_fail(r["e"])],
        "buy": [r for r in rows if O.is_success(r["e"])],
        "unclear": [r for r in rows if r["e"]["state"] == "ok" and r["e"]["outcome"] == "unclear"],
        "pending": pending,
        "no_text": no_text,
    }
    # Без выбора вкладки — сначала отказы: ради них страницу и открывают («Все» — по кнопке)
    show = show if show in kinds else ("fail" if kinds["fail"] else "all")
    codes = O.REASONS_FAIL if show == "fail" else O.REASONS_BUY if show == "buy" else {}
    reason = reason if reason in codes else ""
    table = [r for r in kinds[show] if not reason or (r["e"]["reason_code"] or "other") == reason]
    # Пункт из блока «Что было не так в отказах» (tag) — только среди отказов и если не выбрана причина
    patterns = SB.fail_patterns(rows)
    point = next((x for x in (patterns["errors"] + patterns["missing"] if patterns else [])
                  if x["code"] == tag and show == "fail" and not reason), None)
    if point:
        table = [r for r in table if r["id"] in point["ids"]]
    return _render("reasons.html", {
        "request": request, "current_user": user, "tab": "reasons", "page_url": PAGE, "rows": rows, "pending": pending, "no_text": no_text,
        "summary": O.reasons_summary(rows), "ops": ops, "op_id": op_id, "days": n_days or "",
        # Столько определит «Для всех» (backfill берёт все строки get_outcome_rows() = visible у главного админа)
        "need_ai": sum(1 for r in visible if O.needs_ai(r)) if sees_all else 0, "sees_all": sees_all,
        "filtered": op_id is not None or bool(n_days),
        "OUTCOMES": O.OUTCOMES, "REASONS_FAIL": O.REASONS_FAIL, "REASONS_BUY": O.REASONS_BUY,
        "budget_note": _budget_note(False) if sees_all else "",
        # Ответ «Определить для всех»: запущено / уже идёт / нечего определять
        "bf_note": {"started": "Запущено — исход появится у переписок по очереди, страница обновится сама.",
                    "busy": errors.OUTCOME_BACKFILL_BUSY,
                    "nothing": errors.OUTCOME_BACKFILL_NOTHING}.get(bf, "") if sees_all else "",
        "oc_note": errors.OUTCOME_REDO_BUSY if oc == "busy" else "",
        "bf_progress": prog,
        "patterns": patterns, "point": point, "FAIL_MIN_BUYS": SB.FAIL_MIN_BUYS,
        "show": show, "reason": reason, "reason_label": codes.get(reason, ""), "table": table,
        "kind_n": {k: len(v) for k, v in kinds.items()},
        # Адрес страницы с теми же оператором и периодом — для вкладок и причин
        "base_q": urlencode([(k, v) for k, v in (("op", op_id), ("days", n_days)) if v]),
        "back": _page_url(request),
    })


@router.post("/outcome/{aid}")
async def set_outcome(request: Request, aid: int, outcome: str = Form(""), reason_code: str = Form(""),
                      reason: str = Form(""), back: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    if not _own_seller_chat(user, aid):
        return _not_found(request)
    if outcome == "ai":
        set_outcome_user(aid, None, None)
    else:
        data = O.normalize(outcome, reason_code, reason)
        if data:
            data.pop("quote", None)
            set_outcome_user(aid, data, user.get("id"))
    return RedirectResponse(url=_back(back), status_code=303)


@router.post("/outcome/{aid}/redo")
async def redo_outcome(request: Request, aid: int, back: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    if not _own_seller_chat(user, aid):
        return _not_found(request)
    url = _back(back)
    if not O.redo_outcome(aid):          # уже определяется
        url += ("&" if "?" in url else "?") + "oc=busy"
    return RedirectResponse(url=url, status_code=303)


@router.post("/compare/reasons/backfill")
async def backfill(request: Request, back: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    if not _sees_all_reports(user):
        return _error_page(request, 403, errors.ONLY_MAIN_ADMIN)
    res = O.start_backfill([r["id"] for r in get_outcome_rows()])     # "started" | "busy" | "nothing"
    url = _back(back)        # с теми же фильтрами, что были на странице
    return RedirectResponse(url=url + ("&" if "?" in url else "?") + f"bf={res}", status_code=303)


@router.get("/compare/reasons/backfill/status")
async def backfill_status(request: Request):
    """Ход «Определить для всех» — для окна на странице причин (только главный админ)."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    if not _sees_all_reports(user):
        return JSONResponse({"error": errors.ONLY_MAIN_ADMIN}, status_code=403)
    return JSONResponse(O.backfill_progress() or {"state": "none"})


@router.get("/outcome/status")
async def outcome_status(request: Request, ids: str = ""):
    """Какие из переписок ещё определяются — для опроса со страниц (только доступные пользователю)."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    want = [i for i in (_qint(x) for x in ids.split(",")[:40]) if i]
    rows = get_outcome_rows(want, uploaded_by=None if _sees_all_reports(user) else user.get("id"))
    return JSONResponse({"running": [r["id"] for r in rows if O.effective(r)["state"] == "running"]})
