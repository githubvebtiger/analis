"""ИИ-агенты: пропуска в админке (/admin/agents) и раздел только для просмотра по ссылке (/a/<ключ>/…).

В разделе агента — только GET и никакой связи с обычным входом: cookie не ставим и не читаем."""
from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.db import (
    get_all_operators, get_analysis_by_id, get_chat_transcript, list_agent_links, revoke_agent_link, touch_agent_link,
)
from app.services import agent_access as A
from app.services.llm_analysis import qual_md_from_llm
from app.services.report_view import _fb_export_llm, _fb_hidden_chat
from app.web import _admin_gate, _qint, _render, _render_md, templates

router = APIRouter()

DENY = "Пропуска для ИИ-агентов доступны только главному администратору."
NO_LINK = "Ссылка не действует: срок вышел, её отключили или адрес скопирован не полностью. Попросите новую ссылку."
NO_PAGE = "Такой страницы в этом доступе нет. Вернитесь к началу раздела."


def _id(raw: str) -> int:
    """Номер из адреса; всё, что номером быть не может, — 0 (такой записи нет)."""
    return (_qint(raw) or 0) if len(raw) <= 12 else 0


# ── Админка ──────────────────────────────────────────────────────────────────

def _site_base(request: Request) -> str:
    """Адрес сайта, как его видит браузер: nginx передаёт Host без порта, а в Origin порт есть."""
    try:
        o = urlsplit(request.headers.get("origin") or "")
    except ValueError:
        o = urlsplit("")
    if o.scheme in ("http", "https") and o.hostname and o.hostname == request.url.hostname:
        return f"{o.scheme}://{o.netloc}"
    return str(request.base_url).rstrip("/")


def _agents_page(request: Request, user: dict, **extra) -> HTMLResponse:
    links = list_agent_links()
    for x in links:
        x["state"] = A.state(x)
    resp = _render("admin_agents.html", {"request": request, "current_user": user, "links": links, "terms": A.TERMS,
                                         "default_term": A.DEFAULT_TERM, "title_max": A.TITLE_MAX,
                                         "operators": get_all_operators(), **extra})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/admin/agents", response_class=HTMLResponse)
async def agents_page(request: Request):
    user, deny = _admin_gate(request, deny_text=DENY)
    return deny or _agents_page(request, user)


@router.post("/admin/agents", response_class=HTMLResponse)
async def agents_create(request: Request, title: str = Form(""), term: str = Form(A.DEFAULT_TERM),
                        operator_id: str = Form(""), with_texts: str = Form("")):
    user, deny = _admin_gate(request, deny_text=DENY)
    if deny:
        return deny
    op = _qint(operator_id)
    if operator_id and op not in {o["id"] for o in get_all_operators()}:
        return _agents_page(request, user, error="Ссылка не создана: такого оператора нет. Выберите его из списка ещё раз.")
    token = A.create_link(title, user["id"], term, op if operator_id else None, bool(with_texts))
    return _agents_page(request, user, new_url=f"{_site_base(request)}/a/{token}/")


@router.post("/admin/agents/{link_id}/revoke")
async def agents_revoke(link_id: str, request: Request):
    _, deny = _admin_gate(request, deny_text=DENY)
    if deny:
        return deny
    revoke_agent_link(_id(link_id))
    return RedirectResponse(url="/admin/agents?off=1", status_code=303)


# ── Раздел агента ────────────────────────────────────────────────────────────

def _page(view: str, code: int = 200, **ctx) -> HTMLResponse:
    html = templates.env.get_template("agent.html").render(view=view, **ctx)
    return HTMLResponse(html, status_code=code, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex",
        # Страницы без скриптов и форм: чужая разметка из текста переписки ничего не запустит и никуда не отправит
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'"})


def _open(token: str):
    """(пропуск, None) или (None, страница отказа)."""
    link = A.open_link(token)
    if not link:
        return None, _page("error", 403, message=NO_LINK)
    touch_agent_link(link["id"])
    return {**link, "base": f"/a/{token}"}, None


@router.get("/a/{token}", include_in_schema=False)
def agent_root(token: str) -> Response:
    return RedirectResponse(url=f"/a/{token}/", status_code=307) if A.open_link(token) else _page("error", 403, message=NO_LINK)


@router.get("/a/{token}/", response_class=HTMLResponse, include_in_schema=False)
def agent_home(token: str):
    link, deny = _open(token)
    if deny:
        return deny
    items = A.chats(link)
    by_stage = [(name, sorted(A.group([c for c in items if c["stage"] == st], "operator_id"), key=lambda g: g["first"]["operator"]))
                for st, name in ((2, "Продажники"), (1, "Набивщики"))]
    return _page("home", link=link, total=A.summary(items), by_stage=[x for x in by_stage if x[1]])


@router.get("/a/{token}/operator/{operator_id}", response_class=HTMLResponse, include_in_schema=False)
def agent_operator(token: str, operator_id: str):
    link, deny = _open(token)
    if deny:
        return deny
    operator_id = _id(operator_id)
    items = A.chats(link, operator_id)
    if not items:
        return _page("error", 404, link=link, message=NO_PAGE)
    stages = [(st, name, A.group([c for c in items if c["stage"] == st], "upload"),
               A.summary([c for c in items if c["stage"] == st])) for st, name in ((2, "Продажник"), (1, "Набивщик"))]
    return _page("operator", link=link, operator=items[0]["operator"], stages=[x for x in stages if x[2]],
                 points=A.seller_points(operator_id), SCORES=A.SCORES, PHASES=A.PHASES)


@router.get("/a/{token}/upload/{analysis_id}", response_class=HTMLResponse, include_in_schema=False)
def agent_upload(token: str, analysis_id: str):
    """Загрузка — по любой её переписке."""
    link, deny = _open(token)
    if deny:
        return deny
    analysis_id = _id(analysis_id)
    items = A.chats(link)
    one = next((c for c in items if c["id"] == analysis_id), None)
    if not one:
        return _page("error", 404, link=link, message=NO_PAGE)
    items = sorted((c for c in items if c["upload"] == one["upload"]), key=lambda c: c["id"])
    return _page("upload", link=link, operator=one["operator"], operator_id=one["operator_id"], stage=one["stage"],
                 items=items, stats=A.summary(items), created_at=min(c["created_at"] for c in items),
                 SCORES=A.SCORES, PHASES=A.PHASES)


@router.get("/a/{token}/chat/{analysis_id}", response_class=HTMLResponse, include_in_schema=False)
def agent_chat(token: str, analysis_id: str):
    """Разбор ИИ и текст переписки — только у пропусков с галочкой «имена и тексты»."""
    link, deny = _open(token)
    if deny:
        return deny
    analysis_id = _id(analysis_id)
    a = get_analysis_by_id(analysis_id) if link["with_texts"] else None
    if not a or (link["operator_id"] is not None and a.get("operator_id") != link["operator_id"]):
        return _page("error", 404, link=link, message=NO_PAGE)
    one = next((c for c in A.chats(link, a["operator_id"]) if c["id"] == analysis_id), None)
    if not one:
        return _page("error", 404, link=link, message=NO_PAGE)
    # Пункты, скрытые после спора, агенту не показываем — как и в выгрузках
    md = qual_md_from_llm(_fb_export_llm(_fb_hidden_chat([a]))(analysis_id), one["client"] or "Собеседник")
    return _page("chat", link=link, c=one, review=_render_md(md), transcript=get_chat_transcript(analysis_id) or "")


@router.post("/a/{token}/live/analyze", include_in_schema=False)
async def agent_live(token: str, request: Request):
    """Живой разбор по коду пропуска: продажник не залогинен на сайте в этом браузере
    (расширение VK шлёт сюда код из popup). Пропуск обязан быть привязан к оператору —
    иначе неясно, чей это продажник; общие лимиты и вызов ИИ — в app.routers.live."""
    link = A.open_link(token)
    if not link:
        return JSONResponse({"error": NO_LINK}, status_code=403)
    touch_agent_link(link["id"])
    if not link.get("operator_id"):
        return JSONResponse({"error": "Пропуск не привязан к продажнику: в админке создайте его с выбранным оператором."},
                            status_code=400)
    from app.routers.live import analyze_request
    return await analyze_request(request)


@router.get("/a/{token}/{rest:path}", include_in_schema=False)
def agent_other(token: str, rest: str) -> Response:
    """Любой другой адрес раздела — последним. Лишний «/» в конце убираем сами: Starlette отправил бы на адрес без порта."""
    link = A.open_link(token)
    if not link:
        return _page("error", 403, message=NO_LINK)
    if rest.endswith("/"):
        return RedirectResponse(url=f"/a/{token}/{rest.rstrip('/')}", status_code=307)
    return _page("error", 404, link={"base": f"/a/{token}"}, message=NO_PAGE)


def read_only_page() -> HTMLResponse:
    """Ответ на любую попытку что-то отправить в раздел (app/main.py)."""
    return _page("error", 405, message="Этот раздел только для просмотра.")
