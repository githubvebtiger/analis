"""Загрузки (пакеты переписок): списки и названия."""
from datetime import datetime
from typing import Dict, List

from app.db.connection import _db
from app.db.groups import _GROUP_TABLES


def get_operator_uploads(operator_id: int, stage: int, uploaded_by: int = None) -> List[Dict]:
    """Загрузки оператора на этапе, старые первыми: batch_id, uploaded_by, at (время загрузки), n, first_id.
    uploaded_by задан → только загрузки этого пользователя."""
    sql = ("SELECT a.batch_id, a.uploaded_by, MIN(a.created_at) AS at, COUNT(*) AS n, MIN(a.id) AS first_id "
           "FROM analyses a JOIN chats c ON a.chat_id = c.id JOIN clients cl ON c.client_id = cl.id "
           "WHERE a.operator_id = ? AND COALESCE(a.stage, 2) = ? AND a.batch_id IS NOT NULL")
    args: list = [operator_id, int(stage or 2)]
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " GROUP BY a.batch_id, a.uploaded_by ORDER BY at, first_id", args).fetchall()
    return [dict(r) for r in rows]


def get_upload_chances(operator_id: int) -> Dict[tuple, float]:
    """(batch_id, uploaded_by) → средняя готовность клиента купить по разборам загрузки продажника.
    Разборы без фаз (старые) не в счёт: там шанс — на продолжение общения (как в report_view)."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT batch_id, uploaded_by, AVG(json_extract(llm_qualitative_json, '$.data.continuation_chance')) AS v "
            "FROM analyses WHERE operator_id = ? AND COALESCE(stage, 2) = 2 AND batch_id IS NOT NULL "
            "AND CASE WHEN json_valid(llm_qualitative_json) THEN "
            "json_type(llm_qualitative_json, '$.data.phases') = 'object' "
            "AND json_type(llm_qualitative_json, '$.data.continuation_chance') IN ('integer', 'real') ELSE 0 END "
            "GROUP BY batch_id, uploaded_by", (operator_id,)).fetchall()
    return {(r["batch_id"], r["uploaded_by"]): round(r["v"], 1) for r in rows if r["v"] is not None}


def _prune_batch_titles(conn) -> None:
    """Данные загрузок, от которых не осталось ни одной переписки: название, сводка ИИ,
    её история, вопросы к ИИ и споры по сводке (scope 'u<id>.<batch_id>', см. app/groups.py)."""
    conn.execute("DELETE FROM batch_titles WHERE batch_id NOT IN "
                 "(SELECT batch_id FROM analyses WHERE batch_id IS NOT NULL)")
    for table, extra in _GROUP_TABLES:
        conn.execute(f"DELETE FROM {table} WHERE instr(scope, '.') > 0 AND substr(scope, instr(scope, '.') + 1) "
                     f"NOT IN (SELECT batch_id FROM analyses WHERE batch_id IS NOT NULL){extra}")


def get_batch_titles(batch_ids=None) -> Dict[str, str]:
    """batch_id → название загрузки. batch_ids не задан → все названия."""
    with _db() as conn:
        if batch_ids is None:
            rows = conn.execute("SELECT batch_id, title FROM batch_titles").fetchall()
        else:
            ids = [b for b in dict.fromkeys(batch_ids) if b]
            rows = []
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                rows += conn.execute("SELECT batch_id, title FROM batch_titles WHERE batch_id IN (%s)"
                                     % ",".join("?" * len(part)), part).fetchall()
    return {r["batch_id"]: r["title"] for r in rows if r["title"]}


def set_batch_title(batch_id: str, title: str) -> None:
    """Задать название загрузки; пустое — убрать."""
    if not batch_id:
        return
    with _db() as conn:
        if title:
            conn.execute("INSERT INTO batch_titles (batch_id, title, updated_at) VALUES (?, ?, ?) "
                         "ON CONFLICT(batch_id) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at",
                         (batch_id, title, datetime.now().isoformat()))
        else:
            conn.execute("DELETE FROM batch_titles WHERE batch_id = ?", (batch_id,))


def get_batch_curated(batch_ids=None) -> set:
    """batch_id'ы загрузок с пометкой «выборочная» (curated). batch_ids не задан → все."""
    with _db() as conn:
        if batch_ids is None:
            rows = conn.execute("SELECT batch_id FROM batch_titles WHERE curated = 1").fetchall()
        else:
            ids = [b for b in dict.fromkeys(batch_ids) if b]
            rows = []
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                rows += conn.execute("SELECT batch_id FROM batch_titles WHERE curated = 1 AND batch_id IN (%s)"
                                     % ",".join("?" * len(part)), part).fetchall()
    return {r["batch_id"] for r in rows}


def set_batch_curated(batch_id: str, value: bool) -> None:
    """Пометку «выборочная загрузка» ставит/снимает админ. У загрузки без названия строки в
    batch_titles нет — метку ставят после того, как загрузке дали имя (из списка /analyses)."""
    if not batch_id:
        return
    with _db() as conn:
        conn.execute("UPDATE batch_titles SET curated = ?, updated_at = ? WHERE batch_id = ?",
                     (1 if value else 0, datetime.now().isoformat(), batch_id))


def count_operator_batches(operator_id: int) -> int:
    """Сколько загрузок (distinct batch_id) у оператора — для автоимени новой загрузки (п.24)."""
    with _db() as conn:
        row = conn.execute("SELECT COUNT(DISTINCT batch_id) AS n FROM analyses WHERE operator_id = ? "
                           "AND batch_id IS NOT NULL", (operator_id,)).fetchone()
    return int(row["n"] or 0)


def get_recent_batch_titles(uploaded_by: int = None, limit: int = 8) -> List[str]:
    """Последние названия загрузок (для подсказки в форме загрузки). uploaded_by задан → только свои."""
    sql = ("SELECT t.title, MAX(a.created_at) AS at FROM batch_titles t JOIN analyses a ON a.batch_id = t.batch_id"
           + (" WHERE a.uploaded_by = ?" if uploaded_by is not None else "")
           + " GROUP BY t.title ORDER BY at DESC LIMIT ?")
    args = ([uploaded_by] if uploaded_by is not None else []) + [limit]
    with _db() as conn:
        return [r["title"] for r in conn.execute(sql, args).fetchall() if r["title"]]


def get_upload_rows(uploaded_by: int = None) -> List[Dict]:
    """Лёгкая выборка для списка /analyses: строка на переписку без тяжёлых JSON-колонок, новые первыми.

    ai_overall — общая оценка ИИ из готового разбора (те же условия, что analyses_filter.ai_overall).
    Те же JOIN, что в get_all_analyses. uploaded_by задан → только загрузки этого пользователя."""
    sql = """
        SELECT a.id, a.operator_id, o.name AS operator_name, COALESCE(a.stage, 2) AS stage, a.batch_id,
               a.uploaded_by, a.created_at, COALESCE(a.interim, 0) AS interim,
               cl.name AS client_name, c.original_filename,
               CASE WHEN a.llm_qualitative_json IS NOT NULL AND json_valid(a.llm_qualitative_json)
                         AND COALESCE(json_extract(a.llm_qualitative_json, '$.md'), '') != ''
                         AND json_type(a.llm_qualitative_json, '$.data.overall') IN ('integer', 'real')
                    THEN json_extract(a.llm_qualitative_json, '$.data.overall') END AS ai_overall
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id"""
    args: list = []
    if uploaded_by is not None:
        sql += " WHERE a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]
