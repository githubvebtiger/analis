"""Загрузка экспортов переписок: форма и разбор (/upload, /analyze)."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import List
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app import jobs
from app.db import (
    chat_exists_for_operator, chats_by_hash, claim_group_running, claim_llm_running, count_operator_batches,
    get_all_operators, get_analyses_for_batch, get_analysis_by_id, get_batch_titles, get_operator_by_name,
    get_recent_batch_titles,
    get_set, hash_exists_for_uploader, save_analysis, save_chat, set_batch_title, set_item_ids, SET_MAX,
    update_chat_transcript,
)
from app.groups import group_rows, scope_of
from app.services.ai_auto import auto_ai
from app.services import analyses_filter as afilter
from app.services import outcome_sets as S
from app.services import outcomes
from app.services.ai_jobs import _gen_report_worker, _llm_from_row, _summary_ready
from app.errors import UploadFileError, upload_reason
from app.sanitize import fix_mojibake
from app.security import csrf_ok
from app.services.analysis_service import _single_file_analysis, process_uploaded_pdfs
from app.services.llm_analysis import build_transcript
from app.web import _analyses_visible, _model_name, _qint, _render, _uploader_filter, get_current_user

logger = logging.getLogger("analis")

router = APIRouter()


MAX_UPLOAD_SIZE = 25 * 1024 * 1024  # 25 MB


MAX_UPLOAD_FILES = 10


def _norm_msg(t) -> str:
    return " ".join((t or "").split()).lower().strip()


# Перекрытие с уже загруженным: сравнение только сообщений от 8 символов («привет» повторяется везде)
OVERLAP_MIN_MSGS = 4        # меньше сравнимых сообщений — молчим
OVERLAP_MIN_RATIO = 0.5     # меньше половины совпало — это не тот же диалог


def _overlap_with_existing(operator_id: int, chat, client_name: str):
    """Тот же диалог из другого экспорта: перекрытие двух загрузок считается дважды
    (в динамике и в базе продажника). Сверяем нормализованные тексты сообщений
    с последними переписками этого оператора с сохранённым текстом.
    → {"label": "…", "ratio": 0.87} или None."""
    import difflib
    from src.vk_parser import _name_key
    from app.db import recent_transcript_chats
    from app.services.reprocess import messages_from_transcript
    new = {_norm_msg(m.text) for m in chat.messages if len(_norm_msg(m.text)) >= 8}
    if len(new) < OVERLAP_MIN_MSGS:
        return None
    nk = _name_key(client_name or "")
    best_row, best_ratio = None, 0.0
    for row in recent_transcript_chats(operator_id):
        rnk = _name_key(row.get("client_name") or "")
        if nk and rnk and difflib.SequenceMatcher(None, nk, rnk).ratio() < 0.6:
            continue                      # похожий клиент — иначе сравнение бессмысленно
        try:
            old, _, _ = messages_from_transcript(row.get("transcript") or "")
        except Exception:
            continue
        old = {_norm_msg(m.text) for m in old if len(_norm_msg(m.text)) >= 8}
        if not old:
            continue
        ratio = len(new & old) / len(new)
        if ratio > best_ratio:
            best_row, best_ratio = row, ratio
    if not best_row or best_ratio < OVERLAP_MIN_RATIO:
        return None
    title = get_batch_titles([best_row.get("batch_id") or 0]).get(best_row.get("batch_id")) or ""
    when = (best_row.get("created_at") or "")[:10]
    label = " · ".join(x for x in (best_row.get("client_name") or "клиент", title or when) if x)
    return {"label": label, "ratio": round(best_ratio, 2)}


def _refresh_duplicates(dups: list, uploader_id) -> list:
    """Повторная загрузка уже загруженного файла: обновить текст переписки, если сборка текста
    с тех пор изменилась (например, раньше в текст не попадали голосовые, фото, стикеры).
    dups — [(UploadFile, hash)]. Только свои загрузки. Разбираем заново с теми же входными
    данными, что при первой загрузке (имя файла, имя собеседника) — иначе текст мог бы
    поменяться не из-за сборщика. Разбор ИИ остаётся — в отчёте пометка «текст обновлён».
    → id разборов, у которых текст поменялся."""
    from src.validation import ValidationError
    refreshed = []
    for f, h in dups:
        done_chats = set()
        for r in chats_by_hash(h):
            if r.get("uploaded_by") != uploader_id or r["chat_id"] in done_chats:
                continue
            done_chats.add(r["chat_id"])
            try:
                f.file.seek(0)
                src = SimpleNamespace(filename=r.get("original_filename") or f.filename, file=f.file)
                res = process_uploaded_pdfs([src], [r.get("client_name") or ""]).get("results") or []
                if not res:
                    continue
                transcript = build_transcript(res[0]["chat"])
            except (ValidationError, UploadFileError) as e:
                logger.warning("re-parse of duplicate %s skipped: %s", r.get("original_filename"), e.__cause__ or e)
                continue
            except Exception:
                logger.exception("re-parse of duplicate %s failed", r.get("original_filename"))
                continue
            try:
                old = (json.loads(r.get("raw_data") or "{}") or {}).get("transcript") or ""
            except Exception:
                old = ""
            if not transcript or old == transcript:
                continue
            update_chat_transcript(r["chat_id"], transcript)
            refreshed.append(r["analysis_id"])
            logger.info("transcript refreshed: chat %s analysis %s (%s → %s chars)",
                        r["chat_id"], r["analysis_id"], len(old), len(transcript))
    return refreshed


def _auto_ai() -> bool:
    return auto_ai()


def _auto_outcomes(ids: list) -> None:
    """Исход переписок продажника — в фоне, при тех же условиях, что и автоматический разбор.
    Набивщиков и переписки с актуальным исходом start_outcomes отсеет сама."""
    if ids and _auto_ai():
        try:
            outcomes.start_outcomes(ids)
        except Exception:
            logger.exception("auto outcome trigger failed")


def _recheck_same_client(operator_id: int, fresh: list) -> None:
    """П.6 плана: у старых переписок того же клиента исход «пока не ясно»/«пропал» сомнителен —
    переразметить с continuation-контекстом. fresh — [{"analysis_id", "client_name", "transcript"}]."""
    if fresh and _auto_ai():
        try:
            n = outcomes.recheck_continuations(operator_id, fresh)
            if n:
                logger.info("same-client outcome recheck: %s old chat(s) queued (operator %s)", n, operator_id)
        except Exception:
            logger.exception("same-client outcome recheck failed")


def _add_target(current_user: dict, add_to) -> dict | None:
    """Загрузка, в которую дозагружают переписки: по id любой её переписки. Только своя
    (новые файлы записываются на загрузившего — в чужую группу их не положить)."""
    aid = _qint(add_to)
    a = get_analysis_by_id(aid) if aid and 0 < aid < 2 ** 63 else None
    if not a or not a.get("batch_id") or a.get("uploaded_by") != current_user.get("id"):
        return None
    rows = group_rows(a)
    if not rows:
        return None
    return {"id": a["id"], "batch_id": a["batch_id"], "operator_id": a.get("operator_id"),
            "operator_name": rows[0].get("operator_name") or "", "stage": int(a.get("stage") or 2),
            "title": get_batch_titles([a["batch_id"]]).get(a["batch_id"]) or "",
            "at": min((r.get("created_at") or "" for r in rows), default=""), "n": len(rows)}


def _set_target(current_user: dict, to_set) -> dict | None:
    """Набор «успешные и неуспешные», в который грузят: только свой (менять состав может владелец)."""
    sid = _qint(to_set)
    s = get_set(sid) if sid else None
    return s if s and S.can_edit_items(current_user, s) else None


def _to_set_redirect(user: dict, target_set: dict, ids: list, existing_ids: list, stage1_n: int, foreign_n: int) -> RedirectResponse:
    """Загрузка в набор закончена: кладём переписки в набор и возвращаем на его страницу.
    existing — уже были загружены (добавлены без дубля), stage1 — загружены как набивщик, foreign — чужие."""
    before = set(set_item_ids(target_set["id"]))
    res = S.add_chats(user, target_set, ids)
    # existing — сколько уже загруженных переписок реально добавилось в набор (а не все дубликаты)
    existing_n = len((set(set_item_ids(target_set["id"])) - before) & set(existing_ids))
    q = [f"{k}={v}" for k, v in (("existing", existing_n), ("stage1", stage1_n), ("foreign", foreign_n)) if v]
    if res.get("full"):
        q.append("notice=full")
    return RedirectResponse(url=f"/compare/sets/{target_set['id']}" + ("?" + "&".join(q) if q else ""), status_code=303)


@router.get("/upload", response_class=HTMLResponse)
async def upload_form(request: Request):
    current_user = get_current_user(request)
    if not current_user:
        return RedirectResponse(url="/login", status_code=302)
    recent = _analyses_visible(current_user, 5)
    error = request.query_params.get("error")
    operators = get_all_operators()
    # Дозагрузка из отчёта: оператор и этап уже выбраны
    pre_op = request.query_params.get("operator") or ""
    if pre_op not in {o["name"] for o in operators}:
        pre_op = ""
    # Роль без выбора по умолчанию — пользователь выбирает сам (кроме дозагрузки из отчёта)
    _st = request.query_params.get("stage")
    pre_stage = int(_st) if _st in ("1", "2") else None
    # Дозагрузка в существующую загрузку (кнопка «Добавить переписки» в отчёте): оператор и роль — её
    add = _add_target(current_user, request.query_params.get("add_to"))
    if add:
        pre_op, pre_stage = add["operator_name"], add["stage"]
    # Загрузка в набор (кнопка на странице набора): в наборе только продажники
    to_set = None if add else _set_target(current_user, request.query_params.get("to_set"))
    to_set_free = max(SET_MAX - len(set_item_ids(to_set["id"])), 0) if to_set else 0
    if to_set:
        pre_stage = 2
    return _render("upload.html", {
        "request": request, "recent": recent, "current_user": current_user,
        "error": error, "operators": operators,
        # После ошибки оператор/роль приходят в ссылке ради предвыбора — это не дозагрузка из отчёта
        "pre_operator": pre_op, "pre_stage": pre_stage, "add": add, "to_set": to_set, "to_set_free": to_set_free,
        # Название анализа: после ошибки возвращаем введённое, в подсказке — недавние названия
        "pre_title": afilter.clean_title(request.query_params.get("title")),
        "recent_titles": get_recent_batch_titles(_uploader_filter(current_user)),
        "title_max": afilter.TITLE_MAX,
    })


@router.post("/analyze", response_class=HTMLResponse)
async def analyze(
    request: Request,
    files: List[UploadFile] = File(...),
    client_names: str = Form(""),
    operator_name: str = Form(""),
    stage: str = Form(""),
    interim: str = Form(""),
    interim_idx: List[str] = Form([]),
    title: str = Form(""),
    add_to: str = Form(""),
    to_set: str = Form(""),
):
    current_user = get_current_user(request)
    if not current_user:
        # Сессия закончилась, пока заполняли форму: на странице входа скажем, что файлы не ушли
        return RedirectResponse(url="/login?expired=1", status_code=302)
    # «Ещё идёт» — отметка по каждому файлу: interim_idx — номера файлов в порядке выбора (с нуля);
    # interim=1 — все файлы разом. Таким перепискам ИИ не снижает оценку за то, что финала пока не было.
    all_interim = str(interim).strip() == "1"
    interim_set = {int(x) for x in (str(v).strip() for v in interim_idx) if x.isascii() and x.isdigit() and len(x) <= 4}
    # Название анализа (загрузки) — необязательное; видно в списке анализов и в отчёте
    upload_title = afilter.clean_title(title)
    # Дозагрузка: переписки идут в существующую загрузку (её отчёт и сводка), а не в новую
    add = _add_target(current_user, add_to)
    if add:
        # Оператор и роль — как у анализа, а не из формы
        operator_name, stage = add["operator_name"], str(add["stage"])
    # Загрузка в набор «успешные и неуспешные»: только владелец, только продажник
    target_set = _set_target(current_user, to_set)
    if target_set:
        stage = "2"

    def _err(msg: str) -> RedirectResponse:
        # Выбранные оператор и роль сохраняем в ссылке — после ошибки не выбирать заново
        extra = ""
        if (operator_name or "").strip():
            extra += f"&operator={quote(operator_name.strip())}"
        if str(stage).strip() in ("1", "2"):
            extra += f"&stage={str(stage).strip()}"
        if upload_title:
            extra += f"&title={quote(upload_title)}"
        if add:
            extra += f"&add_to={add['id']}"
        if _qint(to_set):
            extra += f"&to_set={_qint(to_set)}"
        return RedirectResponse(url=f"/upload?error={quote(msg)}{extra}", status_code=303)

    if not files:
        return _err("Файлы не выбраны — добавьте хотя бы одну переписку.")
    if len(files) > MAX_UPLOAD_FILES:
        return _err(f"За раз можно загрузить не больше {MAX_UPLOAD_FILES} файлов — разбейте на несколько загрузок.")

    if to_set.strip() and not target_set:
        return _err("Набор не найден, или загружать в него может только тот, кто его создал.")
    if target_set and add_to.strip():
        return _err("Нельзя одновременно дозагружать в анализ и в набор — выберите что-то одно.")
    if target_set:
        free = max(SET_MAX - len(set_item_ids(target_set["id"])), 0)
        if len(files) > free:
            return _err(f"В наборе осталось мест: {free}. Выберите меньше файлов или уберите переписки из набора.")

    for f in files:
        f.filename = fix_mojibake(f.filename)     # имена из архива, распакованного в Windows: «╨а╨╛╨╝╨░╨╜» → «Роман»
        name = (f.filename or "").lower()
        if not (name.endswith(".pdf") or name.endswith(".json")):
            return _err(f"Файл «{f.filename}» не подходит: нужны PDF (выгрузка VK или Telegram) или JSON (Telegram).")
        f.file.seek(0, 2)
        size = f.file.tell()
        f.file.seek(0)
        if size > MAX_UPLOAD_SIZE:
            return _err(f"Файл «{f.filename}» больше {MAX_UPLOAD_SIZE // (1024*1024)} МБ — такой не загрузится.")

    # Роль обязательна: по умолчанию не выбрана, чтобы продажника не разобрали как набивщика
    if str(stage).strip() not in ("1", "2"):
        return _err("Выберите этап: набивщик или продажник.")
    stage = int(str(stage).strip())

    try:
        from src.validation import ValidationError
        operator_name = (operator_name or "").strip()
        op = get_operator_by_name(operator_name) if operator_name else None
        if not op:
            return _err("Выберите оператора из списка. Новых операторов создаёт администратор.")
        if add_to and not add:
            return _err("Анализ, в который вы добавляли переписки, не найден — возможно, его удалили.")
        target_op_id = op["id"]
        uploader_id = current_user.get("id")

        client_list = [c.strip() for c in client_names.splitlines() if c.strip()] if client_names else []

        file_hashes: list[str] = []
        for f in files:
            f.file.seek(0)
            content = f.file.read()
            h = hashlib.sha256(content).hexdigest()
            file_hashes.append(h)
            f.file.seek(0)

        # В набор идут и уже загруженные свои разборы продажника: дубликат не пропадает, а кладётся в набор
        set_existing, set_stage1, set_foreign = [], 0, 0
        if target_set:
            for h in dict.fromkeys(file_hashes):
                mine = [r for r in chats_by_hash(h) if r.get("uploaded_by") == uploader_id]
                if not mine:
                    if chat_exists_for_operator(target_op_id, h):
                        set_foreign += 1          # загружен к этому оператору другим пользователем
                    continue
                sellers = [r["analysis_id"] for r in mine
                           if int((get_analysis_by_id(r["analysis_id"]) or {}).get("stage") or 2) == 2]
                if sellers:
                    set_existing.append(max(sellers))   # самый новый разбор продажника
                else:
                    set_stage1 += 1               # загружен как набивщик

        # Строгий дедуп: этот пользователь не может загрузить тот же файл повторно
        # ни к какому оператору (не только к тому же). Дубликаты пропускаем, а не
        # отказываем во всей загрузке — при дозагрузке часто выбирают всю папку.
        keep, seen, skipped, dups = [], set(), [], []
        for idx, h in enumerate(file_hashes):
            if h in seen:
                skipped.append(files[idx].filename or "файл")
                continue
            if hash_exists_for_uploader(uploader_id, h) or chat_exists_for_operator(target_op_id, h):
                skipped.append(files[idx].filename or "файл")
                dups.append((files[idx], h))
                seen.add(h)
                continue
            seen.add(h)
            keep.append(idx)
        # Уже загруженные файлы не добавляем, но текст переписки обновляем, если он собран по-старому
        refreshed = _refresh_duplicates(dups, uploader_id) if dups else []
        if not keep:
            if target_set:
                _auto_outcomes(refreshed)
                return _to_set_redirect(current_user, target_set, set_existing, set_existing, set_stage1, set_foreign)
            if refreshed:
                _auto_outcomes(refreshed)
                return RedirectResponse(url=f"/analysis/{refreshed[0]}?skipped={len(skipped)}&refreshed={len(refreshed)}",
                                        status_code=303)
            return _err("Все выбранные файлы уже загружены ранее — добавлять нечего.")
        # Отметки «ещё идёт» привязаны к номерам файлов в форме — после пропуска дубликатов номера сдвигаются
        # Считаем по содержимому: из двух одинаковых файлов остаётся первый, отметка могла стоять на втором
        marked = {file_hashes[i] for i in interim_set if i < len(file_hashes)}
        file_interim = [all_interim or file_hashes[i] in marked for i in keep]
        if skipped:
            files = [files[i] for i in keep]
            file_hashes = [file_hashes[i] for i in keep]
            if client_list:
                client_list = [client_list[i] if i < len(client_list) else "" for i in keep]

        # П.21: имя оператора из формы — алиасом для распознавания автора в Telegram JSON
        # (раньше список «Я/Me» был захардкожен: оператор с другим именем уходил в собеседника)
        aliases = [operator_name] if operator_name else None
        analysis = process_uploaded_pdfs(files, client_list, operator_aliases=aliases)

        batch_id = add["batch_id"] if add else uuid.uuid4().hex
        saved_aids: list[int] = []
        fresh_seller: list[dict] = []   # для переразметки старых исходов того же клиента (п.6)
        old_n = 0                       # переписки длиннее ~2 лет (п.25: «круги по дням» их ломают)
        MAX_AGE = timedelta(days=730)
        for idx, r in enumerate(analysis["results"]):
            file_hash = file_hashes[idx] if idx < len(file_hashes) else None
            chat_obj = r["chat"]
            parsed_n = len(chat_obj.messages)
            declared_n = getattr(chat_obj, "declared_messages", parsed_n) or parsed_n
            try:
                transcript = build_transcript(chat_obj)
            except Exception:
                transcript = ""
            chat_id = save_chat(
                operator_id=target_op_id,
                client_name=chat_obj.client_name,
                filename=r.get("original_filename", "uploaded.pdf"),
                message_count=parsed_n,
                turn_count=len(chat_obj.turns),
                raw_summary={"turns": len(chat_obj.turns), "transcript": transcript},
                file_hash=file_hash
            )
            aid = save_analysis(
                chat_id=chat_id,
                operator_id=target_op_id,
                declared=declared_n,
                parsed=parsed_n,
                metrics={
                    "median": r["metrics"].median_response_seconds,
                    "min": r["metrics"].min_response_seconds,
                    "max": r["metrics"].max_response_seconds,
                    "n": r["metrics"].n_response,
                    "chars_op": r["metrics"].chars_operator,
                    "chars_cl": r["metrics"].chars_client,
                    "dropped_neg": getattr(r["metrics"], "n_dropped_negative", 0),
                    "dropped_gap": getattr(r["metrics"], "n_dropped_gap", 0),
                    # П.27: вложения без текста — «объём текста» их не показывает
                    "attachments": getattr(r["metrics"], "n_attachments", 0),
                    "voice": getattr(r["metrics"], "n_voice", 0),
                },
                profiles={name: {"total_chats": p.total_chats} for name, p in analysis["client_profiles"].items()},
                qualitative={"engagement_count": len(r["qualitative"].get("engagement", []))},
                full_analysis=_single_file_analysis(r),
                batch_id=batch_id,
                stage=stage,
                uploaded_by=uploader_id,
                interim=file_interim[idx] if idx < len(file_interim) else all_interim,
            )
            saved_aids.append(aid)
            if stage == 2 and transcript:
                fresh_seller.append({"analysis_id": aid, "client_name": chat_obj.client_name, "transcript": transcript})
            # П.25: возраст переписки — по первым и последним сообщениям (служебные даты 1970 мимо)
            dts = [m.dt for m in chat_obj.messages if m.dt and m.dt.year > 1971]
            if dts and (max(dts) - min(dts)) > MAX_AGE:
                old_n += 1

        if saved_aids and not add:
            if upload_title:
                set_batch_title(batch_id, upload_title)
            else:
                # П.24: уникальное имя по умолчанию — без имён загрузок сравнения «загрузка 1 vs 2» путаются
                # (в базе было по несколько загрузок с одним именем). Оператор · дата · № по его загрузкам.
                n = count_operator_batches(target_op_id)     # эта загрузка уже посчитана
                set_batch_title(batch_id, f"{operator_name} · {datetime.now():%d.%m.%Y} · №{n}")

        logger.info("Analysis saved. ids=%s chats=%s operator=%s", saved_aids, len(analysis.get("results", [])), operator_name)

        if _auto_ai():
            try:
                # Группа — эта загрузка (при дозагрузке — вместе с прежними её переписками)
                op_rows = get_analyses_for_batch(batch_id)
                scope = scope_of(op_rows[0])
                key = f"report-{target_op_id}-{stage}-{scope}"
                # Отчёт этой группы уже идёт в этом процессе — он сам подберёт новые переписки
                if not jobs.is_running(key):
                    # Захват в БД: второй воркер gunicorn (или кнопка) не запустит те же разборы
                    own = {a["id"] for a in op_rows
                           if not _summary_ready(_llm_from_row(a), int(stage or 2)) and claim_llm_running(a["id"])}
                    group_owned = len(op_rows) >= 2 and claim_group_running(target_op_id, int(stage or 2), scope)
                    if own or group_owned:
                        jobs.start(key, _gen_report_worker, target_op_id, op_rows, _model_name(), False,
                                   int(stage or 2), scope, own, group_owned)
            except Exception:
                logger.exception("auto AI report trigger failed")
        _auto_outcomes(saved_aids + refreshed)
        _recheck_same_client(target_op_id, fresh_seller)

        if target_set:
            return _to_set_redirect(current_user, target_set, saved_aids + set_existing,
                                    set_existing, set_stage1, set_foreign)
        url = f"/analysis/{saved_aids[0]}"
        qs = []
        if skipped:
            qs.append(f"skipped={len(skipped)}")
            if refreshed:
                qs.append(f"refreshed={len(refreshed)}")
        if old_n and not add:
            qs.append(f"old={old_n}")
        if qs:
            url += "?" + "&".join(qs)
        return RedirectResponse(url=url, status_code=303)
    except UploadFileError as e:
        # Причина уже словами и с именем файла (app/errors.py); подробности — в журнале
        rest = " Остальные файлы из этой загрузки тоже не сохранены: уберите этот файл и загрузите их снова." if len(files) > 1 else ""
        return _err(f"{e}{rest}")
    except Exception as e:
        from src.validation import ValidationError
        if isinstance(e, ValidationError):
            logger.warning("upload validation failed: %s", e)
            return _err("Файл не загружен: " + upload_reason(e))
        logger.exception("Unexpected error during analysis")
        return _err("Файлы не загружены: на сервере произошёл сбой. Попробуйте ещё раз; если повторится, сообщите администратору.")


@router.post("/upload/preview")
async def upload_preview(request: Request):
    """П.22: превью разбора до подтверждения — форма на /upload шлёт сюда те же файлы,
    ничего не сохраняя: на каждый файл — распознано/заявлено, возраст, повторы и причины отказов.
    Пользователь видит проблемы до записи в базу, а не постфактум в отчёте.
    Ответ — JSON для отрисовки таблицей; повторная отправка формы (/analyze) не зависит от превью."""
    current_user = get_current_user(request)
    if not current_user:
        return JSONResponse({"error": "Сначала войдите."}, status_code=401)
    form = await request.form()
    if not csrf_ok(request, form.get("csrf_token")):
        return JSONResponse({"error": "Страница устарела — обновите и повторите."}, status_code=403)
    # Проверка не по isinstance: у FastAPI класс UploadFile может отличаться от того,
    # что кладёт в форму TestClient/сервер — смотрим на признак файла (имя + чтение)
    files = [f for f in form.getlist("files") if getattr(f, "filename", "") and hasattr(f, "read")]
    if not files:
        return JSONResponse({"error": "Файлы не выбраны."}, status_code=400)
    if len(files) > MAX_UPLOAD_FILES:
        return JSONResponse({"error": f"Файлов больше, чем {MAX_UPLOAD_FILES}."}, status_code=400)
    operator_name = fix_mojibake((form.get("operator_name") or "").strip())
    client_names = fix_mojibake(form.getlist("client_names"))
    stage = _qint(form.get("stage")) or 2
    op = await run_in_threadpool(get_operator_by_name, operator_name)
    out = {"operator": operator_name, "operator_exists": bool(op), "stage": stage, "files": []}
    aliases = [operator_name] if operator_name else None
    for i, f in enumerate(files[:MAX_UPLOAD_FILES]):
        name = fix_mojibake(f.filename)
        item = {"name": name, "status": "ok", "parsed": None, "declared": None,
                "missed": None, "old": False, "duplicate": False, "overlap": None, "reason": ""}
        try:
            # Размер проверяем до полного чтения (образец: /analyze, строки 301–305)
            try:
                f.file.seek(0, 2)
                size = f.file.tell()
                f.file.seek(0)
            except (AttributeError, OSError, ValueError):
                size = None
            if size is not None and size > MAX_UPLOAD_SIZE:
                item.update(status="error",
                            reason=f"Файл «{name}» больше {MAX_UPLOAD_SIZE // (1024*1024)} МБ — такой не разберётся.")
                out["files"].append(item)
                continue
            content = await f.read()
            if len(content) > MAX_UPLOAD_SIZE:
                item.update(status="error", reason="Файл больше 25 МБ.")
            else:
                h = hashlib.md5(content).hexdigest()
                item["duplicate"] = await run_in_threadpool(hash_exists_for_uploader, h, current_user.get("id"))
                cname = client_names[i] if i < len(client_names) and client_names[i] else None
                src = SimpleNamespace(filename=name, file=io.BytesIO(content))
                try:
                    res = await run_in_threadpool(process_uploaded_pdfs, [src], [cname or ""], aliases)
                    chat = res["results"][0]["chat"]
                    parsed = len(chat.messages)
                    declared = getattr(chat, "declared_messages", None) or parsed
                    item.update(parsed=parsed, declared=declared)
                    if parsed != declared:
                        item["missed"] = max(0, declared - parsed)
                        item["reason"] = (f"В файле заявлено {declared}, распознано {parsed} — "
                                          f"часть сообщений могла потеряться на границах страниц.")
                    dts = [m.dt for m in chat.messages if m.dt and m.dt.year > 1971]
                    if dts and (max(dts) - min(dts)) > timedelta(days=730):
                        item["old"] = True
                    # Перекрытие с уже загруженным (тот же диалог из другого экспорта — другой хэш файла)
                    if op and not item["duplicate"]:
                        item["overlap"] = await run_in_threadpool(
                            _overlap_with_existing, int(op["id"]), chat, cname or chat.client_name)
                except UploadFileError as e:
                    item.update(status="error", reason=upload_reason(e))
                except Exception as e:
                    from src.validation import ValidationError
                    if isinstance(e, ValidationError):
                        item.update(status="error", reason=upload_reason(e))
                    else:
                        logger.exception("preview parse failed for %s", name)
                        item.update(status="error", reason="Файл не разобран: проверьте формат экспорта.")
        except Exception:
            logger.exception("preview parse failed for %s", name)
            item.update(status="error", reason="Сбой разбора — попробуйте ещё раз.")
        out["files"].append(item)
    return JSONResponse(out)
