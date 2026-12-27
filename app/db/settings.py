"""Настройки приложения, тексты скриптов, учёт расходов на ИИ."""
from datetime import datetime
from typing import Dict, List, Optional

from app.db.connection import _db, get_conn


def list_scripts(stage: int = None) -> List[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        if stage is None:
            cur.execute("SELECT * FROM scripts ORDER BY stage, id")
        else:
            cur.execute("SELECT * FROM scripts WHERE stage = ? ORDER BY id", (stage,))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def add_script(stage: int, title: str, text: str) -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO scripts (stage, title, text, created_at) VALUES (?, ?, ?, ?)",
                    (stage, title, text, datetime.now().isoformat()))
        sid = cur.lastrowid
    return sid


def delete_script(script_id: int) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM scripts WHERE id = ?", (script_id,))


def add_llm_usage(model: str, purpose: str, analysis_id: int = None, operator_id: int = None, stage: int = None,
                  input_tokens: int = 0, output_tokens: int = 0, cache_creation_tokens: int = 0,
                  cache_read_tokens: int = 0, ok: bool = True, run_id: str = None) -> None:
    conn = get_conn()
    try:
        # Учёт не должен тормозить разбор: при занятой БД ждём недолго, дальше — ошибка в лог
        conn.execute("PRAGMA busy_timeout=3000")
        if analysis_id and (operator_id is None or stage is None):
            # Воркер знает только переписку — оператора и этап берём из неё
            row = conn.execute("SELECT operator_id, stage FROM analyses WHERE id = ?", (analysis_id,)).fetchone()
            if row:
                operator_id = operator_id if operator_id is not None else row["operator_id"]
                stage = stage if stage is not None else row["stage"]
        conn.execute(
            "INSERT INTO llm_usage (created_at, model, purpose, analysis_id, operator_id, stage, input_tokens, "
            "output_tokens, cache_creation_tokens, cache_read_tokens, ok, run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), model, purpose, analysis_id, operator_id, stage,
             input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, 1 if ok else 0, run_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_llm_usage_rows(since: str = None, purpose: str = None, stage: int = None) -> List[Dict]:
    """Строки учёта (с именем оператора) начиная с since (ISO), по желанию — по назначению и этапу."""
    sql = ("SELECT u.*, o.name AS operator_name FROM llm_usage u "
           "LEFT JOIN operators o ON o.id = u.operator_id WHERE 1=1")
    args: list = []
    if since:
        sql += " AND u.created_at >= ?"
        args.append(since)
    if purpose:
        sql += " AND u.purpose = ?"
        args.append(purpose)
    if stage is not None:
        sql += " AND u.stage = ?"
        args.append(int(stage))
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY u.id", args).fetchall()]
    return rows


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with _db() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: Optional[str]) -> None:
    """Записать настройку; None — удалить."""
    with _db() as conn:
        if value is None:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        else:
            conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def swap_setting(key: str, expected: Optional[str], value: str) -> bool:
    """Записать настройку, только если сейчас там expected (None — записи нет). Проверка и запись — в одной
    транзакции BEGIN IMMEDIATE: из двух воркеров одновременно выиграет один. → удалось ли."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        if (row["value"] if row else None) != expected:
            return False
        conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
    return True
