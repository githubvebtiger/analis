"""
Общее для всех роутеров: шаблоны Jinja2 и их фильтры, текущий пользователь и права,
рендер страниц и страница ошибки.
"""
from __future__ import annotations

import difflib
import logging
import os
import re
from typing import Optional

from app import errors
from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup, escape

from app.config import BASE_DIR, DEMO_MODE
from app.groups import scope_of
from app.db import count_open_ai_feedback, get_all_analyses, get_analyses_for_uploader, get_user_by_id
from app.terms import human_terms
from app.security import COOKIE_NAME, csrf_from_request, load_session, set_csrf_cookie
from app.services import ai_feedback as fbsvc
from app.services import budget as ai_budget
from app.services import export_csv
from app.formatting import _is_admin, _model_name, _phase_tags, _render_md, fmt_dt  # noqa: F401 — реэкспорт для роутеров

logger = logging.getLogger("analis")


templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# Иногда модель цитирует строку транскрипта целиком, вместе с меткой
# «[10.03 22:35] Оператор:» — из-за чего в карточке цитаты появляются дата,
# время и скобка. Срезаем этот технический префикс при выводе.
_QUOTE_TS_RE = re.compile(
    r"^\s*\[?\s*\d{1,4}[.\-/]\d{1,2}(?:[.\-/]\d{1,4})?\s+\d{1,2}:\d{2}(?::\d{2})?\s*\]?\s*"
)


_QUOTE_SPEAKER_RE = re.compile(
    r"^\s*(?:Оператор|Собеседник|Клиент|Operator|Client)\s*:\s*", re.IGNORECASE
)


def _clean_quote(s) -> str:
    """Убирает ведущую метку транскрипта (дата/время/спикер) из цитаты."""
    if not s:
        return s
    t = str(s).strip().lstrip("«").rstrip("»").strip()
    prev = None
    while prev != t:
        prev = t
        t = _QUOTE_TS_RE.sub("", t).strip()
        t = _QUOTE_SPEAKER_RE.sub("", t).strip()
    return re.sub(r"\s+([.,!?…]+)(?=\s|$)", r"\1", t)


templates.env.filters["clean_quote"] = _clean_quote


# Версия собранного CSS для сброса кэша браузера после deploy/build_css.sh
try:
    templates.env.globals["css_v"] = int((BASE_DIR / "static" / "app.css").stat().st_mtime)
except OSError:
    templates.env.globals["css_v"] = 0


def _md_inline(s) -> Markup:
    """Строка сводки с **жирным** — экранируем, жирный превращаем в <strong>."""
    t = str(escape(human_terms(s or "")))
    return Markup(_phase_tags(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)))


templates.env.filters["md_inline"] = _md_inline


templates.env.filters["md_block"] = lambda s: Markup(_phase_tags(_render_md(s or "")))


# Простой текст ИИ из разбора (без markdown): экранируем, выделяем цитаты и фазы
templates.env.filters["ai_text"] = lambda s: Markup(_phase_tags(str(escape(human_terms(s or "")))))

# Текст ИИ как есть, только старые подписи — едиными названиями (app/terms.py)
templates.env.filters["terms"] = human_terms


def _norm_word(t: str) -> str:
    return re.sub(r"[^\w]", "", t.lower().replace("ё", "е"))


def _better_diff(suggested, reply) -> Markup:
    """«Можно было» в режиме правки — копия ответа оператора + отклик. Добавленное ИИ
    подсвечиваем, совпадающее с оператором — бледным, чтобы разница была видна сразу."""
    sug, rep = str(suggested or ""), str(reply or "")
    toks = re.findall(r"\S+\s*", sug)
    if not rep.strip() or not toks:
        return escape(sug)
    # Сравниваем только слова: отдельные «,», «…», «—» не должны давать ложных правок
    rep_words = [w for w in (_norm_word(t) for t in rep.split()) if w]
    pos = [k for k, t in enumerate(toks) if _norm_word(t)]
    sug_words = [_norm_word(toks[k]) for k in pos]
    ops = difflib.SequenceMatcher(None, rep_words, sug_words, autojunk=False).get_opcodes()
    eq = [(i2, j1, j2) for op, _i1, i2, j1, j2 in ops if op == "equal"]
    # Правка — когда хотя бы половина ответа оператора перенесена кусками от трёх слов подряд;
    # разрозненные общие «я», «что», «и» правкой не считаем
    same = sum(j2 - j1 for _i2, j1, j2 in eq if j2 - j1 >= 3)
    n_rep = len(rep_words)
    # «…» в конце совета сразу после скопированного куска — дальше то же, что у оператора:
    # сравниваем только с повторённой частью ответа
    if eq and eq[-1][2] == len(sug_words) and sug.rstrip().endswith(("…", "...")):
        n_rep = eq[-1][0]
    if same < 4 or same < 0.5 * n_rep or all(op == "equal" for op, *_ in ops):
        return escape(sug)  # не копия ответа (режим «с нуля») или отличий нет
    cls = [None] * len(toks)
    for op, _i1, _i2, j1, j2 in ops:
        for j in range(j1, j2):
            cls[pos[j]] = "same" if op == "equal" else "dif"
    # знаки без слов — к соседнему слову
    prev = next((c for c in cls if c), "same")
    for k, c in enumerate(cls):
        cls[k] = prev = c or prev
    out, k = [], 0
    while k < len(toks):
        m = k
        while m < len(toks) and cls[m] == cls[k]:
            m += 1
        chunk = escape("".join(toks[k:m]))
        out.append(f'<span class="same">{chunk}</span>' if cls[k] == "same" else f'<mark class="dif">{chunk}</mark>')
        k = m
    return Markup("".join(out))


templates.env.filters["better_diff"] = _better_diff


templates.env.filters["dt"] = fmt_dt


def _qint(v) -> Optional[int]:
    """Целое из query-параметра; «²», «٣» и прочие Unicode-цифры (str.isdigit() их пропускает) → None."""
    v = str(v or "").strip()
    return int(v) if v.isascii() and v.isdigit() else None


# Коэффициенты везде с двумя знаками: 1.5 → «1.50»; None → «—»
templates.env.filters["ratio"] = lambda v: "—" if v is None else f"{float(v):.2f}"


_FILE_DATE = re.compile(r"(20\d\d)[-_.](\d\d)[-_.](\d\d)")


def file_date(name) -> str:
    """Дата переписки из имени файла выгрузки («… 2026-11-06 12-45.pdf», «…_2026_10_09_17_24»): «06.11.2026» или ''."""
    m = _FILE_DATE.search(str(name or ""))
    if not m or not ("01" <= m.group(2) <= "12" and "01" <= m.group(3) <= "31"):
        return ""
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"


templates.env.filters["file_date"] = file_date


def _sees_all_reports(user: dict) -> bool:
    """Главный админ (роль admin, без привязки к оператору) видит все отчёты."""
    return bool(user) and user.get("role") == "admin" and not user.get("operator_id")


def can_see_seller_base(user: Optional[dict]) -> bool:
    """База продажника: главный админ и админы с галочкой «База продажников» (users.seller_base)."""
    return bool(user) and (_sees_all_reports(user) or (user.get("role") == "admin" and bool(user.get("seller_base"))))


templates.env.globals["can_see_seller_base"] = can_see_seller_base


# Группа отчёта — одна загрузка: её сводка, вопросы и споры живут под scope загрузки (app/groups.py).
# Кто смотрит — неважно: доступ к самой переписке проверяет _can_access_analysis.
def _scope_for(user: dict, analysis: dict) -> str:
    return scope_of(analysis)


def _uploader_filter(user: dict, analysis: dict = None):
    if _sees_all_reports(user):
        return analysis.get("uploaded_by") if analysis else None
    return user.get("id")


def _analyses_visible(user: dict, limit: int = 500) -> list:
    if _sees_all_reports(user):
        return get_all_analyses(limit)
    return get_analyses_for_uploader(user.get("id"), limit)


def get_current_user(request: Request) -> Optional[dict]:
    token = request.cookies.get(COOKIE_NAME)
    uid = load_session(token) if token else None
    if uid is None:
        return None
    return get_user_by_id(uid)


def require_admin(user: dict = Depends(get_current_user)):
    if not user or user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Это действие доступно только администратору.")
    return user


def require_login(user: dict = Depends(get_current_user)):
    if not user:
        raise HTTPException(status_code=401, detail=errors.LOGIN_AGAIN)
    return user


def _can_access_analysis(current_user: dict, db_analysis: dict) -> bool:
    if not db_analysis:
        return False
    if _sees_all_reports(current_user):
        return True
    return db_analysis.get("uploaded_by") == current_user.get("id")


def _render(name: str, context: dict) -> HTMLResponse:
    request = context.get("request")
    token = csrf_from_request(request) if request is not None else ""
    context.setdefault("csrf_token", token)
    context.setdefault("demo_mode", DEMO_MODE)
    context.setdefault("demo_user", os.getenv("DEMO_USER", "admin") if DEMO_MODE else "")
    context.setdefault("demo_password", os.getenv("ADMIN_PASSWORD", "") if DEMO_MODE else "")
    html = templates.env.get_template(name).render(**context)
    resp = HTMLResponse(content=html)
    if token:
        set_csrf_cookie(resp, token)
    return resp


def _sentence(text) -> str:
    """Текст ошибки отдельным предложением: с заглавной буквы и с одной точкой в конце —
    чтобы его можно было ставить после «Разбор не получился.» без «: … .. »."""
    t = " ".join(str(text or "").split()).strip()
    if not t:
        return ""
    t = (t[0].upper() + t[1:]).rstrip(":;, ")
    return t if t[-1:] in (".", "!", "?", "…") or t.endswith((".»", "!»", "?»", ".)", "…»")) else t + "."


templates.env.filters["sentence"] = _sentence


def _wants_json(request: Request) -> bool:
    """Запрос из скрипта страницы (fetch) или к JSON-эндпоинту — ответ ошибкой в JSON, не страницей."""
    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept and "text/html" not in accept:
        return True
    if request.headers.get("x-ai-fetch") or request.headers.get("x-requested-with"):
        return True
    return request.url.path.endswith(("/ai-status", "/estimate", "/status"))


def _error_page(request: Request, code: int, message: str = None, title: str = None) -> HTMLResponse:
    """Единая страница ошибки (error.html) с нужным HTTP-кодом."""
    t, m = errors.http_text(code)
    try:
        user = get_current_user(request)
    except Exception:
        user = None
    resp = _render("error.html", {"request": request, "current_user": user, "code": code,
                                  "title": title or t, "message": message or m})
    resp.status_code = code
    return resp


def _admin_gate(request: Request, as_json: bool = False,
                deny_text: str = "Расходы ИИ и перегенерация доступны только главному администратору."):
    """(пользователь, None) для главного админа, иначе (None, ответ): без входа — на логин, иначе 403.

    Расходы и перегенерация касаются всех операторов — админу, привязанному к оператору, закрыто.
    """
    user = get_current_user(request)
    if _sees_all_reports(user):
        return user, None
    if as_json:
        return None, JSONResponse({"error": "Это доступно только главному администратору." if user else errors.LOGIN_AGAIN},
                                  status_code=403 if user else 401)
    if not user:
        return None, RedirectResponse(url="/login", status_code=302)
    return None, _error_page(request, 403, deny_text)


def _csv_response(headers: list, rows: list, filename: str) -> Response:
    return Response(content=export_csv.build_csv(headers, rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": export_csv.content_disposition(filename),
                             "Cache-Control": "no-store"})


def _fb_json_error(msg: str, code: int) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=code)


@pass_context
def _fb_info(ctx, kind: str, aid, item_type: str, obj) -> dict:
    """Состояние пункта для шаблона: текст, оспорен ли, скрыт ли. Без fb в контексте — контрол не рисуем."""
    fb = ctx.get("fb")
    text = fbsvc.item_text(item_type, obj)
    if not fb or not text:
        return {"enabled": False, "cls": ""}
    idx = (fb.get("group") if kind == "group" else (fb.get("chat") or {}).get(aid)) or {}
    e = idx.get(fbsvc.item_hash(item_type, text)) or {}
    hidden = bool(e.get("hidden")) and bool(fb.get("admin"))
    on = bool(e.get("ids"))
    return {
        "enabled": True, "kind": kind, "aid": aid, "type": item_type, "text": text,
        "hidden": hidden, "on": on, "comments": e.get("comments") or [], "fid": (e.get("ids") or [None])[-1],
        "cls": " fb-item" + (" fb-hidden" if hidden else "") + (" fb-on" if on else ""),
    }


@pass_context
def _fb_open_count(ctx) -> int:
    user = ctx.get("current_user")
    if not _is_admin(user):
        return 0
    try:
        return count_open_ai_feedback(_uploader_filter(user))
    except Exception:
        return 0


templates.env.globals["fb_info"] = _fb_info


templates.env.globals["fb_open_count"] = _fb_open_count


def _budget_note(show_amounts: bool) -> str:
    """Строка «Бюджет месяца превышен…» для confirm платных кнопок; '' — не превышен или не задан."""
    try:
        return ai_budget.confirm_note(show_amounts)
    except Exception:
        logger.exception("ai budget note failed")
        return ""


def _ai_budget_status_safe() -> Optional[dict]:
    try:
        return ai_budget.status()
    except Exception:
        logger.exception("ai budget status failed")
        return None


# Плашка бюджета в админке (шаблон сам проверяет, что это главный админ)
templates.env.globals["ai_budget_status"] = _ai_budget_status_safe
