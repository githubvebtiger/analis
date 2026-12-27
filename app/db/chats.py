"""Переписки: сохранение, тексты, повторы файлов, поиск по тексту."""
import json
import unicodedata
from datetime import datetime
from typing import Dict, List, Optional

from app.db.connection import _db, get_conn


def save_chat(operator_id: int, client_name: str, filename: str, message_count: int, turn_count: int, raw_summary: dict, file_hash: str = None) -> int:
    # Одно имя — одна запись клиента, в какой бы нормальной форме Unicode оно ни пришло
    client_name = unicodedata.normalize("NFC", client_name) if client_name else client_name
    filename = unicodedata.normalize("NFC", filename) if filename else filename
    with _db() as conn:
        cur = conn.cursor()

        # ensure client
        cur.execute("INSERT OR IGNORE INTO clients (name, operator_id, created_at) VALUES (?, ?, ?)",
                    (client_name, operator_id, datetime.now().isoformat()))
        cur.execute("SELECT id FROM clients WHERE name = ? AND operator_id = ?", (client_name, operator_id))
        client_id = cur.fetchone()["id"]

        cur.execute("""
        INSERT INTO chats (operator_id, client_id, original_filename, message_count, turn_count, stored_at, raw_data, file_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (operator_id, client_id, filename, message_count, turn_count, datetime.now().isoformat(), json.dumps(raw_summary, ensure_ascii=False), file_hash))

        chat_id = cur.lastrowid
    return chat_id


def get_client_names(operator_id: int) -> List[str]:
    """Имена всех клиентов оператора — для сопоставления «клиент уже есть» (п.23 плана)."""
    with _db() as conn:
        rows = conn.execute("SELECT name FROM clients WHERE operator_id = ? ORDER BY name", (operator_id,)).fetchall()
    return [r["name"] for r in rows if r["name"]]


def recent_transcript_chats(operator_id: int, limit: int = 80) -> List[dict]:
    """Последние переписки оператора с сохранённым текстом (по всем загрузкам) —
    для ловли перекрытий при загрузке: тот же диалог из другого экспорта считается дважды.
    → [{"analysis_id", "batch_id", "client_name", "created_at", "transcript"}], свежие первыми."""
    with _db() as conn:
        rows = conn.execute("""
            SELECT a.id AS analysis_id, a.batch_id, a.created_at, cl.name AS client_name,
                   json_extract(c.raw_data, '$.transcript') AS transcript
            FROM analyses a JOIN chats c ON a.chat_id = c.id JOIN clients cl ON c.client_id = cl.id
            WHERE a.operator_id = ? AND c.raw_data IS NOT NULL AND json_valid(c.raw_data)
              AND json_type(c.raw_data, '$.transcript') = 'text'
            ORDER BY a.created_at DESC, a.id DESC LIMIT ?
        """, (operator_id, limit)).fetchall()
    return [dict(r) for r in rows]


def get_chat_transcript(analysis_id: int) -> Optional[str]:
    """Достать сохранённый транскрипт переписки для качественного разбора.

    Транскрипт кладётся при загрузке в chats.raw_data (JSON, ключ 'transcript').
    Для старых записей (до появления транскрипта) вернёт None.
    """
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT c.raw_data
        FROM analyses a JOIN chats c ON a.chat_id = c.id
        WHERE a.id = ?
    """, (analysis_id,))
        row = cur.fetchone()
    if not row or not row["raw_data"]:
        return None
    try:
        data = json.loads(row["raw_data"])
    except Exception:
        return None
    t = data.get("transcript")
    return t if isinstance(t, str) and t.strip() else None


def get_transcript_ids(analysis_ids: List[int]) -> set:
    """id анализов, у которых сохранён текст переписки, — одним запросом (без чтения в Python)."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return set()
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT a.id FROM analyses a JOIN chats c ON a.chat_id = c.id "
            f"WHERE a.id IN ({','.join('?' * len(ids))}) AND c.raw_data IS NOT NULL AND json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text' "
            "AND length(trim(json_extract(c.raw_data, '$.transcript'), ' ' || char(9, 10, 13))) > 0",
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def get_transcript_lengths(analysis_ids: List[int]) -> Dict[int, int]:
    """id анализа → длина текста переписки в знаках, без чтения самих текстов (для отбора в набор)."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return {}
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT a.id, length(json_extract(c.raw_data, '$.transcript')) FROM analyses a JOIN chats c ON a.chat_id = c.id "
            f"WHERE a.id IN ({','.join('?' * len(ids))}) AND c.raw_data IS NOT NULL AND json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text'",
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: int(r[1] or 0) for r in rows}


def get_transcripts(analysis_ids: List[int]) -> Dict[int, str]:
    """id анализа → текст переписки одним запросом (для счёта ответов по дням). Без текста — id нет в словаре."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return {}
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT a.id, json_extract(c.raw_data, '$.transcript') FROM analyses a JOIN chats c ON a.chat_id = c.id "
            f"WHERE a.id IN ({','.join('?' * len(ids))}) AND c.raw_data IS NOT NULL AND json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text'",
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: r[1] for r in rows if r[1] and r[1].strip()}


def get_reply_rows(operator_id: int = None, uploaded_by: int = None) -> List[Dict]:
    """Для времени ответа (services/reply_stats): число ответов и медиана каждой переписки вместе с её текстом.
    uploaded_by задан → только загрузки этого пользователя."""
    where, params = [], []
    if operator_id is not None:
        where.append("a.operator_id = ?")
        params.append(int(operator_id))
    if uploaded_by is not None:
        where.append("a.uploaded_by = ?")
        params.append(int(uploaded_by))
    metric = "CASE WHEN json_valid(a.metrics_json) THEN json_extract(a.metrics_json, '$.{}') END AS {}"
    with _db() as conn:
        rows = conn.execute(
            f"SELECT a.id, a.operator_id, a.created_at, a.text_updated_at, {metric.format('n', 'n')}, "
            f"{metric.format('median', 'median')}, CASE WHEN json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text' THEN json_extract(c.raw_data, '$.transcript') END AS transcript "
            "FROM analyses a LEFT JOIN chats c ON a.chat_id = c.id"
            + (" WHERE " + " AND ".join(where) if where else ""), params).fetchall()
    return [dict(r) for r in rows]


def chat_exists_for_operator(operator_id: int, file_hash: str) -> bool:
    """Check if operator already has an *active* report (chat + analysis) with this hash.
    This prevents duplicates. If only a chat without analysis remains (e.g. after incomplete delete),
    it will not block re-upload.
    """
    if not file_hash:
        return False
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT c.id
        FROM chats c
        JOIN analyses a ON c.id = a.chat_id
        WHERE c.operator_id = ? AND c.file_hash = ?
        LIMIT 1
    """, (operator_id, file_hash))
        exists = cur.fetchone() is not None
    return exists


def chats_by_hash(file_hash: str) -> List[Dict]:
    """Загруженные переписки с этим файлом: chat_id, analysis_id, operator_id, uploaded_by, raw_data,
    client_name, original_filename."""
    if not file_hash:
        return []
    with _db() as conn:
        rows = conn.execute("""
        SELECT c.id AS chat_id, a.id AS analysis_id, c.operator_id, a.uploaded_by, c.raw_data, cl.name AS client_name,
               c.original_filename
        FROM chats c JOIN analyses a ON a.chat_id = c.id LEFT JOIN clients cl ON cl.id = c.client_id
        WHERE c.file_hash = ?
        ORDER BY a.id
    """, (file_hash,)).fetchall()
    return [dict(r) for r in rows]


def update_chat_transcript(chat_id: int, transcript: str) -> None:
    """Новый текст переписки из того же файла (повторная загрузка): разбор остаётся,
    у разборов этой переписки ставим text_updated_at — в отчёте видно, что разбор старее текста."""
    now = datetime.now().isoformat()
    with _db() as conn:
        row = conn.execute("SELECT raw_data FROM chats WHERE id = ?", (int(chat_id),)).fetchone()
        try:
            raw = json.loads(row["raw_data"]) if row and row["raw_data"] else {}
        except Exception:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        raw["transcript"] = transcript
        conn.execute("UPDATE chats SET raw_data = ? WHERE id = ?", (json.dumps(raw, ensure_ascii=False), int(chat_id)))
        conn.execute("UPDATE analyses SET text_updated_at = ? WHERE chat_id = ?", (now, int(chat_id)))


def hash_exists_for_uploader(uploaded_by: int, file_hash: str) -> bool:
    """Загружал ли этот пользователь этот файл к ЛЮБОМУ оператору (строгий дедуп)."""
    if not file_hash or uploaded_by is None:
        return False
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.id
        FROM analyses a JOIN chats c ON a.chat_id = c.id
        WHERE a.uploaded_by = ? AND c.file_hash = ?
        LIMIT 1
    """, (uploaded_by, file_hash))
        exists = cur.fetchone() is not None
    return exists


def get_search_groups(uploaded_by: int = None) -> List[Dict]:
    """Лёгкая выборка для /search без raw_data: (оператор, этап, кто загрузил, загрузка) → число переписок.

    Нужна для списка операторов и размера группового отчёта; те же JOIN, что в списках анализов.
    """
    sql = """
        SELECT a.operator_id, o.name AS operator_name, COALESCE(a.stage, 2) AS stage, a.uploaded_by,
               a.batch_id, COUNT(*) AS n
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id"""
    args: list = []
    if uploaded_by is not None:
        sql += " WHERE a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " GROUP BY a.operator_id, o.name, COALESCE(a.stage, 2), a.uploaded_by, a.batch_id", args).fetchall()
    return [dict(r) for r in rows]


def get_search_corpus(uploaded_by: int = None, operator_id: int = None, stage: int = None) -> List[Dict]:
    """Переписки для поиска: анализ + транскрипт. uploaded_by задан → только загрузки этого пользователя."""
    sql = """
        SELECT a.id AS analysis_id, a.operator_id, a.stage, a.uploaded_by, a.batch_id, a.created_at,
               cl.name AS client_name, o.name AS operator_name, c.raw_data
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        WHERE 1=1"""
    args: list = []
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(operator_id)
    if stage is not None:
        sql += " AND COALESCE(a.stage, 2) = ?"
        args.append(int(stage))
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            t = (json.loads(d.pop("raw_data") or "{}") or {}).get("transcript")
        except Exception:
            t = None
        d["transcript"] = t if isinstance(t, str) else ""
        d["stage"] = d.get("stage") or 2
        out.append(d)
    return out


# Сохранён ли текст переписки (c — chats): raw_data.transcript — непустая строка.
# CASE, а не AND: в колонке SELECT SQLite вычисляет все части AND, и битый raw_data уронил бы запрос.
HAS_TEXT_SQL = """CASE WHEN c.raw_data IS NOT NULL AND json_valid(c.raw_data)
                    THEN json_type(c.raw_data, '$.transcript') = 'text'
                         AND length(trim(json_extract(c.raw_data, '$.transcript'), ' ' || char(9, 10, 13))) > 0
                    ELSE 0 END"""


def text_stamp(row: dict) -> str:
    """Отметка текста переписки: исход, определённый по другой отметке, устарел."""
    return str(row.get("text_updated_at") or row.get("created_at") or "")
