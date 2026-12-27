"""Наборы переписок и их разборы (services/outcome_sets.py)."""
import json
from datetime import datetime
from typing import Dict, List, Optional

from app.db.comparisons import _compare_dead
from app.db.connection import _db
from app.db.procs import PROCESS_OWNER


SET_MAX = 20


def create_set(title: str, owner_id: Optional[int]) -> int:
    now = datetime.now().isoformat()
    with _db() as conn:
        row = conn.execute("SELECT username FROM users WHERE id = ?", (owner_id,)).fetchone() if owner_id is not None else None
        cur = conn.execute("INSERT INTO outcome_sets (title, owner_id, owner_name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                           (title, owner_id, row[0] if row else None, now, now))
        return cur.lastrowid


def get_set(set_id: int) -> Optional[Dict]:
    if not 0 < int(set_id) < 2 ** 63:   # за пределами целого SQLite — такого набора нет
        return None
    with _db() as conn:
        row = conn.execute("SELECT s.* FROM outcome_sets s WHERE s.id = ?", (int(set_id),)).fetchone()
    return dict(row) if row else None


def list_sets(owner_id: Optional[int]) -> List[Dict]:
    """Наборы для списка, свежие первыми. owner_id=None — все (главный админ).
    n — число переписок; last_at — время последнего готового разбора."""
    sql = """
        SELECT s.id, s.title, s.owner_id, s.created_at, s.updated_at, COALESCE(u.username, s.owner_name) AS owner_name,
               (SELECT COUNT(*) FROM outcome_set_items i WHERE i.set_id = s.id) AS n,
               (SELECT r.created_at FROM outcome_set_reports r WHERE r.set_id = s.id AND r.status = 'done'
                ORDER BY r.id DESC LIMIT 1) AS last_at
        FROM outcome_sets s LEFT JOIN users u ON u.id = s.owner_id"""
    args: list = []
    if owner_id is not None:
        sql += " WHERE s.owner_id = ?"
        args.append(owner_id)
    with _db() as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY s.updated_at DESC, s.id DESC", args).fetchall()]


def _touch_set(conn, set_id: int) -> None:
    conn.execute("UPDATE outcome_sets SET updated_at = ? WHERE id = ?", (datetime.now().isoformat(), int(set_id)))


def rename_set(set_id: int, title: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE outcome_sets SET title = ? WHERE id = ?", (title, int(set_id)))
        _touch_set(conn, set_id)


def delete_set(set_id: int) -> None:
    with _db() as conn:
        for t in ("outcome_set_items", "outcome_set_reports"):
            conn.execute(f"DELETE FROM {t} WHERE set_id = ?", (int(set_id),))
        conn.execute("DELETE FROM outcome_sets WHERE id = ?", (int(set_id),))


def set_item_ids(set_id: int) -> List[int]:
    with _db() as conn:
        return [r[0] for r in conn.execute("SELECT analysis_id FROM outcome_set_items WHERE set_id = ? "
                                           "ORDER BY added_at, analysis_id", (int(set_id),)).fetchall()]


def add_set_items(set_id: int, analysis_ids: List[int]) -> int:
    """Добавить переписки, пока в наборе меньше SET_MAX; уже входящие пропускаются. → сколько добавлено."""
    now = datetime.now().isoformat()
    added = 0
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        have = {r[0] for r in conn.execute("SELECT analysis_id FROM outcome_set_items WHERE set_id = ?", (int(set_id),))}
        for aid in analysis_ids:
            if len(have) >= SET_MAX:
                break
            if int(aid) in have:
                continue
            cur = conn.execute("INSERT INTO outcome_set_items (set_id, analysis_id, added_at) "
                               "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM analyses WHERE id = ? AND COALESCE(stage, 2) = 2)",
                               (int(set_id), int(aid), now, int(aid)))
            if cur.rowcount:
                have.add(int(aid))
                added += 1
        if added:
            _touch_set(conn, set_id)
    return added


def remove_set_item(set_id: int, analysis_id: int) -> None:
    with _db() as conn:
        cur = conn.execute("DELETE FROM outcome_set_items WHERE set_id = ? AND analysis_id = ?", (int(set_id), int(analysis_id)))
        if cur.rowcount:
            _touch_set(conn, set_id)


def set_items_by_set(set_ids: List[int]) -> Dict[int, List[int]]:
    """Составы нескольких наборов одним запросом: {set_id: [analysis_id…]} в порядке добавления."""
    ids = [int(i) for i in set_ids]
    out: Dict[int, List[int]] = {i: [] for i in ids}
    if not ids:
        return out
    with _db() as conn:
        for sid, aid in conn.execute(f"SELECT set_id, analysis_id FROM outcome_set_items WHERE set_id IN ({','.join('?' * len(ids))}) "
                                     "ORDER BY added_at, analysis_id", ids):
            out[sid].append(aid)
    return out


SET_REPORT_INTERRUPTED = "Разбор набора прервался — попробуйте ещё раз."


def _set_report_dead(row: dict) -> bool:
    return _compare_dead(row)    # то же правило: владелец умер или старше LLM_STALE_MINUTES


def get_set_reports(set_id: int, limit: int = 30, all_done: bool = True) -> List[Dict]:
    """Разборы набора, новые первыми: последние limit попыток любого статуса и (all_done) ВСЕ готовые —
    история не теряется за серией неудачных попыток. result — разобранный result_json; зависший running → error."""
    sql = ("SELECT r.*, u.username AS by_name FROM outcome_set_reports r LEFT JOIN users u ON u.id = r.started_by "
           "WHERE r.set_id = ? AND (r.id IN (SELECT id FROM outcome_set_reports WHERE set_id = ? ORDER BY id DESC LIMIT ?)")
    sql += " OR r.status = 'done')" if all_done else ")"
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY r.id DESC",
                                              (int(set_id), int(set_id), int(limit))).fetchall()]
    for d in rows:
        try:
            d["result"] = json.loads(d.get("result_json") or "null")
        except ValueError:
            d["result"] = None
        if d.get("status") == "running" and _set_report_dead(d):
            d["status"], d["error"] = "error", SET_REPORT_INTERRUPTED
    return rows


def claim_set_report(set_id: int, user_id: Optional[int]) -> Optional[int]:
    """Начать разбор набора: id новой строки или None — разбор уже идёт (второй клик, соседний воркер).
    Мёртвый running (владелец умер / завис) перехватывается: старая строка помечается прерванной."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")   # проверка и запись одним куском: два воркера не займут набор оба
        running = [dict(r) for r in conn.execute(
            "SELECT id, started_at, owner FROM outcome_set_reports WHERE set_id = ? AND status = 'running'",
            (int(set_id),)).fetchall()]
        if any(not _set_report_dead(r) for r in running):
            return None
        for r in running:
            conn.execute("UPDATE outcome_set_reports SET status = 'error', error = ?, created_at = ? "
                         "WHERE id = ? AND status = 'running'", (SET_REPORT_INTERRUPTED, now, r["id"]))
        cur = conn.execute("INSERT INTO outcome_set_reports (set_id, status, owner, started_by, started_at) "
                           "VALUES (?, 'running', ?, ?, ?)", (int(set_id), PROCESS_OWNER, user_id, now))
        return cur.lastrowid


def save_set_report(report_id: int, result: dict, model: str, src_key: str) -> bool:
    """Записать готовый разбор в строку report_id. Только пока она running и принадлежит этому процессу:
    удалённый набор (строки нет) или перехваченный запуск не затираем. → записано ли."""
    with _db() as conn:
        cur = conn.execute(
            "UPDATE outcome_set_reports SET status = 'done', result_json = ?, model = ?, src_key = ?, "
            "created_at = ?, error = NULL WHERE id = ? AND status = 'running' AND (owner IS NULL OR owner = ?)",
            (json.dumps(result, ensure_ascii=False), model, src_key, datetime.now().isoformat(),
             int(report_id), PROCESS_OWNER))
        return cur.rowcount > 0


def fail_set_report(report_id: int, error: str) -> bool:
    """Пометить разбор report_id ошибкой (на тех же условиях, что save_set_report). → записано ли."""
    with _db() as conn:
        cur = conn.execute(
            "UPDATE outcome_set_reports SET status = 'error', error = ?, created_at = ? "
            "WHERE id = ? AND status = 'running' AND (owner IS NULL OR owner = ?)",
            (error, datetime.now().isoformat(), int(report_id), PROCESS_OWNER))
        return cur.rowcount > 0
