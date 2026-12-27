"""
Данные страницы отчёта для шаблонов: состояние разборов и сводки ИИ, версии блоков
для опроса ai-status, споры «Не согласен», оценка стоимости платных кнопок.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from datetime import datetime, timedelta
from typing import Optional

from app.db import (
    get_batch_titles, get_operator_uploads, get_transcripts,
    GROUP_INTERRUPTED, LLM_INTERRUPTED, LLM_STALE_MINUTES, get_chat_transcript, get_group_history,
    get_llm_qualitative, get_llm_usage_rows, list_ai_feedback_for_analyses, list_ai_feedback_for_group,
    llm_has_result, llm_running_stale, owner_alive,
)
from app.services import ai_feedback as fbsvc
from app.services import llm_usage
from app.services.ai_jobs import _UNSET, _chat_script, _llm_from_row, _summary_ready, _summary_usable
from app.groups import batch_key, scope_uploader
from src.daily_rounds import daily_rounds
from src.reminders import reminders as reminders_of
from src.reply_pool import pool
from app.services.point_refs import group_refs
from app.services.qa_answer import render_answer
from app.services.reply_stats import ref_day, safe_chat_replies
from app.services.group_view import funnel as group_funnel, parse_group_md, summary_staleness
from app.services.llm_analysis import _normalize_recs, _strip_leaks
from app.formatting import _is_admin, _model_name, _render_md, fmt_dt

logger = logging.getLogger("analis")


def _ai_busy(r: dict) -> bool:
    """Идёт ли работа ИИ над перепиской (первый разбор или обновление прошлого)."""
    return r.get("ai_state") == "running" or r.get("ai_pending") == "running"


def ai_progress(results: list, gstate: Optional[str], gpending: Optional[str], is_group: bool) -> dict:
    """Ход пересоздания отчёта для окна прогресса: разборы по порядку (как их разбирает сервер — по id)
    и стадия сводки. active — идёт работа уровня отчёта (сводка или несколько разборов сразу);
    одиночный «Пересоздать разбор» окно не открывает — там хватает спиннера в панели.
    Окно открывает только вкладка, которая сама запустила работу (dashboard.html, sessionStorage)."""
    group_run = "running" in (gstate, gpending)
    chats, first_busy = [], True
    for r in sorted(results, key=lambda r: r.get("analysis_id") or 0):
        if _ai_busy(r):
            st = "running" if first_busy else "queued"
            first_busy = False
        elif r.get("ai_pending") == "error" or r.get("ai_state") == "error":
            st = "error"
        elif r.get("ai_state") == "done":
            st = "done"
        else:
            # Сводка разберёт переписки без разбора сама (по одной) — они в очереди
            st = "queued" if group_run else "none"
        chats.append({"name": r.get("client_name") or "Собеседник", "state": st})
    busy = sum(1 for c in chats if c["state"] in ("running", "queued"))
    return {
        "active": group_run or busy >= 2,
        "chats": chats,
        "done": sum(1 for c in chats if c["state"] == "done"),
        "total": len(chats),
        # Сводка: running — собирается, waiting — соберётся после разборов
        "group": ("running" if not busy else "waiting") if group_run else ("waiting" if is_group and busy else "none"),
    }


def _attach_ai(nr: dict, rid, stage: int, with_script: bool = True, llm=_UNSET,
               has_transcript: Optional[bool] = None, interim: bool = False,
               interim_at: Optional[str] = None, text_updated_at: Optional[str] = None) -> dict:
    """Состояние разбора ИИ для шаблонов.

    ai_state: done (есть разбор, в том числе прошлый) | running | error (разбора нет) | none.
    ai_pending: running | error — идёт или не удалась перегенерация, на экране прошлый разбор.
    llm — уже прочитанный разбор (_llm_from_row), has_transcript — флаг из get_transcript_ids:
    так страница и опрос статуса обходятся без запросов на каждую переписку.
    """
    nr["analysis_id"] = rid
    nr["stage"] = stage
    # Промежуточная переписка (ещё идёт): ИИ не снижает оценку за отсутствие финала; в средние идёт как обычная
    nr["interim"] = bool(interim)
    nr["interim_at"] = interim_at   # когда меняли отметку — для плашки «Сводка устарела»
    nr["text_updated_at"] = text_updated_at   # текст переписки обновили из файла — разбор может быть старее
    if llm is _UNSET:
        llm = get_llm_qualitative(rid) if rid else None
    status, error = (llm or {}).get("status"), (llm or {}).get("error")
    if llm_running_stale(llm):
        # Процесс, поставивший 'running', умер (рестарт) — не крутить спиннер вечно
        status, error = "error", LLM_INTERRUPTED
    nr["ai_pending"] = None
    nr["ai_error"] = None
    if llm_has_result(llm):
        nr["ai_state"] = "done"
        nr["ai_html"] = _render_md(llm.get("md") or "")
        raw = llm.get("data")
        try:
            nr["ai_data"] = _normalize_recs(_strip_leaks(dict(raw))) if isinstance(raw, dict) else raw
        except Exception:
            logger.exception("ai_data normalize failed for analysis %s", rid)
            nr["ai_data"] = raw if isinstance(raw, dict) else None
        nr["ai_meta"] = llm
        if status in ("running", "error"):
            nr["ai_pending"] = status
            nr["ai_error"] = error
    elif status in ("running", "error"):
        nr["ai_state"] = status
        nr["ai_error"] = error
        nr["ai_data"] = None
    else:
        nr["ai_state"] = "none"
        nr["ai_data"] = None
    # Ключ версии панели: метка пульса (status_at) не меняет вид — в ключ не идёт;
    # ключ результата (для «Итога») — только сам разбор, без статуса перегенерации
    nr["_llm_key"] = json.dumps({k: v for k, v in (llm or {}).items() if k not in ("status_at", "owner")},
                                ensure_ascii=False, sort_keys=True, default=str)
    nr["_res_key"] = _short_hash({k: v for k, v in (llm or {}).items() if k not in ("status", "error", "status_at", "owner")})
    if with_script and int(stage or 2) == 2 and rid:
        transcript = get_chat_transcript(rid)
        nr["has_transcript"] = bool(transcript)
        nr["script"] = _chat_script(stage, transcript)
    else:
        nr["has_transcript"] = (has_transcript if has_transcript is not None
                                else bool(rid and get_chat_transcript(rid)))
        nr["script"] = None
    return nr


def _short_hash(obj) -> str:
    return hashlib.sha1(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _panel_vers(results: list, chat_fb_rows: list, admin: bool) -> dict:
    """Версии панелей разбора {analysis_id: хеш}: всё, от чего зависит их HTML
    (разбор, статус, наличие текста, споры, роль). Опрос отдаёт только панели с новой версией."""
    by_aid: dict = {}
    for row in chat_fb_rows or []:
        by_aid.setdefault(row.get("analysis_id"), []).append(row)
    return {r.get("analysis_id"): _short_hash([r.get("_llm_key"), r.get("ai_state"), r.get("ai_pending"),
                                                r.get("ai_error"), bool(r.get("has_transcript")), admin, bool(r.get("interim")),
                                                r.get("text_updated_at"),
                                                by_aid.get(r.get("analysis_id"), [])])
            for r in results}


def _group_ver(meta: Optional[dict], state: str, pending: Optional[str], results: list, group_fb_rows: list,
               admin: bool, n_rows: int) -> str:
    """Версия блока «Итог»: сводка и её статус, споры по ней и готовые результаты разборов (цифры).
    Смена статуса переписки без нового результата «Итог» не перерисовывает (иначе сбрасываются
    вкладки и раскрытые блоки); плашка «устарела» догоняет при новом результате или перезагрузке."""
    m = meta or {}
    rows = sorted([str(r.get("analysis_id")), r.get("ai_state") == "done", r.get("_res_key"), bool(r.get("interim"))]
                  for r in results)
    return _short_hash([m.get("content_md"), m.get("status"), m.get("error"), m.get("n"),
                        m.get("created_at") if m.get("status") == "done" else None,
                        state, pending, rows, group_fb_rows or [], admin, n_rows])


def _group_meta(gs: Optional[dict], op_id, stage: int, scope: str) -> tuple:
    """(meta, state, pending) сводки для шаблонов.

    state: done — есть текст сводки (в том числе прошлой) | running | error — текста нет | none.
    pending: running | error — идёт или не удалась пересборка, на экране прошлая сводка.
    created_at строки сдвигается при статусе — в meta дата берётся из истории (дата самой сводки).
    """
    if not gs:
        return None, "none", None
    meta = dict(gs)
    status = gs.get("status")
    cutoff = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    if status == "running" and (owner_alive(gs.get("owner")) is False or (gs.get("created_at") or "") < cutoff):
        # Процесс, собиравший сводку, умер (рестарт) или давно нет пульса — не крутить спиннер вечно
        status = meta["status"] = "error"
        meta["error"] = GROUP_INTERRUPTED
    has_text = bool((gs.get("content_md") or "").strip())
    if has_text and status != "done" and op_id:
        hit = next((h.get("created_at") for h in get_group_history(op_id, stage, scope, 20)
                    if h.get("content_md") == gs.get("content_md")), None)
        if hit:
            meta["created_at"] = hit
    if has_text:
        return meta, "done", (status if status in ("running", "error") else None)
    return meta, (status if status in ("running", "error") else "none"), None


def _history_view(op_id, stage: int, scope: str, current: dict) -> list:
    """Прошлые сводки (без текущей): дата, число переписок, уровень, резерв роста."""
    if not op_id or not current:
        return []
    out = []
    for h in get_group_history(op_id, stage, scope):
        # created_at текущей сводки сдвигается при running/error — сверяем и по тексту
        if h.get("created_at") == current.get("created_at") or h.get("content_md") == current.get("content_md"):
            continue
        g = parse_group_md(h.get("content_md") or "")
        out.append({"created_at": h.get("created_at"), "n": h.get("n"), "level": g["level"],
                    "reserve": g["reserve"], "same_n": h.get("n") == current.get("n")})
    return out


def _attach_replies(r: dict, transcript=None, ref=None) -> None:
    m = r.get("metrics") or {}
    r["replies"] = safe_chat_replies(transcript, ref, m.get("n_response"), m.get("median_response_seconds"), r.get("analysis_id"))
    r["reply"] = pool([r["replies"]])
    r["late"] = r["replies"]["late"]


def attach_daily(results: list, rows: list) -> None:
    """Каждой переписке отчёта — r["daily"]: круги оператора по дням (src/daily_rounds) или None.
    Считаем по сохранённому тексту; год для дат — по дню загрузки (или обновления текста).
    daily["lost"] — сколько сообщений файла в тексте нет (в старых текстах нет голосовых, фото,
    стикеров): по ним день может выглядеть днём без ответа. Сбой счёта отчёт не роняет.
    r["replies"] — ответы переписки для сводки по загрузке (src/reply_pool), r["reply"] — они же для показа;
    r["late"] — ответы позже 2 часов: в медиану они не входят; иначе None.
    r["reminders"] — напоминания о себе (src/reminders), только этап 2; иначе None."""
    for r in results:
        r["daily"] = None
        r["reminders"] = None
        _attach_replies(r)
    try:
        refs = {}
        stages = {}
        for a in rows:
            stages[a.get("id")] = a.get("stage") or 2
            refs[a.get("id")] = ref_day(a.get("created_at"), a.get("text_updated_at"))
        # В старых строках анализа бывало несколько переписок на один текст — там по дням не считаем
        per_row = Counter(r.get("analysis_id") for r in results)
        texts = get_transcripts([aid for aid, n in per_row.items() if aid and n == 1])
    except Exception:
        logger.exception("daily rounds: transcripts not loaded")
        return
    for r in results:
        aid = r.get("analysis_id")
        if aid not in texts:
            continue
        try:
            d = daily_rounds(texts[aid], refs.get(aid))
            if d and isinstance(r.get("msg_count"), int):
                d["lost"] = max(0, r["msg_count"] - d["msgs"])
            r["daily"] = d
        except Exception:
            logger.exception("daily rounds failed for analysis %s", aid)
        _attach_replies(r, texts[aid], refs.get(aid))
        if stages.get(aid, 2) in (2, "2"):
            try:
                r["reminders"] = reminders_of(texts[aid], refs.get(aid))
            except Exception:
                logger.exception("reminders failed for analysis %s", aid)


def _prev_upload(db_analysis: Optional[dict]) -> Optional[dict]:
    """Прошлая загрузка для сноски в «Итоге»: ближайшая более ранняя загрузка того же оператора,
    этапа и автора (у старых загрузок без автора — любая) — id (её первая переписка, по ней
    открывается отчёт), at, n, title.
    None — эта загрузка первая. Сбой не роняет отчёт."""
    if not db_analysis or not db_analysis.get("operator_id"):
        return None
    try:
        ups = get_operator_uploads(db_analysis["operator_id"], int(db_analysis.get("stage") or 2),
                                   db_analysis.get("uploaded_by"))
        pos = next((i for i, u in enumerate(ups) if u["batch_id"] == batch_key(db_analysis)), None)
        if not pos:
            return None
        u = ups[pos - 1]
        return {"id": u["first_id"], "at": u["at"], "n": u["n"],
                "title": get_batch_titles([u["batch_id"]]).get(u["batch_id"]) or ""}
    except Exception:
        logger.exception("previous upload lookup failed for analysis %s", db_analysis.get("id"))
        return None


def _point_refs(parsed: dict, results: list, name_of) -> dict:
    """Пункт сводки → переписки, о которых он (services/point_refs). Сбой не роняет отчёт."""
    chats = [{"id": r["analysis_id"], "name": name_of(r)} for r in results if r.get("analysis_id")]
    cache: dict = {}

    def texts():
        if "t" not in cache:
            cache["t"] = get_transcripts([c["id"] for c in chats])
        return cache["t"]
    try:
        return group_refs(parsed, chats, texts)
    except Exception:
        logger.exception("summary point references failed")
        return {}


def _group_ctx(results: list, stage: int, group_md: str, history: list = None, prev_upload: dict = None) -> dict:
    """Данные блока «Итог»: разобранная сводка + цифры по готовым разборам.
    prev_upload — прошлая загрузка оператора (_prev_upload) для сноски со ссылкой, None — сноски нет."""
    # Промежуточные переписки (ещё идут) считаются наравне с остальными: разбор сделан без минуса за финал
    n_interim = sum(1 for r in results if r.get("interim"))
    done = [r for r in results if r.get("ai_state") == "done" and isinstance(r.get("ai_data"), dict)]
    if int(stage or 2) == 2:
        # В старых разборах без фаз шанс — на продолжение общения, а не на покупку: не смешиваем
        done = [r for r in done if r["ai_data"].get("phases")]
    chances = [r["ai_data"].get("continuation_chance") for r in done
               if isinstance(r["ai_data"].get("continuation_chance"), (int, float))]
    overalls = [r["ai_data"].get("overall") for r in done if isinstance(r["ai_data"].get("overall"), (int, float))]
    with_phases = [r for r in done if r["ai_data"].get("phases")]
    stuck = Counter((r["ai_data"]["phases"] or {}).get("stuck") for r in with_phases)
    stuck.pop(None, None)
    parsed = parse_group_md(group_md)
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    avg = lambda xs: (sum(xs) / len(xs)) if xs else None
    name_of = lambda r: (r.get("client_name") or (r.get("chat") or {}).get("client_name") or "Собеседник")
    # Набивщик: лучшие диалоги, типы собеседников, критерии — считаем по разборам, текст ИИ — как пояснение
    top = []
    if int(stage or 2) == 1 and len(done) > 3:  # из 2–3 диалогов «лучшие» — это все подряд
        why = {k.lower(): v for k, v in parsed["top_why"].items()}
        for r in sorted((r for r in done if num(r["ai_data"].get("overall"))),
                        key=lambda r: -r["ai_data"]["overall"])[:3]:
            nm = name_of(r)
            hit = next((v for k, v in why.items() if k and (nm.lower().startswith(k) or k.startswith(nm.lower()))), "")
            top.append({"name": nm, "overall": r["ai_data"]["overall"], "why": hit or r["ai_data"].get("overall_note") or ""})
    types = {}
    for r in done:
        t = (r["ai_data"].get("client_type") or "").strip()
        if t:
            types.setdefault(t, []).append(r["ai_data"])
    type_rows = sorted(({"type": t, "n": len(ds),
                         "overall": avg([d["overall"] for d in ds if num(d.get("overall"))]),
                         "chance": avg([d["continuation_chance"] for d in ds if num(d.get("continuation_chance"))])}
                        for t, ds in types.items()), key=lambda x: -x["n"])
    crit_avg = {k: avg([(r["ai_data"].get("scores") or {}).get(k) for r in done
                        if num((r["ai_data"].get("scores") or {}).get(k))])
                for k in ("emotion", "human", "reactions", "balance", "finale")}
    return {
        "refs": _point_refs(parsed, results, name_of),
        "top": top,
        "types": type_rows,
        "crit_avg": crit_avg,
        "stage": int(stage or 2),
        "parsed": parsed,
        # Новый формат сводки — до вырезания скрытых после спора пунктов (их режут позже)
        "structured": bool(parsed.get("pros") or parsed.get("cons") or parsed.get("reserve")),
        "n_ai": len(with_phases) if int(stage or 2) == 2 else len(done),
        "avg_chance": (sum(chances) / len(chances)) if chances else None,
        "avg_overall": (sum(overalls) / len(overalls)) if overalls else None,
        "funnel": group_funnel(with_phases) if with_phases else [],
        "main_stuck": stuck.most_common(1)[0][0] if stuck else None,
        "history": history or [],
        "prev_upload": prev_upload,
        "n_interim": n_interim,
        "n_done": len(done),
        # Разборы по прежней шкале (продажник — до 2026-11-24, набивщик — до 2026-12-22): их оценки мягче новых
        "n_old_scale": sum(1 for r in done if not r["ai_data"].get("scale")),
    }


def _qa_view(q: dict, names=()) -> dict:
    """names — имена собеседников группы: в тексте ответа они ведут к разбору переписки."""
    return {
        "id": q["id"], "question": q.get("question") or "", "status": q.get("status"),
        "error": q.get("error") or "", "asked_by": q.get("asked_by_name") or "",
        "created_at": fmt_dt(q.get("created_at")),
        "html": render_answer(q.get("answer_md") or "", names) if q.get("status") == "done" else "",
    }


def _report_feedback(current_user: dict, results: list, gv: Optional[dict], op_id, stage: int, scope: str,
                     group_summary: Optional[dict], chat_rows: Optional[list] = None,
                     group_rows: Optional[list] = None) -> dict:
    """Споры по отчёту (для fb_info в шаблонах) + плашка «Сводка устарела» в gv.

    Не-админам скрытые после спора пункты вырезаем из данных — тогда и счётчики
    («3 совета») сходятся с тем, что видно; админ видит их серыми с «вернуть»."""
    admin = _is_admin(current_user)
    by_aid: dict = {}
    if chat_rows is None:
        chat_rows = list_ai_feedback_for_analyses([r.get("analysis_id") for r in results])
    for row in chat_rows:
        by_aid.setdefault(row["analysis_id"], []).append(row)
    chat_fb = {aid: fbsvc.index_rows(rows) for aid, rows in by_aid.items()}
    if group_rows is None:
        group_rows = list_ai_feedback_for_group(op_id, stage, scope) if op_id else []
    group_fb = fbsvc.index_rows(group_rows) if op_id else {}
    if not admin:
        for r in results:
            hidden = {h for h, e in (chat_fb.get(r.get("analysis_id")) or {}).items() if e["hidden"]}
            if hidden and isinstance(r.get("ai_data"), dict):
                r["ai_data"] = fbsvc.strip_hidden_chat(r["ai_data"], hidden)
        if gv:
            fbsvc.strip_hidden_group(gv.get("parsed"), {h for h, e in group_fb.items() if e["hidden"]})
    if gv is not None:
        hist = get_group_history(op_id, stage, scope, 5) if group_summary and group_summary.get("status") != "done" else None
        gv["stale"] = summary_staleness(group_summary, results, hist,
                                        usable=lambda r: _summary_usable(r.get("ai_meta"), stage))
    return {"chat": chat_fb, "group": group_fb, "admin": admin}


def _fb_chat_data(aid: int) -> Optional[dict]:
    """Разбор переписки в том виде, как на странице (нормализованный), — без транскрипта:
    для сверки пунктов спора хватает JSON разбора."""
    llm = get_llm_qualitative(aid) if aid else None
    if not llm or not isinstance(llm.get("data"), dict):
        return None
    try:
        return _normalize_recs(_strip_leaks(dict(llm["data"])))
    except Exception:
        logger.exception("ai_data normalize failed for analysis %s", aid)
        return llm["data"]


def _fb_group_uploader(row: dict) -> Optional[int]:
    """Чья группа у спора: автор загрузки из scope сводки, uploaded_by — у разбора."""
    if row.get("scope_kind") == "group":
        return scope_uploader(row.get("scope"))
    return row.get("uploaded_by")


def _fb_hidden_chat(rows: list) -> dict:
    """Скрытые после спора пункты разборов: {analysis_id: {хеш}}."""
    by_aid: dict = {}
    for row in list_ai_feedback_for_analyses([a.get("id") for a in rows]):
        if row.get("hidden"):
            by_aid.setdefault(row["analysis_id"], set()).add(row["item_hash"])
    return by_aid


def _fb_export_llm(by_aid: dict):
    """get_llm для выгрузок: разбор без скрытых пунктов. Выгрузки уходят людям вне админки —
    режем для всех, и админа тоже. Хеши на странице считаются по нормализованным данным —
    режем их же (format_qual_md нормализует повторно, на результат это не влияет)."""
    def get(aid):
        llm = get_llm_qualitative(aid)
        hidden = by_aid.get(aid)
        if hidden and llm and isinstance(llm.get("data"), dict):
            data = _normalize_recs(_strip_leaks(dict(llm["data"])))
            llm = {**llm, "data": fbsvc.strip_hidden_chat(data, hidden)}
        return llm
    return get


def _fb_group_md(current_user: Optional[dict], op_id, stage: int, scope: str, md: str) -> str:
    """Текст сводки без скрытых пунктов. current_user=None — выгрузка (режем для всех),
    иначе админ видит полный текст как есть."""
    if not md or not op_id or (current_user is not None and _is_admin(current_user)):
        return md
    hidden = {r["item_hash"] for r in list_ai_feedback_for_group(op_id, stage, scope) if r.get("hidden")}
    return fbsvc.strip_hidden_group_md(md, hidden) if hidden else md


def _ai_cost_estimate(stage: int, n_chats: int, n_groups: int) -> dict:
    """Оценка стоимости n_chats разборов и n_groups сводок по цене прогона на нынешней модели.

    Общая для /admin/regen и подтверждений «Пересоздать» в отчёте.
    cost=None — у модели нет известной цены; approx — истории мало, взята грубая прикидка."""
    total, approx, parts = 0.0, False, {}
    priced = llm_usage.cost_usd(_model_name()) is not None
    for purpose, n in (("analysis", n_chats), ("group", n_groups)):
        avg, _, exact = llm_usage.avg_cost_now(get_llm_usage_rows(purpose=purpose, stage=stage), _model_name())
        if avg is not None:
            per, approx = avg, approx or (n > 0 and not exact)
        else:
            # Истории мало — грубая прикидка, помечаем «примерно»
            per, approx = llm_usage.ROUGH_RUN_COST[purpose], approx or n > 0
        parts[purpose] = {"n": n, "per": round(per, 4), "from_history": avg is not None}
        total += per * n
    # Модель без известной цены — стоимость «—», количество всё равно показываем
    return {"cost": round(total, 2) if priced else None, "approx": approx, "parts": parts, "priced": priced}


def _ai_missing(stage: int, op_rows: list, with_text: set) -> int:
    """Переписки с текстом, чей разбор не годится в сводку — их доразберёт сборка сводки
    (тот же отбор, что у сервера: _summary_ready в _collect_items/_cached_md)."""
    return sum(1 for a in op_rows if a.get("id") in with_text and not _summary_ready(_llm_from_row(a), stage))


def _report_ai_cost(stage: int, op_rows: list, with_text: set) -> dict:
    """Счётчики для подтверждений платных кнопок отчёта (data-атрибуты #ai-cost в dashboard.html).

    Цены в отчёт не отдаём — оценка стоимости есть только у главного админа (/admin/regen, /admin/usage).
    n — переписок группы с сохранённым текстом (их пересоздаёт «Пересоздать отчёт»);
    missing — из них без годного разбора (их доразберёт сборка сводки; обновляется опросом ai-status)."""
    return {
        "n": sum(1 for a in op_rows if a.get("id") in with_text),
        "missing": _ai_missing(stage, op_rows, with_text),
    }
