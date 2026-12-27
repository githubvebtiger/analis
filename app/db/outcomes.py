"""Исход переписки продажника (services/outcomes.py)."""
import json
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app import errors
from app.db.chats import HAS_TEXT_SQL, text_stamp
from app.db.connection import _db
from app.db.llm_state import LLM_STALE_MINUTES
from app.db.procs import PROCESS_OWNER, owner_alive


def outcome_has_text(row: dict) -> bool:
    """Сохранён ли текст (has_text из HAS_TEXT_SQL). Нет поля — считаем, что есть: без сообщений ИИ не зовётся."""
    return bool(row.get("has_text", 1))


def outcome_dead(row: dict) -> bool:
    """'running' исхода, который никто не выполняет: процесс-владелец умер или запуск слишком старый."""
    if owner_alive(row.get("outcome_owner")) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (row.get("outcome_started_at") or "") < stale


def outcome_no_messages(row: dict) -> bool:
    """ИИ уже ответил «в тексте нет сообщений» по ЭТОМУ тексту: определять нечего, пока текст не обновят."""
    return (row.get("outcome_status") == "error" and row.get("outcome_error") == errors.OUTCOME_NO_TEXT
            and (row.get("outcome_started_at") or "") >= text_stamp(row))


def outcome_needed(row: dict) -> bool:
    """Нужно ли (платно) определять исход — ЕДИНСТВЕННОЕ место этого правила: им пользуются
    outcomes.needs_ai (списки, очередь «для всех») и claim_outcome_running(only_if_needed=True) внутри захвата.
    row — поля строки analyses (как у get_outcome_rows) и has_text.
    Не нужно: есть ручная отметка; нет текста; уже определяется живым захватом; есть исход ИИ по текущей
    отметке текста; ИИ уже ответил «в тексте нет сообщений» по этому же тексту (после новой загрузки — снова нужно)."""
    if row.get("outcome_user") or not outcome_has_text(row):
        return False
    if row.get("outcome_status") == "running" and not outcome_dead(row):
        return False
    try:
        ai = json.loads(row["outcome_ai"]) if row.get("outcome_ai") else None
    except (TypeError, ValueError):
        ai = None
    if isinstance(ai, dict) and ai.get("outcome") and ai.get("src") == text_stamp(row):
        return False
    return not outcome_no_messages(row)


OUTCOME_BACKFILL_KIND = "bf"   # префикс метки захватов очереди «Определить для всех»


def claim_outcome_running(analysis_id: int, only_if_needed: bool = False, kind: str = "") -> Optional[str]:
    """Занять определение исхода. → метка захвата (token) для touch/save/fail/release,
    или None: уже определяется (соседний воркер, повторный клик), переписки нет, или — при only_if_needed —
    исход определять не нужно (outcome_needed: соседний проход уже определил, есть ручная отметка…).
    Проверка и захват — в одной транзакции BEGIN IMMEDIATE: два прохода не оплатят одну переписку дважды.
    Перехват мёртвого захвата меняет метку — у прежнего владельца touch вернёт None.
    kind — префикс метки (OUTCOME_BACKFILL_KIND: по нему видно, что идёт очередь «для всех»)."""
    now = datetime.now().isoformat()
    token = f"{kind + ':' if kind else ''}{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(f"""
            SELECT a.created_at, a.text_updated_at, a.outcome_ai, a.outcome_user, a.outcome_status,
                   a.outcome_owner, a.outcome_started_at, a.outcome_error, {HAS_TEXT_SQL} AS has_text
            FROM analyses a LEFT JOIN chats c ON a.chat_id = c.id
            WHERE a.id = ?""", (int(analysis_id),)).fetchone()
        if not row:
            return None
        d = dict(row)
        if d.get("outcome_status") == "running" and not outcome_dead(d):
            return None
        if only_if_needed and not outcome_needed(d):
            return None
        conn.execute("UPDATE analyses SET outcome_status = 'running', outcome_error = NULL, outcome_owner = ?, "
                     "outcome_started_at = ?, outcome_claim = ? WHERE id = ?",
                     (PROCESS_OWNER, now, token, int(analysis_id)))
        return token


def touch_outcome_running(analysis_id: int, token: str, skip_if_user: bool = True) -> Optional[str]:
    """Начало работы по захвату (прямо перед чтением текста и вызовом ИИ). → отметка текста, по которой
    определяем, или None: захват уже не наш (перехвачен, снят) или появилась ручная отметка (тогда захват
    снимаем; skip_if_user=False — «Определить заново»: ручная отметка вызову не мешает).
    Время захвата обновляется (пульс): хвост пакетной очереди не «устаревает» и не перехватывается соседом."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT created_at, text_updated_at, outcome_user, outcome_status, outcome_claim "
                           "FROM analyses WHERE id = ?", (int(analysis_id),)).fetchone()
        if not row or row["outcome_status"] != "running" or not token or row["outcome_claim"] != token:
            return None
        if skip_if_user and row["outcome_user"] is not None:     # человек уже отметил исход, пока переписка ждала в очереди
            conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_owner = NULL, outcome_claim = NULL "
                         "WHERE id = ?", (int(analysis_id),))
            return None
        conn.execute("UPDATE analyses SET outcome_started_at = ? WHERE id = ?",
                     (datetime.now().isoformat(), int(analysis_id)))
        return text_stamp(dict(row))


def save_outcome_ai(analysis_id: int, data: dict, token: Optional[str] = None) -> None:
    """Результат ИИ пишется всегда (он оплачен); статус снимается, только если захват наш (или token не дан)."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_ai = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False), int(analysis_id)))
        conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_error = NULL, outcome_owner = NULL, "
                     "outcome_claim = NULL WHERE id = ? AND (? IS NULL OR outcome_claim = ?)",
                     (int(analysis_id), token, token))


def fail_outcome(analysis_id: int, error: str, token: Optional[str] = None) -> None:
    """Ошибка определения. С token — только если захват ещё наш (иначе затёрли бы чужой идущий захват)."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_status = 'error', outcome_error = ?, outcome_owner = NULL, "
                     "outcome_claim = NULL WHERE id = ? AND (? IS NULL OR outcome_claim = ?)",
                     (error, int(analysis_id), token, token))


def release_outcome(analysis_id: int, token: str) -> None:
    """Снять свой захват без результата (задача не стартовала): переписка снова «не определяли»."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_error = NULL, outcome_owner = NULL, "
                     "outcome_claim = NULL WHERE id = ? AND outcome_status = 'running' AND outcome_claim = ?",
                     (int(analysis_id), token))


def outcome_running_live(kind: str = OUTCOME_BACKFILL_KIND) -> bool:
    """Идёт ли где-то (в любом воркере) определение исхода вида kind (по умолчанию — очередь «для всех»):
    живой 'running' с меткой этого вида за последние LLM_STALE_MINUTES."""
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    with _db() as conn:
        rows = conn.execute("SELECT outcome_owner, outcome_started_at FROM analyses "
                            "WHERE outcome_status = 'running' AND outcome_claim LIKE ? AND outcome_started_at >= ?",
                            (f"{kind}:%", stale)).fetchall()
    return any(not outcome_dead(dict(r)) for r in rows)


def set_outcome_user(analysis_id: int, data: Optional[dict], user_id: Optional[int]) -> None:
    """Ручная отметка исхода — главнее ИИ; None — вернуть «как определил ИИ»."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_user = ?, outcome_user_by = ?, outcome_user_at = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False) if data else None, user_id if data else None,
                      datetime.now().isoformat() if data else None, int(analysis_id)))


def get_outcome_rows(analysis_ids: Optional[List[int]] = None, uploaded_by: Optional[int] = None,
                     operator_id: Optional[int] = None, since: Optional[str] = None) -> List[Dict]:
    """Переписки ПРОДАЖНИКА с полями исхода — для базы причин и наборов; без тяжёлых колонок.
    has_text — сохранён ли текст. Новые первыми."""
    sql = f"""
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.created_at,
               a.text_updated_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim, COALESCE(a.stage, 2) AS stage,
               a.outcome_ai, a.outcome_user, a.outcome_user_by, a.outcome_user_at, a.outcome_status,
               a.outcome_owner, a.outcome_started_at, a.outcome_error,
               {HAS_TEXT_SQL} AS has_text
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE COALESCE(a.stage, 2) = 2"""
    args: list = []
    if analysis_ids is not None:
        ids = [int(i) for i in analysis_ids]
        if not ids:
            return []
        sql += f" AND a.id IN ({','.join('?' * len(ids))})"
        args += ids
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(operator_id)
    if since:
        sql += " AND a.created_at >= ?"
        args.append(since)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]
