"""
Фоновые задачи ИИ: разбор переписки, сводка группы, «ИИ-отчёт», ответ на вопрос.

Запускаются через app.jobs (поток на задачу); захват 'running' в БД — claim_* из app.db.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from contextlib import contextmanager
from typing import Optional

from app import errors, jobs
from app.db import (
    claim_group_running, claim_llm_running, get_analysis_by_id, get_chat_transcript,
    get_group_summary, get_llm_qualitative, list_group_qa, list_scripts, llm_has_result, llm_running_stale,
    LLM_STALE_MINUTES, owner_alive, release_llm_running,
    save_group_qa_answer, save_group_status, save_group_summary, save_llm_qualitative, save_llm_status,
    touch_group_running, touch_llm_running,
)
from app.groups import scope_rows
from app.services.group_view import drop_copied_better, drop_unverified_examples, no_dash_in_better
from app.services.llm_analysis import (
    LLMCallError, LLMConfigError, analyze_single, answer_group_question, answered_model, qual_md_from_llm, summarize_group,
)
from app.services.llm_usage import llm_context
from src.script_match import script_usage

logger = logging.getLogger("analis")


def _chat_script(stage: int, transcript: Optional[str]) -> Optional[dict]:
    """Сколько скрипта оператор шлёт дословно. Этап 1: скрипты набивщика из репо + DB;
    этап 2: скрипты продажника из DB. Пусто, если скриптов нет."""
    if not transcript:
        return None
    if int(stage or 2) == 1:
        from src.nabiv_scripts import nabiv_scripts
        scripts = [x["text"] for x in nabiv_scripts()] + [x["text"] for x in list_scripts(1)]
    else:
        scripts = [x["text"] for x in list_scripts(2)]
    return script_usage(transcript, scripts) if scripts else None


_UNSET = object()


def _llm_from_row(a: Optional[dict]) -> Optional[dict]:
    """Разбор ИИ из уже загруженной строки analyses (a.* содержит llm_qualitative_json) — без запроса в БД."""
    raw = (a or {}).get("llm_qualitative_json")
    if not raw:
        return None
    try:
        q = json.loads(raw)
    except Exception:
        return None
    return q if isinstance(q, dict) else None


def _chat_volume(aid) -> Optional[tuple]:
    """Символы оператора/собеседника из метрик блока 2 — для балла balance в разборе ИИ."""
    # Подсказка необязательна: любой сбой — просто без неё, не роняем разбор/сводку
    try:
        a = get_analysis_by_id(int(aid)) if aid else None
        res = json.loads((a or {}).get("full_analysis_json") or "{}").get("results") or []
        if len(res) != 1:
            return None
        m = res[0].get("metrics") or {}
        if m.get("chars_operator") is None or m.get("chars_client") is None:
            return None
        return int(m["chars_operator"]), int(m["chars_client"])
    except Exception:
        return None


def _is_interim(aid) -> bool:
    """Отмечена ли переписка промежуточной (ещё не доведена до финала) — подсказка для разбора."""
    try:
        return bool((get_analysis_by_id(int(aid)) or {}).get("interim")) if aid else False
    except Exception:
        return False


def _interim_kw(aid) -> dict:
    """Аргумент interim для analyze_single — только когда переписка промежуточная."""
    return {"interim": True} if _is_interim(aid) else {}


def _run_analyze_single(aid: int, transcript: str, client_name: str, model: str, stage: int):
    with llm_context(analysis_id=aid):  # учёт расходов: какая переписка
        md, data = analyze_single(transcript, client_name or "Собеседник", stage, volume=_chat_volume(aid),
                                  script=_chat_script(stage, transcript), **_interim_kw(aid))
    # Набивщик не договорился об обмене информацией / друзьях — цель не достигнута: отклонить
    if int(stage or 2) == 1 and data.get("goal_reached") is False:
        data["rejected"] = True
        data["overall_note"] = (str(data.get("overall_note") or "") +
                                " Цель не достигнута (нет договорённости об обмене информацией / друзьях) — "
                                "переписку отклонить.").strip()
    _save_chat_analysis(aid, md, answered_model(model), data)


def _recurring_error_penalty(aid: int, data: dict) -> None:
    """Штраф за неисправленную ошибку из прошлой загрузки того же оператора: если тот же
    промах/возражение повторяется в текущей, срезать балл reactions и пометить в score_notes."""
    try:
        import json
        from app.db.connection import get_conn
        con = get_conn()
        row = con.execute(
            "SELECT a.operator_id, a.stage FROM analyses a JOIN chats c ON c.id = a.chat_id WHERE a.id = ?",
            (aid,)).fetchone()
        if not row:
            con.close()
            return
        op_id, stage = row[0], row[1]
        prev = con.execute(
            "SELECT llm_qualitative_json, full_analysis_json FROM analyses "
            "WHERE operator_id = ? AND stage = ? AND id <> ? "
            "AND (llm_qualitative_json IS NOT NULL OR full_analysis_json IS NOT NULL) "
            "ORDER BY created_at DESC LIMIT 1", (op_id, stage, aid)).fetchone()
        con.close()
        prev_data = None
        if prev:
            for j in prev:
                if j:
                    try:
                        prev_data = json.loads(j)
                        break
                    except Exception:
                        pass
        if not prev_data:
            return

        def _missed(d):
            out = set()
            for s in (d.get("missed_signals") or []):
                t = str(s.get("text") or s.get("title") or "") if isinstance(s, dict) else str(s)
                t = t.lower().strip()
                if t:
                    out.add(t)
            return out

        prev_m = _missed(prev_data)
        hit = False
        for s in (data.get("missed_signals") or []):
            t = str(s.get("text") or s.get("title") or "") if isinstance(s, dict) else str(s)
            t = t.lower().strip()
            if t and t in prev_m:
                hit = True
                break
        if not hit:
            return
        sc = data.get("scores") or {}
        if isinstance(sc.get("reactions"), (int, float)):
            sc["reactions"] = max(0, float(sc["reactions"]) - 1)
        notes = data.setdefault("score_notes", {})
        notes["reactions"] = (str(notes.get("reactions") or "") +
                              "Ошибка из прошлой загрузки не исправлена — балл срезан.").strip()
        vals = [v for v in sc.values() if isinstance(v, (int, float))]
        if vals:
            data["overall"] = round(sum(vals) / len(vals), 1)
    except Exception:
        logger.exception("recurring error penalty %s failed", aid)


def _save_chat_analysis(aid: int, md: str, model: str, data: dict) -> None:
    """Сохранить готовый разбор переписки и поставить её разметку для базы продажника.
    Через эту функцию идут ВСЕ сохранения разбора одной переписки (_run_analyze_single, _make_chat_md)."""
    _recurring_error_penalty(aid, data)
    save_llm_qualitative(aid, md, model, data=data)
    try:
        from app.services import seller_tags     # поздний импорт: seller_tags сам зовёт ai_jobs-соседей
        seller_tags.after_analysis(aid)
    except Exception:
        logger.exception("seller tags after analysis %s failed", aid)


def _wake_note(aid: int) -> None:
    """Конец разбора переписки (успех или ошибка) — будим вывод ИИ по её загрузке (поздний импорт — без циклов)."""
    try:
        from app.services import seller_notes
        seller_notes.wake(aid)
    except Exception:
        logger.exception("seller note wake %s failed", aid)


def _gen_single_worker(aid: int, transcript: str, client_name: str, model: str, stage: int = 2):
    try:
        try:
            with _llm_pulse(lambda: [aid]):   # разбор с повторами может идти дольше 30 минут
                _run_analyze_single(aid, transcript, client_name, model, stage)
        except (LLMConfigError, LLMCallError) as e:
            save_llm_status(aid, "error", str(e))
        except Exception:
            logger.exception("qualitative generation failed")
            save_llm_status(aid, "error", errors.AI_INTERNAL)
    finally:
        _wake_note(aid)


def _gen_single_then_group(aid: int, transcript: str, client_name: str, model: str, stage: int,
                           op_id: Optional[int], scope: str):
    """«Пересоздать» у одной переписки: новый разбор, затем — пересборка сводки группы,
    чтобы на экране не оставалась сводка по старым разборам."""
    _gen_single_worker(aid, transcript, client_name, model, stage)
    try:
        _auto_refresh_summary(aid, op_id, stage, scope, model)
    except Exception:
        logger.exception("auto summary refresh failed")


def _auto_refresh_summary(aid: int, op_id: Optional[int], stage: int, scope: str, model: str) -> bool:
    """Пересобрать сводку после нового разбора переписки aid → True, если запустили.

    Только если сводка уже есть (первую собирает загрузка или кнопка) и после неё
    появились новые разборы. Пока в группе пересоздаются другие переписки — ждём: сводку
    соберёт та, что закончит последней (иначе за серию кликов — несколько платных сводок).
    Соседние переписки без готового разбора сами не разбираем — сводка из готовых."""
    if not op_id:
        return False
    gs = get_group_summary(op_id, stage, scope) or {}
    if not gs.get("content_md"):
        return False
    rows = _scope_rows(op_id, stage, scope)
    if len(rows) < 2 or aid not in {a.get("id") for a in rows}:
        return False
    llms = {a.get("id"): (_llm_from_row(a) or {}) for a in rows}
    if any(q.get("status") == "running" and not llm_running_stale(q) for rid, q in llms.items() if rid != aid):
        return False
    # Сводка уже новее всех разборов (свой разбор упал, а сосед, которого ждали, — тоже) — не пересобираем
    at = gs.get("created_at") if gs.get("status") == "done" else None
    if at and not any((q.get("created_at") or "") > at for q in llms.values() if llm_has_result(q)):
        return False
    if jobs.is_running(f"group-{op_id}-{stage}-{scope}") or jobs.is_running(f"report-{op_id}-{stage}-{scope}"):
        return False
    if not claim_group_running(op_id, stage, scope):
        return False
    _gen_group_worker(op_id, rows, model, stage, scope, analyze_missing=False)
    return True


def _cached_md(rid, name: str, stage: int, llm=_UNSET) -> str:
    """Готовый разбор из кэша. У продажника разбор без фаз — устаревший: сводка по фазам
    из него не соберётся, его делаем заново."""
    if llm is _UNSET:
        llm = get_llm_qualitative(rid)
    if not _summary_usable(llm, stage):
        return ""
    return qual_md_from_llm(llm, name)


def _summary_usable(llm: Optional[dict], stage: int) -> bool:
    """Годится ли готовый разбор в сводку как есть (тот же отбор — для плашки «Сводка устарела»)."""
    return not (int(stage or 2) == 2 and not ((llm or {}).get("data") or {}).get("phases"))


def _summary_ready(llm: Optional[dict], stage: int) -> bool:
    """Разбор есть и годится в сводку — заново его делать не нужно."""
    return llm_has_result(llm) and _summary_usable(llm, stage)


HEARTBEAT_EVERY = 60  # секунд: пульс своих 'running' (статус старше 30 мин без пульса — «прервалась»)


@contextmanager
def _llm_pulse(ids_fn, group: Optional[tuple] = None):
    """Фоновый пульс на время работы: свежий status_at у своих 'running' (ids_fn() → id переписок)
    и у сводки group=(оператор, этап, scope). Один вызов API с повторами может идти дольше
    получаса — без пульса статус сочли бы зависшим и повторный клик запустил бы второй платный разбор."""
    stop = threading.Event()

    def run():
        while not stop.wait(HEARTBEAT_EVERY):
            try:
                ids = ids_fn()
                if ids:
                    touch_llm_running(ids)
                if group:
                    touch_group_running(*group)
            except Exception:
                logger.exception("heartbeat failed")

    threading.Thread(target=run, daemon=True, name="analis-pulse").start()
    try:
        yield
    finally:
        stop.set()


def _collect_items(op_id: int, rows: list, model: str, stage: int, scope: str, force: bool = False,
                   own: Optional[set] = None, group_owned: bool = False) -> list:
    """Разборы переписок для сводки: готовый из кэша или новый — общий цикл сводки и «ИИ-отчёта».

    force — делать заново даже готовые. own — id, уже захваченные вызывающим ('running' в БД);
    None — захватываем сами (claim_llm_running). Переписку, которую разбирают в другом месте
    (кнопка, соседний воркер gunicorn), не трогаем — берём её прошлый разбор, если он годится.
    Ошибка разбора одной переписки сводку не роняет: у неё статус ошибки, в сводку — прошлый разбор.
    """
    pending = set(own or ())   # свои 'running', до которых очередь ещё не дошла или идёт разбор
    lock = threading.Lock()

    def pending_ids():
        with lock:
            return sorted(pending)

    def done_with(rid):
        with lock:
            pending.discard(rid)

    items = []
    with _llm_pulse(pending_ids, (op_id, stage, scope) if group_owned else None):
        for a in rows:
            rid = a.get("id")
            name = a.get("client_name") or "Собеседник"
            md = "" if force else _cached_md(rid, name, stage)
            if md and rid in pending:
                # Захватили, а разбор уже готов (сделал кто-то другой) — снимаем свой 'running'
                release_llm_running(rid)
                done_with(rid)
            if not md:
                mine = (rid in own) if own is not None else claim_llm_running(rid)
                if mine:
                    with lock:
                        pending.add(rid)
                md = _make_chat_md(rid, name, a.get("stage") or stage, model) if mine else ""
                done_with(rid)
                if not md:
                    md = _cached_md(rid, name, stage)
            if md:
                # Промежуточная (финала ещё не было) — в сводку идёт с пометкой: ИИ разбирает то, что уже есть
                items.append({"client_name": name, "analysis_md": md, "rid": rid,
                              "interim": bool(a.get("interim"))})
    return items


def _make_chat_md(rid: int, name: str, stage: int, model: str) -> str:
    """Новый разбор захваченной переписки → md ('' при ошибке; статус ошибки — в БД, прошлый разбор цел)."""
    try:
        try:
            transcript = get_chat_transcript(rid)
            if not transcript:
                save_llm_status(rid, "error", "Текст этой переписки не сохранён — загрузите её файл заново.")
                return ""
            with llm_context(analysis_id=rid):
                md, data = analyze_single(transcript, name, stage, volume=_chat_volume(rid),
                                          script=_chat_script(stage, transcript), **_interim_kw(rid))
            _save_chat_analysis(rid, md, answered_model(model), data)
            return md
        except (LLMConfigError, LLMCallError) as e:
            save_llm_status(rid, "error", str(e))
        except Exception:
            logger.exception("single разбор failed")
            save_llm_status(rid, "error", errors.AI_INTERNAL)
        return ""
    finally:
        _wake_note(rid)


def _finalize_and_save_summary(op_id: int, stage: int, scope: str, items: list, rows: list, model: str) -> None:
    """Сводка по готовым разборам → проверка → сохранение (общий путь кнопки «Сводка» и «ИИ-отчёта»).
    Ошибки API пробрасываются — статус ошибки ставит вызывающий."""
    # Сводка с повторами может идти дольше 30 минут — пульс своего 'running' сводки
    with llm_context(operator_id=op_id), _llm_pulse(list, (op_id, stage, scope)):
        summary_md = summarize_group(items, stage)
        model = answered_model(model)   # подписываем той моделью, которая ответила
    # Примеры к советам — только с настоящими цитатами из этих переписок
    summary_md, dropped = drop_unverified_examples(no_dash_in_better(summary_md),
                                                   [get_chat_transcript(a.get("id")) for a in rows])
    if dropped:
        logger.info("group summary %s/%s/%s: dropped %d examples without real quotes", op_id, stage, scope, dropped)
    # Сводка продажника: «лучше» по возражению без довода (у набивщика отклик + его ответ — норма)
    copied = 0
    if int(stage or 2) != 1:
        summary_md, copied = drop_copied_better(summary_md)
    if copied:
        logger.info("group summary %s/%s/%s: removed %d «лучше» copying the operator", op_id, stage, scope, copied)
    if not scope_rows(scope):
        # Пока собирали сводку, загрузку удалили — не создаём сводку для несуществующей группы
        logger.info("group summary %s/%s/%s: upload is gone, summary dropped", op_id, stage, scope)
        return
    save_group_summary(op_id, stage, scope, summary_md, model, len(items))


def _gen_group_worker(op_id: int, rows: list, model: str, stage: int = 2, scope: str = "all",
                      analyze_missing: bool = True):
    """Сводка группы. Статус сводки 'running' уже захвачен вызывающим (кнопка, массовая перегенерация).
    analyze_missing=False — переписки без готового разбора не разбираем (авто-пересборка: только готовые)."""
    try:
        items = _collect_items(op_id, rows, model, stage, scope, own=None if analyze_missing else set(),
                               group_owned=True)
        if len(items) < 2:
            save_group_status(op_id, stage, scope, "error", "Для сводки нужно хотя бы две переписки с сохранённым текстом.")
            return
        _finalize_and_save_summary(op_id, stage, scope, items, rows, model)
    except (LLMConfigError, LLMCallError) as e:
        save_group_status(op_id, stage, scope, "error", str(e))
    except Exception:
        logger.exception("group summary generation failed")
        save_group_status(op_id, stage, scope, "error", errors.AI_SUMMARY_INTERNAL)


def _scope_rows(op_id: int, stage: int, scope: str) -> list:
    """Актуальные строки группы из БД: переписки загрузки из scope 'u<id>.<batch_id>' (app/groups.py)."""
    return [a for a in scope_rows(scope)
            if a.get("operator_id") == op_id and int(a.get("stage") or 2) == int(stage or 2)]


GROUP_WAIT_SECONDS = 30 * 60   # дольше чужая сборка сводки считается зависшей (db.LLM_STALE_MINUTES)
GROUP_POLL_SECONDS = 10
_sleep = time.sleep               # тесты подменяют


def _wait_group_free(op_id: int, stage: int, scope: str) -> bool:
    """Ждать, пока сводку группы соберёт другой процесс. → True, когда она свободна (False — не дождались)."""
    deadline = time.monotonic() + GROUP_WAIT_SECONDS
    while True:
        gs = get_group_summary(op_id, stage, scope) or {}
        stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
        if (gs.get("status") != "running" or owner_alive(gs.get("owner")) is False
                or (gs.get("created_at") or "") < stale):   # зависшую отметку claim_group_running перехватит
            return True
        if time.monotonic() >= deadline:
            return False
        _sleep(GROUP_POLL_SECONDS)


def _summary_covers(op_id: int, stage: int, scope: str, items: list) -> bool:
    """Готовая сводка уже собрана из этих разборов: их столько же и она новее каждого."""
    gs = get_group_summary(op_id, stage, scope) or {}
    if gs.get("status") != "done" or gs.get("n") != len(items) or not gs.get("created_at"):
        return False
    stamps = [(get_llm_qualitative(it["rid"]) or {}).get("created_at") or "" for it in items]
    return all(ts and ts <= gs["created_at"] for ts in stamps)


def _gen_report_worker(op_id: int, rows: list, model: str, force: bool = False, stage: int = 2, scope: str = "all",
                       own: Optional[set] = None, group_owned: Optional[bool] = None):
    """«ИИ-отчёт»: разборы + сводка. own/group_owned — что уже захватил обработчик запроса
    (см. _gen_report_once); на следующих кругах захватываем сами."""
    # Пока шёл разбор, могли дозагрузить переписки: повторный запуск этой же
    # задачи пропускается (jobs.start), поэтому подбираем новые строки сами
    done = set()
    for _ in range(5):
        _gen_report_once(op_id, rows, model, force, stage, scope, own, group_owned)
        done |= {a.get("id") for a in rows}
        fresh = _scope_rows(op_id, stage, scope)
        if not fresh or {a.get("id") for a in fresh} <= done:
            return
        rows, force, own, group_owned = fresh, False, None, None


def _gen_report_once(op_id: int, rows: list, model: str, force: bool, stage: int, scope: str,
                     own: Optional[set] = None, group_owned: Optional[bool] = None):
    """Один круг отчёта. own — переписки, захваченные обработчиком (None — захватываем сами);
    group_owned: True — сводка захвачена, False — её собирает кто-то другой, None — захватить перед сборкой."""
    try:
        items = _collect_items(op_id, rows, model, stage, scope, force, own, bool(group_owned))
        if len(rows) < 2:
            if group_owned:
                # Сводку захватили, а переписок стало меньше двух (удалили) — не висеть в 'running'
                save_group_status(op_id, stage, scope, "error", "Для сводки нужно хотя бы две переписки.")
            return
        if group_owned is None:
            group_owned = claim_group_running(op_id, stage, scope)
        if not group_owned and (own or own is None):
            # Сводку в это время собирает другой процесс (дозагрузка во время сборки) — он мог взять её
            # без только что сделанных здесь разборов. Дождаться его и, если они не учтены, собрать заново.
            if _wait_group_free(op_id, stage, scope):
                fresh = _scope_rows(op_id, stage, scope) or rows
                # Пока ждали, добавили ещё переписки — их разберёт и сводку соберёт следующий круг воркера,
                # иначе сводка была бы оплачена дважды (без них сейчас и с ними сразу после)
                if not {a.get("id") for a in fresh} - {a.get("id") for a in rows}:
                    items = _collect_items(op_id, fresh, model, stage, scope, False, set(), False)
                    if len(fresh) >= 2 and len(items) >= 2 and not _summary_covers(op_id, stage, scope, items):
                        rows = fresh
                        group_owned = claim_group_running(op_id, stage, scope)
        if not group_owned:
            return
        if len(items) < 2:
            save_group_status(op_id, stage, scope, "error", "Не хватило готовых разборов переписок — сначала повторите разборы с ошибкой.")
            return
        try:
            _finalize_and_save_summary(op_id, stage, scope, items, rows, model)
        except (LLMConfigError, LLMCallError) as e:
            save_group_status(op_id, stage, scope, "error", str(e))
        except Exception:
            logger.exception("group summary failed")
            save_group_status(op_id, stage, scope, "error", errors.AI_SUMMARY_INTERNAL)
    except Exception:
        logger.exception("report AI worker failed")
        if group_owned:
            try:
                save_group_status(op_id, stage, scope, "error", errors.AI_SUMMARY_INTERNAL)
            except Exception:
                logger.exception("failed to persist group error")


def _qa_worker(qid: int, op_id: int, stage: int, scope: str, rows: list, question: str):
    try:
        gs = get_group_summary(op_id, stage, scope) or {}
        chats = []
        for a in rows:
            name = a.get("client_name") or "Собеседник"
            if a.get("interim"):
                # Ещё не доведена до финала — ИИ должен это знать, отвечая по группе
                name += " (промежуточная: переписка ещё идёт)"
            chats.append({
                "name": name,
                "report_md": qual_md_from_llm(get_llm_qualitative(a.get("id")), name),
                "transcript": get_chat_transcript(a.get("id")) or "",
            })
        history = [{"question": q["question"], "answer_md": q["answer_md"]}
                   for q in list_group_qa(op_id, stage, scope) if q["status"] == "done" and q["id"] != qid]
        with llm_context(operator_id=op_id):  # учёт расходов: чей вопрос
            answer = answer_group_question(question, gs.get("content_md") or "", chats, history)
        save_group_qa_answer(qid, answer_md=answer)
    except (LLMConfigError, LLMCallError) as e:
        save_group_qa_answer(qid, error=str(e))
    except Exception:
        logger.exception("group QA failed")
        save_group_qa_answer(qid, error=errors.AI_QA_INTERNAL)
