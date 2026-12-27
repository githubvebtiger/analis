"""Разборы переписок: сохранение, отметка «ещё идёт», выборки для страниц, удаление."""
import json
from datetime import datetime
from typing import Dict, List, Optional

from app.db.chats import HAS_TEXT_SQL
from app.db.connection import _db
from app.db.feedback import detach_ai_feedback
from app.db.uploads import _prune_batch_titles


def save_analysis(chat_id: int, operator_id: int, declared: int, parsed: int, metrics: dict, profiles: dict, qualitative: dict, full_analysis: dict = None, batch_id: str = None, stage: int = 2, uploaded_by: int = None,
                  interim: bool = False) -> int:
    with _db() as conn:
        cur = conn.cursor()
        full_json = json.dumps(full_analysis, ensure_ascii=False, default=str) if full_analysis else None
        cur.execute("""
        INSERT INTO analyses (chat_id, operator_id, declared_messages, parsed_messages, metrics_json, profiles_json, qualitative_json, full_analysis_json, batch_id, stage, uploaded_by, interim, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
            chat_id,
            operator_id,
            declared,
            parsed,
            json.dumps(metrics, ensure_ascii=False),
            json.dumps(profiles, ensure_ascii=False),
            json.dumps(qualitative, ensure_ascii=False),
            full_json,
            batch_id,
            int(stage or 2),
            uploaded_by,
            1 if interim else 0,
            datetime.now().isoformat()
        ))
        aid = cur.lastrowid
        if not batch_id:
            # Одиночный анализ — сам себе загрузка: у каждой загрузки есть ключ (название, удаление)
            cur.execute("UPDATE analyses SET batch_id = 'solo' || id WHERE id = ?", (aid,))
    return aid


# src исхода ИИ и разметки продажника после смены отметки «ещё идёт»: оба определены при другой отметке —
# не совпадает ни с одной text_stamp, поэтому устарели и снова идут в очередь (как после обновления текста)
INTERIM_CHANGED_SRC = "interim-changed"


def interim_changed(analysis_id: int, used: bool) -> bool:
    """Отметку «ещё идёт» сменили, пока ИИ работал по отметке used (тогда set_interim не мог пометить
    ещё не сохранённый результат) — результат сохраняют с INTERIM_CHANGED_SRC: он сразу устаревший."""
    with _db() as conn:
        row = conn.execute("SELECT COALESCE(interim, 0) AS interim FROM analyses WHERE id = ?",
                           (int(analysis_id),)).fetchone()
    return bool(row) and bool(row["interim"]) != bool(used)


def set_interim(analysis_id: int, interim: bool) -> bool:
    """Пометка «промежуточная переписка» (вкл/выкл). → изменилась ли отметка.
    Изменилась — исход ИИ и разметка продажника устарели (INTERIM_CHANGED_SRC): ИИ учитывает отметку."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT COALESCE(interim, 0) AS interim FROM analyses WHERE id = ?",
                           (int(analysis_id),)).fetchone()
        if not row or bool(row["interim"]) == bool(interim):
            return False
        conn.execute("UPDATE analyses SET interim = ?, interim_at = ? WHERE id = ?",
                     (1 if interim else 0, datetime.now().isoformat(), int(analysis_id)))
        conn.execute("UPDATE analyses SET outcome_ai = json_set(outcome_ai, '$.src', ?) "
                     "WHERE id = ? AND outcome_ai IS NOT NULL AND json_valid(outcome_ai)",
                     (INTERIM_CHANGED_SRC, int(analysis_id)))
        conn.execute("UPDATE seller_tags SET src = ? WHERE analysis_id = ? AND result_json IS NOT NULL",
                     (INTERIM_CHANGED_SRC, int(analysis_id)))
        return True


def set_batch_stage(batch_id: str, stage: int) -> int:
    """Смена этапа всей загрузки (набивщик ↔ продажник) — админ: этап при загрузке выбирали
    вручную, ошибка отравляет статистику продажника. Загрузка = одна роль (upload.py пишет
    один stage на весь батч), поэтому меняется вся загрузка целиком.
    Переписки, ставшие продажниками, получают устаревшие ИИ-исход и разметку (определялись при
    другой роли) — как после смены «ещё идёт» (INTERIM_CHANGED_SRC): снова идут в очередь.
    → сколько строк реально сменилось этапа."""
    stage = 1 if int(stage) == 1 else 2
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("UPDATE analyses SET stage = ? WHERE batch_id = ? AND COALESCE(stage, 2) != ?",
                           (stage, batch_id, stage))
        n = cur.rowcount
        if n and stage == 2:
            conn.execute("UPDATE analyses SET outcome_ai = json_set(outcome_ai, '$.src', ?) "
                         "WHERE batch_id = ? AND outcome_ai IS NOT NULL AND json_valid(outcome_ai)",
                         (INTERIM_CHANGED_SRC, batch_id))
            conn.execute("UPDATE seller_tags SET src = ? WHERE analysis_id IN "
                         "(SELECT id FROM analyses WHERE batch_id = ?) AND result_json IS NOT NULL",
                         (INTERIM_CHANGED_SRC, batch_id))
        return n


def get_all_analyses(limit: int = 50) -> List[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        ORDER BY a.created_at DESC
        LIMIT ?
    """, (limit,))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def get_regen_rows() -> List[Dict]:
    """Лёгкая выборка всех анализов для массовой перегенерации: без JSON-колонок.

    Те же JOIN и порядок, что в get_all_analyses (переписки без собеседника/оператора не попадают)."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.id, a.operator_id, a.stage, a.uploaded_by, a.batch_id, a.created_at, COALESCE(a.interim, 0) AS interim,
               cl.name as client_name, o.name as operator_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        ORDER BY a.created_at DESC
    """)
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def get_refresh_rows(op_id: Optional[int] = None, ids: Optional[List[int]] = None) -> List[Dict]:
    """Строки для «Обновить устаревшее»: как get_regen_rows, плюс разбор ИИ и отметки времени текста и «ещё идёт»."""
    where, args = [], []
    if op_id is not None:
        where.append("a.operator_id = ?")
        args.append(int(op_id))
    if ids is not None:
        where.append(f"a.id IN ({','.join('?' * len(ids))})")
        args += [int(i) for i in ids]
    with _db() as conn:
        rows = conn.execute(
            "SELECT a.id, a.operator_id, a.stage, a.uploaded_by, a.batch_id, a.created_at, a.text_updated_at, a.interim_at, "
            "a.llm_qualitative_json, cl.name AS client_name, o.name AS operator_name FROM analyses a "
            "JOIN chats c ON a.chat_id = c.id JOIN clients cl ON c.client_id = cl.id JOIN operators o ON a.operator_id = o.id "
            + (f"WHERE {' AND '.join(where)} " if where else "") + "ORDER BY a.id", args).fetchall()
    return [dict(r) for r in rows]


def get_analysis_by_id(analysis_id: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.*, c.original_filename, cl.name as client_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        WHERE a.id = ?
    """, (analysis_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def get_analyses_for_operator(operator_id: int, limit: int = 50, uploaded_by: int = None) -> List[Dict]:
    """Анализы оператора. uploaded_by задан → только загрузки этого пользователя."""
    with _db() as conn:
        cur = conn.cursor()
        if uploaded_by is not None:
            cur.execute("""
            SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
            FROM analyses a
            JOIN chats c ON a.chat_id = c.id
            JOIN clients cl ON c.client_id = cl.id
            JOIN operators o ON a.operator_id = o.id
            WHERE a.operator_id = ? AND a.uploaded_by = ?
            ORDER BY a.created_at DESC LIMIT ?
        """, (operator_id, uploaded_by, limit))
        else:
            cur.execute("""
            SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
            FROM analyses a
            JOIN chats c ON a.chat_id = c.id
            JOIN clients cl ON c.client_id = cl.id
            JOIN operators o ON a.operator_id = o.id
            WHERE a.operator_id = ?
            ORDER BY a.created_at DESC LIMIT ?
        """, (operator_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def get_analyses_for_batch(batch_id: str) -> List[Dict]:
    """Переписки одной загрузки (группа отчёта), по id. Те же поля и JOIN, что в get_analyses_for_operator."""
    if not batch_id:
        return []
    with _db() as conn:
        rows = conn.execute("""
            SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
            FROM analyses a
            JOIN chats c ON a.chat_id = c.id
            JOIN clients cl ON c.client_id = cl.id
            JOIN operators o ON a.operator_id = o.id
            WHERE a.batch_id = ?
            ORDER BY a.id
        """, (batch_id,)).fetchall()
    return [dict(r) for r in rows]


def get_analyses_for_uploader(user_id: int, limit: int = 100) -> List[Dict]:
    """Все анализы, загруженные конкретным пользователем (для списков не-админа)."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        WHERE a.uploaded_by = ?
        ORDER BY a.created_at DESC LIMIT ?
    """, (user_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def delete_analysis(analysis_id: int) -> bool:
    """Delete an analysis report and its associated chat (to allow re-upload of the same file).
    Only admins should call this.
    """
    with _db() as conn:
        cur = conn.cursor()

        # Get the chat_id before deleting
        cur.execute("SELECT chat_id, batch_id, operator_id FROM analyses WHERE id = ?", (analysis_id,))
        row = cur.fetchone()
        if not row:
            return False

        chat_id = row["chat_id"]
        if (row["batch_id"] or f"solo{analysis_id}") == f"solo{analysis_id}":
            # одиночная переписка — сама себе загрузка solo<id> (analyses_filter.upload_key; у старых строк batch_id
            # пуст, у новых save_analysis ставит 'solo' || id): её вывод ИИ уходит вместе с ней
            cur.execute("DELETE FROM seller_base_notes WHERE operator_id = ? AND batch_id = ?",
                        (row["operator_id"], f"solo{analysis_id}"))

        # Delete analysis first
        cur.execute("DELETE FROM chat_comparisons WHERE lo_id = ? OR hi_id = ?", (analysis_id, analysis_id))
        cur.execute("DELETE FROM outcome_set_items WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM seller_tags WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM analyses WHERE id = ?", (analysis_id,))
        deleted = cur.rowcount > 0
        detach_ai_feedback(conn, [analysis_id])

        # Delete the chat so the file_hash is removed (allows re-uploading the same PDF)
        if chat_id:
            cur.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        _prune_batch_titles(conn)
    return deleted


def delete_batch(analysis_id: int) -> int:
    """Удалить весь пакет (загрузку): все переписки с тем же batch_id и их чаты.
    Если batch_id пуст — удаляется только эта запись. Возвращает число удалённых.
    """
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT batch_id FROM analyses WHERE id = ?", (analysis_id,))
        row = cur.fetchone()
        if not row:
            return 0
        batch_id = row["batch_id"]
        if batch_id:
            cur.execute("SELECT id, chat_id FROM analyses WHERE batch_id = ?", (batch_id,))
        else:
            cur.execute("SELECT id, chat_id FROM analyses WHERE id = ?", (analysis_id,))
        members = cur.fetchall()
        chat_ids = [m["chat_id"] for m in members if m["chat_id"]]
        ids = [m["id"] for m in members]
        for aid in ids:
            cur.execute("DELETE FROM chat_comparisons WHERE lo_id = ? OR hi_id = ?", (aid, aid))
            cur.execute("DELETE FROM outcome_set_items WHERE analysis_id = ?", (aid,))
            cur.execute("DELETE FROM seller_tags WHERE analysis_id = ?", (aid,))
            cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ?", (aid,))
            cur.execute("DELETE FROM analyses WHERE id = ?", (aid,))
        if batch_id:
            cur.execute("DELETE FROM seller_base_notes WHERE batch_id = ?", (batch_id,))
        detach_ai_feedback(conn, ids)
        for cid in chat_ids:
            cur.execute("DELETE FROM chats WHERE id = ?", (cid,))
        _prune_batch_titles(conn)
    return len(ids)


def get_transcript_rows(uploaded_by: int = None) -> List[Dict]:
    """Переписки с сохранённым текстом — для витрины «Брошенные чаты» (п.10 плана: чьё последнее слово).
    Транскрипт целиком (Python его разбирает), новые первыми."""
    sql = f"""
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name,
               COALESCE(a.stage, 2) AS stage, a.created_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim,
               json_extract(c.raw_data, '$.transcript') AS transcript
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE {HAS_TEXT_SQL}"""
    args: list = []
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]


def get_attention_rows(uploaded_by: int = None) -> List[Dict]:
    """Переписки с разбором ИИ для «На что обратить внимание» — без транскриптов и метрик.

    uploaded_by задан → только загрузки этого пользователя (как в списках анализов)."""
    sql = """
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name,
               COALESCE(a.stage, 2) AS stage, a.created_at, a.uploaded_by, a.llm_qualitative_json,
               COALESCE(a.interim, 0) AS interim
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        WHERE a.llm_qualitative_json IS NOT NULL"""
    args: list = []
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]
