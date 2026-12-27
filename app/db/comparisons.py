"""Сравнение двух переписок через ИИ."""
import json
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.db.connection import _db
from app.db.llm_state import LLM_STALE_MINUTES
from app.db.procs import PROCESS_OWNER, owner_alive


COMPARE_INTERRUPTED = "Запуск прервался — попробуйте ещё раз."


def _compare_dead(row: dict) -> bool:
    """Запуск числится running, но его уже никто не выполняет: процесс-владелец умер (рестарт)
    или запуск висит дольше, чем может идти вызов ИИ со всеми повторами."""
    if owner_alive(row.get("owner")) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (row.get("started_at") or "") < stale


def _pair(a_id: int, b_id: int) -> tuple:
    a_id, b_id = int(a_id), int(b_id)
    return (a_id, b_id) if a_id < b_id else (b_id, a_id)


def get_comparison(a_id: int, b_id: int) -> Optional[Dict]:
    """Сравнение пары переписок (порядок не важен) или None. result — разобранный result_json.
    Зависшее «running» (воркер умер при рестарте) отдаётся как ошибка: спиннер не крутится вечно."""
    lo, hi = _pair(a_id, b_id)
    with _db() as conn:
        row = conn.execute("SELECT * FROM chat_comparisons WHERE lo_id = ? AND hi_id = ?", (lo, hi)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["result"] = json.loads(d.get("result_json") or "null")
    except Exception:
        d["result"] = None
    if d.get("status") == "running" and _compare_dead(d):
        d["status"], d["error"] = "error", COMPARE_INTERRUPTED
    return d


def list_comparisons(uploaded_by: Optional[int] = None, limit: int = 200) -> List[Dict]:
    """Сохранённые сравнения для истории, свежие первыми. uploaded_by задан — только пары, где обе
    переписки загружены этим пользователем (то же правило, что у доступа к отчёту).
    Стороны отданы как lo_*/hi_*; a_id и stronger — из готового результата, если он есть."""
    sql = """
        SELECT cc.lo_id, cc.hi_id, COALESCE(cc.stage, 2) AS stage, cc.status, cc.created_at, cc.started_at,
               cc.owner, cc.result_json IS NOT NULL AS has_result,
               CASE WHEN json_valid(cc.result_json) THEN json_extract(cc.result_json, '$.a_id') END AS a_id,
               CASE WHEN json_valid(cc.result_json) THEN json_extract(cc.result_json, '$.stronger') END AS stronger,
               u.username AS by_name,
               cl1.name AS lo_client, o1.name AS lo_operator, cl2.name AS hi_client, o2.name AS hi_operator
        FROM chat_comparisons cc
        JOIN analyses a1 ON a1.id = cc.lo_id
        JOIN chats c1 ON c1.id = a1.chat_id
        JOIN clients cl1 ON cl1.id = c1.client_id
        LEFT JOIN operators o1 ON o1.id = a1.operator_id
        JOIN analyses a2 ON a2.id = cc.hi_id
        JOIN chats c2 ON c2.id = a2.chat_id
        JOIN clients cl2 ON cl2.id = c2.client_id
        LEFT JOIN operators o2 ON o2.id = a2.operator_id
        LEFT JOIN users u ON u.id = cc.created_by"""
    args: list = []
    if uploaded_by is not None:
        sql += " WHERE a1.uploaded_by = ? AND a2.uploaded_by = ?"
        args += [uploaded_by, uploaded_by]
    # Готовый результат датируем его созданием, остальное (идёт, не получилось) — временем запуска
    sql += (" ORDER BY CASE WHEN cc.result_json IS NOT NULL THEN cc.created_at ELSE cc.started_at END DESC, cc.id DESC"
            " LIMIT ?")
    args.append(int(limit))
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    for d in rows:
        if d.get("status") == "running" and _compare_dead(d):
            d["status"] = "error"
    return rows


def claim_comparison(a_id: int, b_id: int, stage: int, user_id: Optional[int]) -> bool:
    """Занять пару под запуск ИИ: True — можно запускать, False — сравнение уже идёт (второй клик,
    соседний воркер). Прошлый результат при этом остаётся в строке."""
    lo, hi = _pair(a_id, b_id)
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")   # проверка и запись — одним куском: два воркера не займут пару оба
        row = conn.execute("SELECT status, started_at, owner FROM chat_comparisons WHERE lo_id = ? AND hi_id = ?",
                           (lo, hi)).fetchone()
        if row and row["status"] == "running" and not _compare_dead(dict(row)):
            return False
        conn.execute(
            "INSERT INTO chat_comparisons (lo_id, hi_id, stage, status, created_by, started_at, owner) "
            "VALUES (?, ?, ?, 'running', ?, ?, ?) "
            "ON CONFLICT (lo_id, hi_id) DO UPDATE SET status = 'running', error = NULL, stage = excluded.stage, "
            "created_by = excluded.created_by, started_at = excluded.started_at, owner = excluded.owner",
            (lo, hi, int(stage or 2), user_id, now, PROCESS_OWNER),
        )
        return True


def save_comparison(a_id: int, b_id: int, result: dict, model: str, src_key: str) -> None:
    lo, hi = _pair(a_id, b_id)
    with _db() as conn:
        conn.execute(
            "UPDATE chat_comparisons SET status = 'done', error = NULL, result_json = ?, model = ?, src_key = ?, "
            "created_at = ? WHERE lo_id = ? AND hi_id = ?",
            (json.dumps(result, ensure_ascii=False), model, src_key, datetime.now().isoformat(), lo, hi),
        )


def fail_comparison(a_id: int, b_id: int, error: str) -> None:
    lo, hi = _pair(a_id, b_id)
    with _db() as conn:
        conn.execute("UPDATE chat_comparisons SET status = 'error', error = ? WHERE lo_id = ? AND hi_id = ?",
                     (error, lo, hi))
