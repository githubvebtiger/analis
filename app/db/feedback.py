"""«Не согласен»: споры с выводами ИИ (таблица ai_feedback)."""
from datetime import datetime
from typing import Dict, List, Optional

from app.db.connection import _db


def add_ai_feedback(analysis_id: int, scope_kind: str, operator_id: int, stage: int, scope: Optional[str],
                    item_type: str, item_hash: str, item_text: str, comment: str, user_id: int) -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO ai_feedback (analysis_id, scope_kind, operator_id, stage, scope, item_type, item_hash, "
            "item_text, comment, user_id, status, hidden, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, ?)",
            (analysis_id, scope_kind, operator_id, stage, scope, item_type, item_hash, item_text, comment, user_id,
             datetime.now().isoformat()),
        )
        fid = cur.lastrowid
    return fid


_FB_SELECT = ("SELECT f.*, u.username AS username, o.name AS operator_name, cl.name AS client_name, "
              "a.uploaded_by AS uploaded_by, a.id AS analysis_exists "
              "FROM ai_feedback f LEFT JOIN users u ON u.id = f.user_id "
              "LEFT JOIN operators o ON o.id = f.operator_id "
              "LEFT JOIN analyses a ON a.id = f.analysis_id "
              "LEFT JOIN chats c ON c.id = a.chat_id LEFT JOIN clients cl ON cl.id = c.client_id ")
# Чьи споры видит не-главный админ: по сводке — его группа (scope), по разбору — его загрузка
_FB_OWNER_SQL = ("((f.scope_kind = 'group' AND (f.scope = ? OR f.scope LIKE ?)) "
                 "OR (f.scope_kind = 'analysis' AND a.uploaded_by = ?))")


def _fb_owner_args(uploaded_by: int) -> list:
    """Аргументы _FB_OWNER_SQL: scope 'u<id>.<загрузка>' (и старый 'u<id>'), uploaded_by."""
    return [f"u{uploaded_by}", f"u{uploaded_by}.%", uploaded_by]


def get_ai_feedback(fid: int) -> Optional[Dict]:
    with _db() as conn:
        row = conn.execute(_FB_SELECT + "WHERE f.id = ?", (fid,)).fetchone()
    return dict(row) if row else None


def list_ai_feedback_for_analyses(analysis_ids: List[int]) -> List[Dict]:
    """Споры по разборам переписок (scope_kind='analysis') для списка id, старые первыми."""
    ids = [int(i) for i in analysis_ids if i]
    if not ids:
        return []
    with _db() as conn:
        rows = conn.execute(
            _FB_SELECT + f"WHERE f.scope_kind = 'analysis' AND f.analysis_id IN ({','.join('?' * len(ids))}) ORDER BY f.id",
            ids,
        ).fetchall()
    return [dict(r) for r in rows]


def list_ai_feedback_for_group(operator_id: int, stage: int, scope: str) -> List[Dict]:
    with _db() as conn:
        rows = conn.execute(
            _FB_SELECT + "WHERE f.scope_kind = 'group' AND f.operator_id = ? AND f.stage = ? AND f.scope = ? ORDER BY f.id",
            (operator_id, int(stage or 2), scope or "all"),
        ).fetchall()
    return [dict(r) for r in rows]


def list_ai_feedback(status: str = None, uploaded_by: int = None, limit: int = 500) -> List[Dict]:
    """Список споров для админки, новые первыми. uploaded_by — только по отчётам этого пользователя."""
    sql, args = _FB_SELECT + "WHERE 1=1", []
    if status:
        sql += " AND f.status = ?"
        args.append(status)
    if uploaded_by is not None:
        sql += " AND " + _FB_OWNER_SQL
        args += _fb_owner_args(uploaded_by)
    sql += " ORDER BY f.id DESC LIMIT ?"
    args.append(limit)
    with _db() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def count_open_ai_feedback(uploaded_by: int = None) -> int:
    with _db() as conn:
        if uploaded_by is None:
            n = conn.execute("SELECT COUNT(*) FROM ai_feedback WHERE status = 'open'").fetchone()[0]
        else:
            n = conn.execute("SELECT COUNT(*) FROM ai_feedback f LEFT JOIN analyses a ON a.id = f.analysis_id "
                             "WHERE f.status = 'open' AND " + _FB_OWNER_SQL,
                             _fb_owner_args(uploaded_by)).fetchone()[0]
    return int(n or 0)


def detach_ai_feedback(conn, analysis_ids: List[int]) -> None:
    """Отчёт удаляют: споры по его разборам — тоже (id отчётов переиспользуются, без AUTOINCREMENT
    чужой разбор унаследовал бы спор). Споры по сводке живут по группе — только отвязываем страницу."""
    ids = [int(i) for i in analysis_ids if i]
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM ai_feedback WHERE scope_kind = 'analysis' AND analysis_id IN ({marks})", ids)
    conn.execute(f"UPDATE ai_feedback SET analysis_id = NULL WHERE scope_kind = 'group' AND analysis_id IN ({marks})", ids)


def resolve_ai_feedback(fid: int, status: Optional[str], hidden: Optional[bool], resolved_by: int,
                        unhide_item: bool = False) -> None:
    """Решение админа по спору. status/hidden=None — не трогаем.

    unhide_item («Вернуть») снимает скрытие со всех споров этого пункта,
    иначе он остался бы скрытым по соседнему принятому спору."""
    with _db() as conn:
        cur = conn.cursor()
        row = cur.execute("SELECT * FROM ai_feedback WHERE id = ?", (fid,)).fetchone()
        if not row:
            return
        now = datetime.now().isoformat()
        if status:
            cur.execute("UPDATE ai_feedback SET status = ?, resolved_by = ?, resolved_at = ? WHERE id = ?",
                        (status, resolved_by, now, fid))
        if hidden is not None:
            cur.execute("UPDATE ai_feedback SET hidden = ? WHERE id = ?", (1 if hidden else 0, fid))
        if unhide_item:
            if row["scope_kind"] == "group":
                cur.execute("UPDATE ai_feedback SET hidden = 0 WHERE scope_kind = 'group' AND operator_id IS ? "
                            "AND stage IS ? AND scope IS ? AND item_hash = ?",
                            (row["operator_id"], row["stage"], row["scope"], row["item_hash"]))
            else:
                cur.execute("UPDATE ai_feedback SET hidden = 0 WHERE scope_kind = 'analysis' AND analysis_id = ? "
                            "AND item_hash = ?", (row["analysis_id"], row["item_hash"]))
