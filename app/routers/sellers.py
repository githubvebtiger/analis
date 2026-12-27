"""База продажника: список продажников и страница каждого (services/seller_base.py)."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app import errors
from app.db import get_analysis_by_id, set_seller_override
from app.services import budget
from app.services.dynamics import operator_dynamics
from app.services import seller_base as B
from app.services import seller_notes as N
from app.services import seller_outcomes as SO
from app.services import seller_tags as S
from app.services import team_notes as TN
from app.services import seller_taxonomy as T
from app.web import _budget_note, _error_page, _render, _sees_all_reports, can_see_seller_base, get_current_user

router = APIRouter()


def _gate(request: Request, as_json: bool = False):
    user = get_current_user(request)
    if not user:
        return None, (JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401) if as_json
                      else RedirectResponse(url="/login", status_code=302))
    if not can_see_seller_base(user):
        return None, (JSONResponse({"error": errors.SELLER_NO_ACCESS}, status_code=403) if as_json
                      else _error_page(request, 403, errors.SELLER_NO_ACCESS))
    return user, None


def _back(raw: str, default: str = "/sellers") -> str:
    raw = str(raw or "")
    return raw if raw.startswith("/sellers") and "//" not in raw and "\\" not in raw else default


def _with(url: str, **kw) -> str:
    """Добавить параметры в адрес; якорь (#drill) остаётся в конце."""
    url, hash_, frag = url.partition("#")
    return url + ("&" if "?" in url else "?") + urlencode(kw) + hash_ + frag


def _backfill_chats():
    """Переписки этапа 2 с готовым разбором и текстом, но без актуальной разметки."""
    return [c for c in B._load(None) if c["data"] and c["tag_state"]["code"] in ("none", "error", "interrupted", "stale_text")]


@router.get("/sellers", response_class=HTMLResponse)
async def sellers_page(request: Request, bf: str = ""):
    user, deny = _gate(request)
    if deny:
        return deny
    sees_all = _sees_all_reports(user)
    need = _backfill_chats() if sees_all else []
    n_batches = len({c["batch_id"] for c in need})
    sellers = await run_in_threadpool(B.build_list)
    return _render("sellers.html", {
        "request": request, "current_user": user, "sellers": sellers, "sees_all": sees_all,
        "need_n": len(need), "need_batches": n_batches,
        "cost": round(len(need) * B.COST_PER_CHAT + n_batches * B.COST_PER_NOTE, 1),
        "budget_note": _budget_note(sees_all),
        "bf_note": {"started": "Запущено — переписки размечаются по очереди, страница обновится сама.",
                    "nothing": errors.SELLER_NOTHING, "busy": errors.SELLER_BUSY}.get(bf, ""),
    })


@router.get("/sellers/team", response_class=HTMLResponse)
async def team_page(request: Request, tn: str = ""):
    """Вкладка «Команда»: общие ошибки и сильные стороны (пункт × продажник) и вывод ИИ «что тренировать»."""
    user, deny = _gate(request)
    if deny:
        return deny
    sees_all = _sees_all_reports(user)
    m = await run_in_threadpool(B.team_matrix)
    return _render("sellers_team.html", {
        "request": request, "current_user": user, "m": m, "note": await run_in_threadpool(TN.state, m["src"]), "sees_all": sees_all,
        "cost": TN.COST, "min_ops": TN.MIN_OPS, "common_pct": B.TEAM_COMMON_PCT, "budget_note": _budget_note(sees_all), "T": T,
        "tn_note": {"started": "Вывод пишется — обновите страницу через минуту.", "busy": errors.TEAM_NOTE_BUSY,
                    "nothing": errors.TEAM_NOTE_NOTHING}.get(tn, ""),
    })


@router.post("/sellers/team/note")
async def team_note(request: Request):
    user, deny = _gate(request)
    if deny:
        return deny
    res = await run_in_threadpool(TN.start)
    return RedirectResponse(url=f"/sellers/team?tn={res}", status_code=303)


@router.get("/sellers/compare", response_class=HTMLResponse)
async def sellers_compare(request: Request, a: int = 0, b: int = 0, code: str = ""):
    """«Сравнение приёмов» между двумя продажниками (п.15+): лучшие переписки по одному
    пункту рядом. Пункт — любая сильная сторона, где был повод хотя бы у одного."""
    user, deny = _gate(request)
    if deny:
        return deny
    ops = await run_in_threadpool(B.compare_operators)
    # значения по умолчанию: первые два продажника с разметкой
    if not a:
        a = ops[0]["operator_id"] if ops else 0
    if not b or b == a:
        b = next((o["operator_id"] for o in ops if o["operator_id"] != a), 0)
    page = await run_in_threadpool(B.compare_plays, a, b, code or None, viewer=user) if a and b else None
    return _render("seller_vs.html", {
        "request": request, "current_user": user, "ops": ops, "vs": page,
        "a": a, "b": b, "code": code, "T": T,
    })


@router.post("/sellers/backfill")
async def sellers_backfill(request: Request):
    user, deny = _gate(request)
    if deny:
        return deny
    if not _sees_all_reports(user):
        return _error_page(request, 403, errors.ONLY_MAIN_ADMIN)
    ids = [c["id"] for c in _backfill_chats()]
    if not ids:
        return RedirectResponse(url="/sellers?bf=nothing", status_code=303)
    n = S.start_tags(ids)
    return RedirectResponse(url=f"/sellers?bf={'started' if n else 'busy'}", status_code=303)


def _progress(operator_id: int) -> dict:
    """Ход разметки продажника — для окна хода на странице и для опроса /status (поля как у bf-card в reasons.html)."""
    chats = [c for c in B._load(operator_id) if c["data"]]
    codes = [c["tag_state"]["code"] for c in chats]
    running = codes.count("running")
    done, failed = codes.count("done"), codes.count("error") + codes.count("interrupted")
    total = running + done + failed
    return {"state": "running" if running else "done", "total": total, "done": done, "failed": failed,
            "left": running, "pct": round(100 * (total - running) / total) if total else 100, "current": "",
            "recent": [], "eta_sec": None}


def _n_chats(n: int) -> str:
    return f"{n} " + ("переписку" if n % 10 == 1 and n % 100 != 11 else
                      "переписки" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "переписок")


def _base_at(page: dict) -> str:
    """«База от» в шапке: последняя загрузка или последняя готовая разметка — что позже."""
    chats = [c for u in page["uploads"] for c in u["chats"]]
    ds = [str(c["created_at"]) for c in chats if c.get("created_at")]
    ds += [str(c["tag"]["finished_at"]) for c in chats
           if c.get("tag") and c["tag"].get("status") == "done" and c["tag"].get("finished_at")]
    return max(ds) if ds else ""


def _budget_over() -> bool:
    try:
        st = budget.status()
    except Exception:
        return False
    return bool(st) and st.get("level") == "over"


@router.get("/sellers/{operator_id}", response_class=HTMLResponse)
async def seller_page(request: Request, operator_id: int, a: str = "", b: str = "", code: str = "", cell: str = "",
                      tg: str = "", nt: str = ""):
    user, deny = _gate(request)
    if deny:
        return deny
    # тяжёлый подсчёт (все переписки, а с командой — всех продажников) — не в потоке событий
    page = await run_in_threadpool(B.build_page, operator_id, a_batch=a or None, b_batch=b or None, code=code or None,
                                   cell_batch=cell or None, viewer=user)
    if not page:
        return _error_page(request, 404, errors.SELLER_NOT_FOUND, "Продажник не найден")
    ups = page["uploads"]
    q = {"b": ups[page["sel_b"]]["batch_id"]}       # «состояние на загрузку»; a= из старых ссылок не нужен
    sees_all = _sees_all_reports(user)
    # «Уровень группы по итогам ИИ» — перенесён сюда со страницы оператора в админке; загрузки всех авторов (как база)
    dyn = await run_in_threadpool(operator_dynamics, operator_id, (2,), None)
    for d in dyn:
        d["label"] = "По загрузкам"
    oc = await run_in_threadpool(SO.block, user, operator_id)     # «Исходы и причины» и сравнение наборов
    return _render("seller_base.html", {
        "dyn": dyn, "oc": oc,
        "request": request, "current_user": user, "p": page, "T": T, "sees_all": sees_all,
        "SCORE_RU": B.SCORE_RU, "PH_RU": B.PHASE_RU, "SCORE_KEYS": B.SCORE_KEYS, "cost_per_note": B.COST_PER_NOTE,
        "base_q": urlencode(q), "base_at": _base_at(page), "back": f"/sellers/{operator_id}?{urlencode(q)}",
        "prog": _progress(operator_id) if page["running"] else None,
        "budget_over": errors.SELLER_BUDGET_OVER if _budget_over() else "",
        "taxonomy_note": errors.SELLER_TAXONOMY_UPDATED.format(n=_n_chats(len(page["retag_old"]))) if page["retag_old"] else "",
        "budget_note": _budget_note(sees_all),
        "tg_note": {"started": "Разметка запущена — страница обновится сама.", "busy": errors.SELLER_BUSY,
                    "nothing": errors.SELLER_NOTHING}.get(tg, ""),
        "nt_note": {"started": "Вывод пишется — обновите страницу через минуту.", "busy": errors.SELLER_NOTE_BUSY,
                    "nothing": errors.SELLER_NOTE_NOTHING, "budget": errors.SELLER_NOTE_BUDGET,
                    "waiting": errors.SELLER_NOTE_WAITING}.get(nt, ""),
    })


@router.post("/sellers/{operator_id}/compare-set")
async def compare_set(request: Request, operator_id: int):
    """«Сравнить успешные и неуспешные»: набор собирается сам из переписок продажника (services/seller_outcomes)
    и открывается; платный разбор запускают уже на странице набора."""
    user, deny = _gate(request)
    if deny:
        return deny
    sid, problem = SO.make_set(user, operator_id)
    if problem:      # причину страница продажника покажет сама (тот же отбор) — текст в адрес не кладём
        return RedirectResponse(url=f"/sellers/{operator_id}#outcomes", status_code=303)
    return RedirectResponse(url=f"/compare/sets/{sid}", status_code=303)


@router.get("/sellers/{operator_id}/status")
async def seller_status(request: Request, operator_id: int):
    user, deny = _gate(request, as_json=True)
    if deny:
        return deny
    return JSONResponse(_progress(operator_id))


@router.post("/sellers/tag/{aid}/override")
async def tag_override(request: Request, aid: int, code: str = Form(""), state: str = Form(""), back: str = Form("")):
    user, deny = _gate(request)
    if deny:
        return deny
    a = get_analysis_by_id(aid)
    if not a or int(a.get("stage") or 2) != 2 or code not in T.BY_CODE or state not in ("yes", "no", "na", "ai"):
        return _error_page(request, 404, errors.NOT_FOUND)
    set_seller_override(aid, code, None if state == "ai" else state, user.get("id"))
    return RedirectResponse(url=_back(back), status_code=303)


@router.post("/sellers/{operator_id}/tag")
async def tag_run(request: Request, operator_id: int, ids: str = Form(""), back: str = Form("")):
    """«Разметить N» (ids пуст — все, кому нужно) и «Разметить заново» / «Повторить» у одной переписки."""
    user, deny = _gate(request)
    if deny:
        return deny
    page = await run_in_threadpool(B.build_page, operator_id, viewer=user, with_team=False)
    if not page:
        return _error_page(request, 404, errors.SELLER_NOT_FOUND)
    own = {c["id"] for u in page["uploads"] for c in u["chats"] if c["data"]}
    want = [int(x) for x in ids.split(",") if x.strip().isascii() and x.strip().isdigit()] if ids else page["need_tag"]
    todo = [i for i in want if i in own]
    if not todo:
        return RedirectResponse(url=_with(_back(back), tg="nothing"), status_code=303)
    n = S.start_tags(todo)
    return RedirectResponse(url=_with(_back(back), tg="started" if n else "busy"), status_code=303)


@router.post("/sellers/{operator_id}/goals")
async def goals_edit(request: Request, operator_id: int, code: str = Form(""), act: str = Form("add"),
                     back: str = Form("")):
    """Личный план (п.14): добавить цель «над чем работать» (не больше двух) или снять.
    Момент цели — выбранная на странице загрузка: по ней потом проверяют «достигнута / нет»."""
    user, deny = _gate(request)
    if deny:
        return deny
    # момент цели — загрузка, выбранная на странице (?b=<batch>); без параметра — последняя
    from urllib.parse import parse_qs, urlparse
    batch = (parse_qs(urlparse(back or "").query).get("b") or [None])[0]
    page = await run_in_threadpool(B.build_page, operator_id, b_batch=batch, viewer=user, with_team=False)
    if not page:
        return _error_page(request, 404, errors.SELLER_NOT_FOUND)
    if code not in T.BY_CODE:
        return _error_page(request, 400, "Такого пункта в справочнике нет — обновите страницу.")
    batch = page["uploads"][page["sel_b"]]["batch_id"]
    if act == "remove":
        from app.db import remove_seller_goal
        remove_seller_goal(operator_id, code)
        return RedirectResponse(url=_back(back), status_code=303)
    from app.db import get_seller_goals, set_seller_goal
    have = {g["code"] for g in get_seller_goals(operator_id)}
    if code not in have and len(have) >= B.MAX_GOALS:
        return _error_page(request, 403, "В личном плане уже два пункта — сначала уберите один.")
    set_seller_goal(operator_id, code, batch)
    return RedirectResponse(url=_back(back), status_code=303)


@router.post("/sellers/{operator_id}/note/{batch_id}")
async def note_refresh(request: Request, operator_id: int, batch_id: str, back: str = Form("")):
    user, deny = _gate(request)
    if deny:
        return deny
    res = N.maybe_start(operator_id, batch_id, force=True)
    return RedirectResponse(url=_with(_back(back), nt=res if res != "exists" else "busy"), status_code=303)
