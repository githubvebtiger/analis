"""Исход переписки продажника и его причина — для базы причин (/sellers/reasons, блок на странице продажника) и наборов.

ИИ определяет исход по тексту (detect_outcome), человек может поправить (db.set_outcome_user) —
ручная отметка главнее. Определение идёт в фоне и занимается в БД (db.claim_outcome_running):
сервис работает в двух процессах, второй вызов за ту же переписку не платится.
"""
from __future__ import annotations

import json
import logging
import uuid
import math
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app import errors, jobs
from app.db import (INTERIM_CHANGED_SRC, LLM_STALE_MINUTES, interim_changed, OUTCOME_BACKFILL_KIND, PROCESS_OWNER, claim_outcome_running, fail_outcome, get_analysis_by_id, get_chat_transcript, get_outcome_rows,
                    get_setting, outcome_dead, outcome_has_text, owner_alive, set_setting, swap_setting, outcome_needed, outcome_no_messages, outcome_running_live,
                    release_outcome, save_outcome_ai, text_stamp, touch_outcome_running)
from app.services.chat_compare import _norm
from src.vk_parser import _name_key
from app.services.llm_analysis import (LLMCallError, LLMConfigError, _call_claude_structured, _model, _strip_leaks,
                                       answered_model, has_messages)
from app.services.llm_usage import llm_context, llm_purpose

logger = logging.getLogger("analis.outcomes")

OUTCOMES = {"bought": "Купил", "refused": "Отказался", "ghosted": "Пропал", "unclear": "Пока не ясно"}
SUCCESS, FAIL = ("bought",), ("refused", "ghosted")
REASONS_FAIL = {
    "no_money": "Нет денег сейчас",
    "no_trust": "Не верит в инсайды / считает обманом",
    "bad_past": "Плохой опыт в прошлом",
    "not_interested": "Не интересно / не нужно",
    "postpones": "Откладывает / советуется с близкими",
    "irritated": "Раздражение на оператора (давление, навязчивость)",
    "silent": "Пропал без объяснений",
    "other": "Другое",
}
REASONS_BUY = {
    "trust": "Доверие к оператору, личная история",
    "doubts_solved": "Сомнения разобраны вместе",
    "own_wish": "Сам захотел после рассказа о результате",
    "goal_need": "Попали в его цель / нужду в деньгах",
    "other": "Другое",
}
BATCH_MAX = 20   # столько исходов за раз занимаем сразу (загрузка, набор); «для всех» — по одному
BACKFILL_KEY = "outcome-backfill"   # «Определить для всех»: одна очередь на процесс


def reasons_for(outcome: str) -> Dict[str, str]:
    return REASONS_BUY if outcome in SUCCESS else REASONS_FAIL if outcome in FAIL else {}


def normalize(outcome, reason_code, reason, quote="") -> Optional[dict]:
    """Исход с причиной в допустимом виде; None — исход не из списка."""
    if outcome not in OUTCOMES:
        return None
    codes = reasons_for(outcome)
    code = reason_code if reason_code in codes else ("other" if codes else "")
    if code == "silent" and outcome != "ghosted":   # «пропал без объяснений» — только у пропавших
        code = "other"
    return {"outcome": outcome, "reason_code": code, "reason": str(reason or "").strip()[:200],
            "quote": str(quote or "").strip()[:300]}


def _j(raw) -> Optional[dict]:
    try:
        d = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def effective(row: dict) -> dict:
    """Что показывать и считать по переписке (строка db.get_outcome_rows).
    state: ok | running | error | stale (текст обновился после ИИ) | none (не определяли)
    | no_text (текста нет или ИИ уже ответил, что сообщений в нём нет).
    В очередь (needs_ai) идут none, stale и error; no_text — только после обновления текста.
    source: user | ai | ''. ai — что определил ИИ (для подсказки «как определил ИИ»)."""
    ai = _j(row.get("outcome_ai"))
    out = {"outcome": "", "reason_code": "", "reason": "", "quote": "", "source": "", "state": "none",
           "error": "", "ai": ai if ai and ai.get("outcome") in OUTCOMES else None}
    user = _j(row.get("outcome_user"))
    n = normalize(user.get("outcome"), user.get("reason_code"), user.get("reason")) if user else None
    if n:
        out.update(n, source="user", state="ok")
    elif row.get("outcome_status") == "running" and not outcome_dead(row):
        out["state"] = "running"
    elif out["ai"] and out["ai"].get("src") == text_stamp(row):
        a = out["ai"]
        out.update(normalize(a["outcome"], a.get("reason_code"), a.get("reason"), a.get("quote")), source="ai", state="ok")
    elif not outcome_has_text(row) or outcome_no_messages(row):
        out["state"] = "no_text"
    elif row.get("outcome_status") == "running":
        out.update(state="error", error=errors.OUTCOME_INTERRUPTED)
    elif row.get("outcome_status") == "error":
        out.update(state="error", error=row.get("outcome_error") or errors.AI_INTERNAL)
    elif out["ai"]:
        out["state"] = "stale"
        out["stale_interim"] = out["ai"].get("src") == INTERIM_CHANGED_SRC
    out["label"] = OUTCOMES.get(out["outcome"], "")
    out["reason_label"] = reasons_for(out["outcome"]).get(out["reason_code"], "")
    return out


def is_success(e: dict) -> bool:
    return e.get("state") == "ok" and e.get("outcome") in SUCCESS


def is_fail(e: dict) -> bool:
    return e.get("state") == "ok" and e.get("outcome") in FAIL


def needs_ai(row: dict) -> bool:
    """Исход нужно определить: текст есть, ручной отметки нет, актуального ИИ-исхода нет и не определяется.
    Правило одно — db.outcome_needed: по нему же claim_outcome_running(only_if_needed=True) решает внутри захвата."""
    return outcome_needed(row)


# ── Вызов ИИ ─────────────────────────────────────────────────────────────────

def _codes(d: Dict[str, str]) -> str:
    return "\n".join(f"  {k} — {v}" for k, v in d.items())


OUTCOME_SYSTEM = f"""\
Ты читаешь переписку продажника («Оператор») с собеседником в VK/Telegram. Оператор нативно
подводит собеседника к желанию купить инсайд. Определи, чем закончилась переписка, и верни
ответ через инструмент outcome.

outcome:
- bought — собеседник купил: оплатил или однозначно договорился об оплате;
- refused — собеседник явно отказался покупать;
- ghosted — собеседник перестал отвечать, и до покупки дело не дошло. Если последнее сообщение
  оператора осталось без ответа собеседника, пометки «ещё идёт» нет, а ни покупки, ни явного отказа
  в тексте нет — это ghosted, а не unclear;
- unclear — переписка обрывается до развязки: разговор идёт, собеседник думает, покупка ещё
  впереди. Если в начале стоит пометка «ещё идёт» и в тексте нет ни покупки, ни отказа — unclear.

reason_code — главная причина исхода.
Для bought:
{_codes(REASONS_BUY)}
Для refused и ghosted:
{_codes(REASONS_FAIL)}
  silent — только для ghosted, когда собеседник пропал без видимой причины; для refused не ставь.
Для unclear — none.

reason — одна фраза до 120 знаков обычным языком: что именно произошло, с опорой на текст.
quote — короткая дословная реплика собеседника без метки времени, по которой видна причина;
нет такой — пустая строка. Не выдумывай того, чего нет в тексте.
"""

OUTCOME_TOOL = {
    "name": "outcome",
    "description": "Исход переписки продажника и его главная причина.",
    "input_schema": {
        "type": "object",
        "properties": {
            "outcome": {"type": "string", "enum": list(OUTCOMES)},
            "reason_code": {"type": "string", "enum": sorted(set(REASONS_FAIL) | set(REASONS_BUY) | {"none"})},
            "reason": {"type": "string"},
            "quote": {"type": "string"},
        },
        "required": ["outcome", "reason_code", "reason", "quote"],
    },
}


@llm_purpose("outcome")
def detect_outcome(transcript: str, interim: bool, followup: str = "") -> dict:
    """Один запрос: исход и причина по тексту. Цитата, которой нет в тексте, снимается.
    followup — хвост НОВОЙ переписки того же клиента (п.6 плана): исход старой определялся
    по обрывшемуся экспорту, а собеседник позже писал снова — ИИ видит продолжение."""
    if not has_messages(transcript):
        raise LLMCallError(errors.OUTCOME_NO_TEXT)
    mark = "Пометка: переписка ещё идёт — выгружена до финала.\n\n" if interim else ""
    user = mark + transcript
    if followup:
        user += ("\n\n---\nЭто продолжение той же переписки: собеседник писал снова позже "
                 "(свежий экспорт загружен отдельно). Определи исход ЭТОЙ переписки с учётом "
                 "продолжения — если в нём есть покупка или отказ, исход другой.\n\n"
                 + followup[:FOLLOWUP_MAX])
    raw = _strip_leaks(_call_claude_structured(OUTCOME_SYSTEM, user, OUTCOME_TOOL, max_tokens=3000))
    out = normalize(*(raw.get(k) for k in ("outcome", "reason_code", "reason", "quote"))) if isinstance(raw, dict) else None
    if not out:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    q = _norm(out["quote"])
    # Цитата сверяется и с продолжением: причина могла проявиться в нём
    if out["quote"] and (len(q) < 8 or (f" {q} " not in f" {_norm(transcript + ' ' + followup)} ")):
        out["quote"] = ""
    return out


def run_outcome(analysis_id: int, token: str, retry: bool = True, force: bool = False, followup: str = "") -> None:
    """Определить и сохранить исход одной переписки, занятой claim_outcome_running (token — метка захвата).
    Отметка текста берётся в момент начала работы (touch), а не при захвате: переписка могла ждать в пакете.
    force — «Определить заново»: ручная отметка не отменяет вызов (ИИ-исход остаётся подсказкой).
    followup — хвост новой переписки того же клиента: исход старой переразматывается с ним (п.6 плана).
    Текст обновили, пока ИИ думал, — определяем ещё раз по новому тексту (не больше одного повтора)."""
    try:
        src = touch_outcome_running(analysis_id, token, skip_if_user=not force)
        if src is None:      # захват уже не наш (перехвачен, снят) или исход отметили вручную — не платим
            logger.info("outcome %s: claim lost or marked by hand, skip", analysis_id)
            return
        a = get_analysis_by_id(analysis_id)
        if not a:
            fail_outcome(analysis_id, errors.NOT_FOUND, token)
            return
        with llm_context(analysis_id=analysis_id, operator_id=a.get("operator_id"), stage=2):
            out = detect_outcome(get_chat_transcript(analysis_id) or "", bool(a.get("interim")), followup=followup)
        if interim_changed(analysis_id, bool(a.get("interim"))):
            src = INTERIM_CHANGED_SRC        # отметку сменили, пока ИИ думал: ниже повтор определит заново
        out.update(src=src, at=datetime.now().isoformat(timespec="seconds"), model=answered_model(_model()))
        save_outcome_ai(analysis_id, out, token)
    except (LLMConfigError, LLMCallError) as e:
        fail_outcome(analysis_id, str(e), token)
        return
    except Exception:
        logger.exception("outcome %s failed", analysis_id)
        fail_outcome(analysis_id, errors.AI_INTERNAL, token)
        return
    # Перечитываем отметку текста: захват с only_if_needed удастся, только если она уже не равна src
    # (повторная загрузка во время вызова; start_outcomes тогда пропустил переписку — она была running).
    kind = OUTCOME_BACKFILL_KIND if token.startswith(OUTCOME_BACKFILL_KIND + ":") else ""
    if retry and (token2 := claim_outcome_running(analysis_id, only_if_needed=True, kind=kind)) is not None:
        run_outcome(analysis_id, token2, retry=False, followup=followup)


def _wake_note(aid: int) -> None:
    """Конец исхода переписки (успех или ошибка) — будим вывод ИИ по её загрузке (поздний импорт — без циклов)."""
    try:
        from app.services import seller_notes
        seller_notes.wake(aid)
    except Exception:
        logger.exception("seller note wake %s failed", aid)


def _run_claimed(pairs: List[tuple]) -> None:
    for aid, token in pairs:
        try:
            run_outcome(aid, token)
        except Exception:     # одна сбойная переписка не обрывает очередь
            logger.exception("outcome %s: queue item failed", aid)
        finally:
            _wake_note(aid)


def _run_lazy(ids: List[int], kind: str = "") -> None:
    """Длинная очередь: занимаем по одной прямо перед вызовом — она не выглядит зависшей.
    Захват с only_if_needed: уже определённое соседним проходом или отмеченное вручную не оплачиваем снова.
    kind — префикс меток (очередь «для всех» — OUTCOME_BACKFILL_KIND)."""
    for aid in ids:
        try:
            token = claim_outcome_running(aid, only_if_needed=True, kind=kind)
            if token is not None:
                try:
                    run_outcome(aid, token)
                finally:
                    _wake_note(aid)
        except Exception:
            logger.exception("outcome %s: queue item failed", aid)


def _release(pairs: List[tuple]) -> None:
    """Снять захваты, задача по которым не стартовала: переписки снова «не определяли»."""
    for aid, token in pairs:
        try:
            release_outcome(aid, token)
        except Exception:
            logger.exception("outcome %s: release failed", aid)


def start_outcomes(ids: List[int]) -> int:
    """Определить исход у переписок продажника, которым он нужен (needs_ai), одной фоновой задачей
    (загрузка, набор). До BATCH_MAX штук занимаем сразу — страница сразу видит «определяется»;
    больше — по одной в очереди. → сколько переписок поставлено в очередь (0 — нечего)."""
    todo = [r["id"] for r in get_outcome_rows(list(ids)) if needs_ai(r)]
    if not todo:
        return 0
    if len(todo) > BATCH_MAX:
        return len(todo) if jobs.start(f"outcome-{uuid.uuid4().hex[:8]}", _run_lazy, todo) else 0
    pairs: List[tuple] = []
    try:
        for aid in todo:      # нужность перепроверяется в захвате: между списком и захватом мог пройти сосед
            token = claim_outcome_running(aid, only_if_needed=True)
            if token is not None:
                pairs.append((aid, token))
        if pairs and not jobs.start(f"outcome-{uuid.uuid4().hex[:8]}", _run_claimed, pairs):
            raise RuntimeError("outcome job not started")
    except Exception:
        _release(pairs)       # иначе висели бы «определяется» до LLM_STALE_MINUTES
        raise
    return len(pairs)


# Ход очереди «для всех» — в app_settings, чтобы его видел любой воркер:
# {"run", "ids", "started_at", "beat" (пульс перед каждой перепиской), "owner", "finished_at"}.
# Сколько готово, считается по самим строкам (backfill_progress), сюда пишет только поток очереди.
BACKFILL_SETTING = "outcome_backfill"


def _bf_parse(raw: Optional[str]) -> Optional[dict]:
    try:
        d = json.loads(raw or "null")
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("ids"), list) else None


def _bf_record() -> Optional[dict]:
    return _bf_parse(get_setting(BACKFILL_SETTING))


def _bf_update(run: str, tries: int = 1, **kw) -> None:
    """Дописать в запись очереди run (чужую — не трогаем). Сбой записи не обрывает очередь.
    Замена — только если запись не поменялась с чтения (swap_setting): иначе перечитываем."""
    for i in range(tries):
        try:
            raw = get_setting(BACKFILL_SETTING)
            rec = _bf_parse(raw)
            if not rec or rec.get("run") != run:
                return
            rec.update(kw)
            if swap_setting(BACKFILL_SETTING, raw, json.dumps(rec)):
                return
        except Exception:
            logger.exception("outcome backfill %s: progress write failed", run)
        if i + 1 < tries:
            time.sleep(1)


def _bf_live(rec: Optional[dict]) -> bool:
    """Очередь ещё идёт: не закончена, процесс жив, пульс свежее LLM_STALE_MINUTES."""
    if not rec or rec.get("finished_at") or owner_alive(rec.get("owner")) is False:
        return False
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (rec.get("beat") or rec.get("started_at") or "") >= stale


def _run_backfill(ids: List[int], run: str) -> None:
    try:
        for aid in ids:
            _bf_update(run, beat=datetime.now().isoformat())
            _run_lazy([aid], kind=OUTCOME_BACKFILL_KIND)
    finally:     # без конца запись «идёт» до LLM_STALE_MINUTES — пробуем записать несколько раз
        _bf_update(run, tries=3, finished_at=datetime.now().isoformat())


def start_backfill(ids: List[int]) -> str:
    """«Определить для всех» (главный админ). → "started" | "busy" | "nothing".
    busy — очередь «для всех» уже идёт: занят BACKFILL_KEY в этом процессе, жива запись хода очереди
    (между переписками у соседнего воркера захвата нет — видно по пульсу) или в БД есть живой захват
    с меткой «для всех». Автоопределения после загрузки и «заново» не мешают:
    двойную оплату одной переписки и так исключают метки захвата.
    Тексты для страницы: errors.OUTCOME_BACKFILL_BUSY / OUTCOME_BACKFILL_NOTHING."""
    prev_raw = get_setting(BACKFILL_SETTING)
    if jobs.is_running(BACKFILL_KEY) or _bf_live(_bf_parse(prev_raw)) or outcome_running_live():
        return "busy"
    todo = [r["id"] for r in get_outcome_rows(list(ids)) if needs_ai(r)]
    if not todo:
        return "nothing"
    run, now = uuid.uuid4().hex[:8], datetime.now().isoformat()
    new_raw = json.dumps({"run": run, "ids": todo, "started_at": now, "beat": now,
                          "owner": PROCESS_OWNER, "finished_at": None})
    # Запись занимаем атомарно: соседний воркер за это время мог начать свою очередь — тогда «уже идёт»
    if not swap_setting(BACKFILL_SETTING, prev_raw, new_raw):
        return "busy"
    if jobs.start(BACKFILL_KEY, _run_backfill, todo, run):
        return "started"
    swap_setting(BACKFILL_SETTING, new_raw, prev_raw) if prev_raw else _bf_update(run, finished_at=now)
    return "busy"


def backfill_progress() -> Optional[dict]:
    """Ход последней очереди «для всех» для страницы и опроса; None — её не запускали.
    state: running | done | interrupted (процесс умер или пульса нет — перезапуск сервера).
    done — исход есть (ИИ или вручную) или ИИ ответил, что сообщений нет; failed — ошибка в этом проходе;
    left — ещё не дошли. recent — последние определённые ИИ (до 3), eta_sec — оценка оставшегося времени."""
    rec = _bf_record()
    if not rec:
        return None
    ids = [i for i in rec["ids"] if isinstance(i, int)]
    started = str(rec.get("started_at") or "")
    rows = get_outcome_rows(ids) if ids else []       # удалённые за время очереди выпадают и из total
    done = failed = 0
    current, recent = None, []
    for r in rows:
        e = effective(r)
        if e["state"] == "running":
            current = r.get("client_name") or "Без имени"
        elif e["state"] in ("ok", "no_text"):
            done += 1
            at = str((e.get("ai") or {}).get("at") or "")
            if e["state"] == "ok" and e["source"] == "ai" and at >= started[:19]:
                recent.append({"at": at, "name": r.get("client_name") or "Без имени", "label": e["label"],
                               "reason": e["reason_label"], "id": r["id"],
                               "tone": "win" if e["outcome"] in SUCCESS else "lose" if e["outcome"] in FAIL else "wait"})
        elif e["state"] == "error" and (r.get("outcome_started_at") or "") >= started:
            failed += 1
    total = len(rows)
    left = max(total - done - failed, 0)
    state = "running" if _bf_live(rec) else "done" if rec.get("finished_at") else "interrupted"
    if state != "done" and not left and current is None:
        state = "done"          # всё обработано, а конец не записался (сбой записи) — не держим «идёт» / «прервалась»
    eta = None
    if state == "running" and left and done + failed >= 2:
        try:
            spent = (datetime.now() - datetime.fromisoformat(started)).total_seconds()
            eta = math.ceil(spent / (done + failed) * left)
        except ValueError:
            pass
    recent.sort(key=lambda x: x["at"], reverse=True)
    return {"state": state, "total": total, "done": done, "failed": failed, "left": left,
            "pct": round(100 * (done + failed) / total) if total else 100,
            "current": current if state == "running" else None, "recent": recent[:3], "eta_sec": eta}


def _redo_run(analysis_id: int, token: str) -> None:
    """«Определить заново»: исход, затем (успех или ошибка) будим вывод ИИ по загрузке."""
    try:
        run_outcome(analysis_id, token, force=True)
    finally:
        _wake_note(analysis_id)


def redo_outcome(analysis_id: int) -> bool:
    """«Определить заново» для одной переписки (ручная отметка остаётся главной, ИИ-исход — подсказкой).
    → False: уже определяется или переписки нет."""
    token = claim_outcome_running(analysis_id)
    if token is None:
        return False
    try:
        started = jobs.start(f"outcome-{analysis_id}-{uuid.uuid4().hex[:6]}", _redo_run,     # ключ уникален
                             analysis_id, token)
    except Exception:
        _release([(analysis_id, token)])
        raise
    if not started:
        _release([(analysis_id, token)])
    return bool(started)


# ── Переразметка при новой переписке того же клиента (п.6 плана) ─────────────

FOLLOWUP_MAX = 4000        # хвост новой переписки в контекст ИИ
RECHECK_OUTCOMES = ("unclear", "ghosted")   # «пока не ясно» и «пропал» сомнительны, если клиент писал снова


def _run_with_followup(triples: List[tuple]) -> None:
    for aid, token, followup in triples:
        try:
            run_outcome(aid, token, followup=followup)
        except Exception:
            logger.exception("outcome recheck: queue item failed", aid)
        finally:
            _wake_note(aid)


def recheck_continuations(operator_id: int, fresh: List[dict]) -> int:
    """Новые переписки продажника загружены: у СТАРЫХ переписок этого же оператора и того же
    клиента (точное имя), где исход determined ИИ (не вручную) и равен «пока не ясно»/«пропал»,
    переразметить исход с хвостом новой переписки как контекстом — «пропал» + клиент писал снова
    противоречие, «пока не ясно» после продолжения мог измениться.
    fresh — [{"analysis_id", "client_name", "transcript"}] новых записей.
    → сколько старых переписок поставлено в очередь (0 — нечего переразматывать)."""
    fresh_ids = {int(f.get("analysis_id") or 0) for f in fresh}
    # По каждому клиенту — самый длинный (свежий) хвост новой переписки
    followups: Dict[str, str] = {}
    for f in fresh:
        key = _name_key(f.get("client_name"))
        tr = (f.get("transcript") or "").strip()
        if key and len(tr) > len(followups.get(key, "")):
            followups[key] = tr[-FOLLOWUP_MAX:]
    if not followups:
        return 0
    rows = get_outcome_rows(operator_id=operator_id)
    todo: List[tuple] = []
    for r in rows:
        if int(r["id"]) in fresh_ids:
            continue
        key = _name_key(r.get("client_name"))
        if key not in followups:
            continue
        e = effective(r)
        if e["state"] != "ok" or e["source"] != "ai" or e["outcome"] not in RECHECK_OUTCOMES:
            continue                      # вручную отметил человек — не трогаем; исход другой — не сомнение
        token = claim_outcome_running(int(r["id"]))   # без only_if_needed: исход «актуальный», но сомнительный
        if token is None:
            continue                      # уже определяется или захват занят — соседский проход решит
        todo.append((int(r["id"]), token, followups[key]))
    if not todo:
        return 0
    try:
        if not jobs.start(f"outcome-recheck-{uuid.uuid4().hex[:8]}", _run_with_followup, todo):
            raise RuntimeError("recheck job not started")
    except Exception:
        _release([(aid, token) for aid, token, _ in todo])
        raise
    logger.info("outcome recheck: %s continuation pair(s) queued for operator %s", len(todo), operator_id)
    return len(todo)


# ── База причин ──────────────────────────────────────────────────────────────

def reasons_summary(rows: List[dict]) -> dict:
    """Счётчики и группы для базы причин (/sellers/reasons) и блока «Исходы и причины» продажника. rows — строки get_outcome_rows с e = effective(row)."""
    counts = {k: 0 for k in OUTCOMES} | {"pending": 0}
    fail = {k: [] for k in REASONS_FAIL}
    buy = {k: [] for k in REASONS_BUY}
    for r in rows:
        e = r["e"]
        if e["state"] == "no_text":   # без текста ИИ не определит — это не «ещё не определено»
            continue
        if e["state"] != "ok":
            counts["pending"] += 1
            continue
        counts[e["outcome"]] += 1
        if is_fail(e):
            fail[e["reason_code"] or "other"].append(r)
        elif is_success(e):
            buy[e["reason_code"] or "other"].append(r)

    def groups(d: Dict[str, list], labels: Dict[str, str]) -> List[dict]:
        total = sum(len(v) for v in d.values()) or 1
        out = [{"code": k, "label": labels[k], "rows": v, "n": len(v), "share": round(100 * len(v) / total)}
               for k, v in d.items() if v]
        return sorted(out, key=lambda g: (-g["n"], g["code"] == "other"))
    return {"counts": counts, "fail": groups(fail, REASONS_FAIL), "buy": groups(buy, REASONS_BUY),
            "fail_n": counts["refused"] + counts["ghosted"], "buy_n": counts["bought"]}
