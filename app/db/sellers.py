"""База продажника: разметка, ручные правки, выводы ИИ по продажнику и команде (services/seller_*.py, team_notes.py)."""
import json
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.db.chats import HAS_TEXT_SQL, text_stamp
from app.db.connection import _db
from app.db.llm_state import LLM_STALE_MINUTES
from app.db.procs import PROCESS_OWNER, owner_alive


def _seller_dead(owner: Optional[str], pulse_at: Optional[str]) -> bool:
    """'running', который никто не ведёт: процесс-владелец умер или пульса нет дольше LLM_STALE_MINUTES."""
    if owner_alive(owner) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (pulse_at or "") < stale


def claim_seller_tag(analysis_id: int) -> Optional[str]:
    """Занять разметку переписки → метка захвата или None (уже идёт живая разметка).
    Мёртвый захват перехватывается с новой меткой: у прежнего владельца touch вернёт None."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM seller_tags WHERE analysis_id = ?",
                           (int(analysis_id),)).fetchone()
        if row and row["status"] in ("running", "queued") and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        conn.execute("""INSERT INTO seller_tags (analysis_id, status, owner, claim, pulse_at, started_at, error, tries)
                        VALUES (?, 'queued', ?, ?, ?, ?, NULL, 0)
                        ON CONFLICT(analysis_id) DO UPDATE SET status = 'queued', owner = excluded.owner,
                          claim = excluded.claim, pulse_at = excluded.pulse_at, started_at = excluded.started_at,
                          error = NULL, tries = 0""",
                     (int(analysis_id), PROCESS_OWNER, token, now, now))
        return token


def touch_seller_tag(analysis_id: int, token: str) -> Optional[str]:
    """Пульс и переход queued → running. → отметка текста (text_stamp) или None: захват не наш."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT t.status, t.claim, a.created_at, a.text_updated_at FROM seller_tags t "
                           "JOIN analyses a ON a.id = t.analysis_id WHERE t.analysis_id = ?",
                           (int(analysis_id),)).fetchone()
        if not row or row["status"] not in ("queued", "running") or not token or row["claim"] != token:
            return None
        conn.execute("UPDATE seller_tags SET status = 'running', pulse_at = ?, tries = tries + 1 WHERE analysis_id = ?",
                     (datetime.now().isoformat(), int(analysis_id)))
        return text_stamp(dict(row))


def pulse_seller_tag(analysis_id: int, token: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET pulse_at = ? WHERE analysis_id = ? AND claim = ?",
                     (datetime.now().isoformat(), int(analysis_id), token))


def save_seller_tag(analysis_id: int, token: Optional[str], data: dict) -> None:
    """Результат разметки (оплачен — пишем всегда). data: src, result, raw, phases, model.
    Статус снимается, только если захват наш (или token не дан)."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("""INSERT INTO seller_tags (analysis_id, status, src, phases_json, result_json, raw_json, model,
                          error, finished_at) VALUES (?, 'done', ?, ?, ?, ?, ?, NULL, ?)
                        ON CONFLICT(analysis_id) DO UPDATE SET src = excluded.src, phases_json = excluded.phases_json,
                          result_json = excluded.result_json, raw_json = excluded.raw_json, model = excluded.model,
                          finished_at = excluded.finished_at""",
                     (int(analysis_id), data.get("src"), json.dumps(data.get("phases"), ensure_ascii=False),
                      json.dumps(data.get("result"), ensure_ascii=False), json.dumps(data.get("raw"), ensure_ascii=False),
                      data.get("model"), now))
        conn.execute("UPDATE seller_tags SET status = 'done', error = NULL, owner = NULL, claim = NULL "
                     "WHERE analysis_id = ? AND (? IS NULL OR claim = ?)", (int(analysis_id), token, token))


def fail_seller_tag(analysis_id: int, error: str, token: Optional[str]) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET status = 'error', error = ?, owner = NULL, claim = NULL, finished_at = ? "
                     "WHERE analysis_id = ? AND (? IS NULL OR claim = ?)",
                     (error, datetime.now().isoformat(), int(analysis_id), token, token))


def release_seller_tag(analysis_id: int, token: str) -> None:
    """Снять свой захват без результата (задача не стартовала, лимит): прежний результат, если был, остаётся."""
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET status = CASE WHEN result_json IS NULL THEN NULL ELSE 'done' END, "
                     "owner = NULL, claim = NULL WHERE analysis_id = ? AND claim = ?", (int(analysis_id), token))


def get_seller_tags(analysis_ids: List[int]) -> Dict[int, Dict]:
    ids = [int(i) for i in analysis_ids]
    if not ids:
        return {}
    with _db() as conn:
        rows = conn.execute(f"SELECT * FROM seller_tags WHERE analysis_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        d["dead"] = d.get("status") in ("queued", "running") and _seller_dead(d.get("owner"), d.get("pulse_at"))
        out[d["analysis_id"]] = d
    return out


def set_seller_override(analysis_id: int, code: str, state: Optional[str], user_id: Optional[int]) -> None:
    """Ручная отметка пункта (yes|no|na) — главнее ИИ и кода; None — снять."""
    with _db() as conn:
        if state is None:
            conn.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ? AND code = ?", (int(analysis_id), code))
        else:
            conn.execute("""INSERT INTO seller_tag_overrides (analysis_id, code, state, user_id, at) VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(analysis_id, code) DO UPDATE SET state = excluded.state,
                              user_id = excluded.user_id, at = excluded.at""",
                         (int(analysis_id), code, state, user_id, datetime.now().isoformat()))


def get_seller_overrides(analysis_ids: List[int]) -> Dict[int, Dict[str, str]]:
    ids = [int(i) for i in analysis_ids]
    if not ids:
        return {}
    with _db() as conn:
        rows = conn.execute(f"SELECT analysis_id, code, state FROM seller_tag_overrides "
                            f"WHERE analysis_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    out: Dict[int, Dict[str, str]] = {}
    for r in rows:
        out.setdefault(r["analysis_id"], {})[r["code"]] = r["state"]
    return out


def claim_seller_note(operator_id: int, batch_id: str, only_if_absent: bool = False) -> Optional[str]:
    """Занять запись вывода по загрузке → метка или None.
    None: пишется живым процессом; при only_if_absent — ещё и когда вывод уже есть (done / error).
    Мёртвая запись running (рестарт во время записи) считается отсутствующей и захватывается заново.
    Проверка и захват — в одной транзакции BEGIN IMMEDIATE: два процесса не напишут вывод дважды."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM seller_base_notes WHERE operator_id = ? AND batch_id = ?",
                           (int(operator_id), batch_id)).fetchone()
        if row and row["status"] == "running" and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        if row and only_if_absent and row["status"] in ("done", "error"):
            return None
        conn.execute("""INSERT INTO seller_base_notes (operator_id, batch_id, status, owner, claim, pulse_at, error)
                        VALUES (?, ?, 'running', ?, ?, ?, NULL)
                        ON CONFLICT(operator_id, batch_id) DO UPDATE SET status = 'running', owner = excluded.owner,
                          claim = excluded.claim, pulse_at = excluded.pulse_at, error = NULL""",
                     (int(operator_id), batch_id, PROCESS_OWNER, token, now))
        return token


def save_seller_note(operator_id: int, batch_id: str, token: str, src: str, prev_batch_id: Optional[str],
                     result: dict, model: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_base_notes SET status = 'done', src = ?, prev_batch_id = ?, result_json = ?, model = ?, "
                     "error = NULL, owner = NULL, claim = NULL, created_at = ? "
                     "WHERE operator_id = ? AND batch_id = ? AND claim = ?",
                     (src, prev_batch_id, json.dumps(result, ensure_ascii=False), model, datetime.now().isoformat(),
                      int(operator_id), batch_id, token))


def fail_seller_note(operator_id: int, batch_id: str, token: str, error: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_base_notes SET status = 'error', error = ?, owner = NULL, claim = NULL "
                     "WHERE operator_id = ? AND batch_id = ? AND claim = ?", (error, int(operator_id), batch_id, token))


def get_seller_notes(operator_id: int) -> Dict[str, Dict]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM seller_base_notes WHERE operator_id = ?", (int(operator_id),)).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        d["dead"] = d.get("status") == "running" and _seller_dead(d.get("owner"), d.get("pulse_at"))
        out[d["batch_id"]] = d
    return out


def claim_team_note(key: str = "team") -> Optional[str]:
    """Занять запись вывода по команде → метка или None (пишется живым процессом). Как claim_seller_note:
    проверка и захват — в одной транзакции, мёртвая запись running захватывается заново."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM team_notes WHERE key = ?", (key,)).fetchone()
        if row and row["status"] == "running" and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        conn.execute("""INSERT INTO team_notes (key, status, owner, claim, pulse_at, error) VALUES (?, 'running', ?, ?, ?, NULL)
                        ON CONFLICT(key) DO UPDATE SET status = 'running', owner = excluded.owner, claim = excluded.claim,
                          pulse_at = excluded.pulse_at, error = NULL""", (key, PROCESS_OWNER, token, now))
        return token


def save_team_note(token: str, src: str, result: dict, model: str, key: str = "team") -> None:
    with _db() as conn:
        conn.execute("UPDATE team_notes SET status = 'done', src = ?, result_json = ?, model = ?, error = NULL, owner = NULL, "
                     "claim = NULL, created_at = ? WHERE key = ? AND claim = ?",
                     (src, json.dumps(result, ensure_ascii=False), model, datetime.now().isoformat(), key, token))


def fail_team_note(token: str, error: str, key: str = "team") -> None:
    """Ошибка не затирает прошлый готовый вывод: он остаётся (result_json), рядом — текст ошибки."""
    with _db() as conn:
        conn.execute("UPDATE team_notes SET status = 'error', error = ?, owner = NULL, claim = NULL WHERE key = ? AND claim = ?",
                     (error, key, token))


def get_team_note(key: str = "team") -> Optional[Dict]:
    with _db() as conn:
        row = conn.execute("SELECT * FROM team_notes WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["dead"] = d.get("status") == "running" and _seller_dead(d.get("owner"), d.get("pulse_at"))
    return d


def get_seller_goals(operator_id: int) -> List[Dict]:
    """Личный план продажника (п.14): пункты «над чем работать», в порядке постановки."""
    with _db() as conn:
        rows = conn.execute("SELECT code, base_batch, created_at FROM seller_goals WHERE operator_id = ? "
                            "ORDER BY created_at", (int(operator_id),)).fetchall()
    return [dict(r) for r in rows]


def set_seller_goal(operator_id: int, code: str, base_batch: Optional[str]) -> None:
    """Поставить цель. Пересстановка обновляет base_batch (сравнение — с нового момента)."""
    with _db() as conn:
        conn.execute("""INSERT INTO seller_goals (operator_id, code, base_batch, created_at) VALUES (?, ?, ?, ?)
                        ON CONFLICT(operator_id, code) DO UPDATE SET base_batch = excluded.base_batch,
                          created_at = excluded.created_at""",
                     (int(operator_id), code, base_batch, datetime.now().isoformat()))


def remove_seller_goal(operator_id: int, code: str) -> None:
    """Снять цель из личного плана."""
    with _db() as conn:
        conn.execute("DELETE FROM seller_goals WHERE operator_id = ? AND code = ?", (int(operator_id), code))


def get_seller_rows(operator_id: Optional[int] = None) -> List[Dict]:
    """Переписки продажников (этап 2) с полями для базы: разбор ИИ, метрики, исход, текст есть ли."""
    sql = f"""
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.batch_id, a.created_at,
               a.text_updated_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim, a.llm_qualitative_json,
               a.full_analysis_json, a.outcome_ai, a.outcome_user, a.outcome_status, a.outcome_owner,
               a.outcome_started_at, a.outcome_error, {HAS_TEXT_SQL} AS has_text
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE COALESCE(a.stage, 2) = 2"""
    args: list = []
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(int(operator_id))
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at, a.id", args).fetchall()
    return [dict(r) for r in rows]
