"""Сводки ИИ по загрузке и их история, вопросы к ИИ по вердикту."""
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.db.connection import _db, get_conn
from app.db.llm_state import LLM_STALE_MINUTES
from app.db.procs import PROCESS_OWNER, owner_alive


GROUP_INTERRUPTED = "Сборка сводки прервалась (сервис перезапускали) — запустите её снова."
QA_INTERRUPTED = "Ответ прервался (сервис перезапускали) — задайте вопрос снова."
QA_STALE_MINUTES = 10       # вопрос без записанного владельца (старые строки) — прерван, если висит дольше


def qa_dead(row: dict) -> bool:
    """'running' вопроса к ИИ, на который уже никто не отвечает: процесс-владелец умер;
    у старых строк без владельца — висит дольше QA_STALE_MINUTES."""
    if row.get("status") != "running":
        return False
    alive = owner_alive(row.get("owner"))
    if alive is not None:
        return not alive        # процесс жив — ответ ещё идёт (с повторами бывает и дольше получаса); поток сам запишет итог
    return (row.get("created_at") or "") < (datetime.now() - timedelta(minutes=QA_STALE_MINUTES)).isoformat()


def save_group_summary(operator_id: int, stage: int, scope: str, md: str, model: str, n: int) -> None:
    now = datetime.now().isoformat()
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO llm_group_summaries (operator_id, stage, scope, content_md, model, n, created_at, status, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'done', NULL)
        ON CONFLICT(operator_id, stage, scope) DO UPDATE SET
            content_md = excluded.content_md,
            model = excluded.model,
            n = excluded.n,
            created_at = excluded.created_at,
            status = 'done',
            error = NULL,
            owner = NULL
    """, (operator_id, int(stage or 2), scope or 'all', md, model, n, now))
        cur.execute("INSERT INTO llm_group_history (operator_id, stage, scope, content_md, n, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (operator_id, int(stage or 2), scope or 'all', md, n, now))
        # Храним последние 20 сводок на группу
        cur.execute("DELETE FROM llm_group_history WHERE operator_id = ? AND stage = ? AND scope = ? AND id NOT IN "
                    "(SELECT id FROM llm_group_history WHERE operator_id = ? AND stage = ? AND scope = ? "
                    "ORDER BY created_at DESC LIMIT 20)", (operator_id, int(stage or 2), scope or 'all') * 2)


def get_group_history(operator_id: int, stage: int, scope: str, limit: int = 12) -> List[Dict]:
    """Прошлые сводки группы, новые первыми."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT content_md, n, created_at FROM llm_group_history WHERE operator_id = ? AND stage = ? AND scope = ? "
                    "ORDER BY created_at DESC LIMIT ?", (operator_id, int(stage or 2), scope or 'all', limit))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def save_group_status(operator_id: int, stage: int, scope: str, status: str, error: str = None) -> None:
    """Статус фоновой генерации сводки (оператор, этап, область): 'running' | 'error'."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO llm_group_summaries (operator_id, stage, scope, status, error, created_at, owner)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(operator_id, stage, scope) DO UPDATE SET
            status = excluded.status,
            error = excluded.error,
            created_at = excluded.created_at,
            owner = excluded.owner
    """, (operator_id, int(stage or 2), scope or 'all', status, error, datetime.now().isoformat(),
              PROCESS_OWNER if status == "running" else None))


def touch_group_running(operator_id: int, stage: int, scope: str) -> None:
    """Пульс сборки сводки: свежая метка у своего 'running' (created_at здесь — время статуса)."""
    conn = get_conn()
    try:
        conn.execute("UPDATE llm_group_summaries SET created_at = ? WHERE operator_id = ? AND stage = ? "
                     "AND scope = ? AND status = 'running'",
                     (datetime.now().isoformat(), operator_id, int(stage or 2), scope or 'all'))
        conn.commit()
    finally:
        conn.close()


def get_group_summary(operator_id: int, stage: int, scope: str) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT content_md, model, n, created_at, status, error, owner FROM llm_group_summaries WHERE operator_id = ? AND stage = ? AND scope = ?",
                    (operator_id, int(stage or 2), scope or 'all'))
        row = cur.fetchone()
    return dict(row) if row else None


def get_group_summaries_for_operator(operator_id: int, stage: int) -> Dict[str, Dict]:
    """scope → строка сводки для всех групп оператора на этапе (для динамики и сравнения загрузок)."""
    with _db() as conn:
        rows = conn.execute("SELECT scope, content_md, n, created_at, status FROM llm_group_summaries "
                            "WHERE operator_id = ? AND stage = ?", (operator_id, int(stage or 2))).fetchall()
    return {r["scope"]: dict(r) for r in rows}


_GROUP_TABLES = (("llm_group_summaries", ""), ("llm_group_history", ""), ("llm_group_qa", ""),
                 ("ai_feedback", " AND scope_kind = 'group'"))


def add_group_qa(operator_id: int, stage: int, scope: str, question: str, asked_by: int) -> int:
    """Новый вопрос к ИИ по вердикту группы — сразу в статусе running."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO llm_group_qa (operator_id, stage, scope, question, status, asked_by, created_at, owner) "
            "VALUES (?, ?, ?, ?, 'running', ?, ?, ?)",
            (operator_id, stage, scope, question, asked_by, datetime.now().isoformat(), PROCESS_OWNER),
        )
        qid = cur.lastrowid
    return qid


def save_group_qa_answer(qid: int, answer_md: str = None, error: str = None) -> None:
    with _db() as conn:
        conn.execute(
            "UPDATE llm_group_qa SET answer_md = ?, error = ?, status = ? WHERE id = ?",
            (answer_md, error, "error" if error else "done", qid),
        )


def _qa_mark_dead(conn, rows: List[Dict]) -> List[Dict]:
    """Прерванные вопросы (qa_dead) — сразу в ошибку: в базе и в возвращаемых строках."""
    for r in rows:
        if qa_dead(r):
            conn.execute("UPDATE llm_group_qa SET status = 'error', error = ? WHERE id = ? AND status = 'running'",
                         (QA_INTERRUPTED, r["id"]))
            r.update(status="error", error=QA_INTERRUPTED)
    return rows


def get_group_qa(qid: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM llm_group_qa WHERE id = ?", (qid,))
        row = cur.fetchone()
        rows = _qa_mark_dead(conn, [dict(row)] if row else [])
    return rows[0] if rows else None


def list_group_qa(operator_id: int, stage: int, scope: str) -> List[Dict]:
    """История вопросов группы, старые сверху."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT q.*, u.username AS asked_by_name FROM llm_group_qa q LEFT JOIN users u ON u.id = q.asked_by "
            "WHERE q.operator_id = ? AND q.stage = ? AND q.scope = ? ORDER BY q.id",
            (operator_id, stage, scope),
        )
        rows = _qa_mark_dead(conn, [dict(r) for r in cur.fetchall()])
    return rows


def group_qa_running(operator_id: int, stage: int, scope: str) -> bool:
    """Есть ли вопрос группы, на который сейчас отвечают (прерванные не в счёт)."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, status, owner, created_at FROM llm_group_qa WHERE operator_id = ? AND stage = ? AND scope = ? "
            "AND status = 'running'", (operator_id, stage, scope),
        )
        rows = _qa_mark_dead(conn, [dict(r) for r in cur.fetchall()])
    return any(r["status"] == "running" for r in rows)


def claim_group_running(operator_id: int, stage: int, scope: str, stale_minutes: int = LLM_STALE_MINUTES) -> bool:
    now = datetime.now()
    stale = (now - timedelta(minutes=stale_minutes)).isoformat()
    key = (operator_id, int(stage or 2), scope or 'all')
    sets = "status = 'running', error = NULL, created_at = ?, owner = ?"
    conn = get_conn()
    try:
        conn.execute("INSERT OR IGNORE INTO llm_group_summaries (operator_id, stage, scope, created_at) "
                     "VALUES (?, ?, ?, ?)", (*key, now.isoformat()))
        cur = conn.execute(
            f"UPDATE llm_group_summaries SET {sets} "
            "WHERE operator_id = ? AND stage = ? AND scope = ? "
            "AND (COALESCE(status, '') != 'running' OR COALESCE(created_at, '') < ?)",
            (now.isoformat(), PROCESS_OWNER, *key, stale),
        )
        if cur.rowcount == 0:
            row = conn.execute("SELECT owner, created_at FROM llm_group_summaries WHERE operator_id = ? "
                               "AND stage = ? AND scope = ? AND status = 'running'", key).fetchone()
            if row and owner_alive(row["owner"]) is False:
                cur = conn.execute(
                    f"UPDATE llm_group_summaries SET {sets} WHERE operator_id = ? AND stage = ? AND scope = ? "
                    "AND status = 'running' AND owner = ? AND COALESCE(created_at, '') = ?",
                    (now.isoformat(), PROCESS_OWNER, *key, row["owner"], row["created_at"] or ""),
                )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()
