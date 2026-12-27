"""Операторы: список, создание, общая статистика, удаление со всеми данными."""
import json
from datetime import datetime
from typing import Dict, List, Optional

from app.db.connection import _db, get_conn
from app.db.uploads import _prune_batch_titles


def get_all_operators(include_hidden: bool = False) -> List[Dict]:
    """Список операторов (id, name) для выбора при загрузке. Скрытые — не показываем."""
    with _db() as conn:
        cur = conn.cursor()
        if include_hidden:
            cur.execute("SELECT id, name, COALESCE(hidden,0) AS hidden FROM operators ORDER BY name COLLATE NOCASE")
        else:
            cur.execute("SELECT id, name FROM operators WHERE COALESCE(hidden,0)=0 ORDER BY name COLLATE NOCASE")
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def get_operator_by_id(operator_id: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM operators WHERE id = ?", (operator_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def get_operator_by_name(name: str) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM operators WHERE name = ?", (name,))
        row = cur.fetchone()
    return dict(row) if row else None


def ensure_operator(name: str) -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("INSERT OR IGNORE INTO operators (name, created_at) VALUES (?, ?)", (name, datetime.now().isoformat()))
        cur.execute("SELECT id FROM operators WHERE name = ?", (name,))
        row = cur.fetchone()
    return row["id"]


def get_operator_overall_stats(operator_id: int, uploaded_by: int = None) -> Dict:
    """Сводная статистика оператора по всем его перепискам (для кабинета).

    Медиана — по методичке медиана по-переписочных медиан (в секундах).
    Коэффициент — по суммарным символам (символы оператора / символы клиента).
    uploaded_by задан → учитываются только загрузки этого пользователя.
    """
    import statistics as _st
    with _db() as conn:
        cur = conn.cursor()
        _sql = """
        SELECT
            CAST(json_extract(metrics_json, '$.median') AS REAL) AS median,
            CAST(json_extract(metrics_json, '$.n')      AS INTEGER) AS n,
            CAST(json_extract(metrics_json, '$.chars_op') AS INTEGER) AS chars_op,
            CAST(json_extract(metrics_json, '$.chars_cl') AS INTEGER) AS chars_cl,
            llm_qualitative_json, COALESCE(interim, 0) AS interim
        FROM analyses WHERE operator_id = ?
    """
        _params = [operator_id]
        if uploaded_by is not None:
            _sql += " AND uploaded_by = ?"
            _params.append(uploaded_by)
        cur.execute(_sql, _params)
        rows = cur.fetchall()

    medians = [r["median"] for r in rows if r["median"] is not None]
    op_chars = sum((r["chars_op"] or 0) for r in rows)
    cl_chars = sum((r["chars_cl"] or 0) for r in rows)
    total_n = sum((r["n"] or 0) for r in rows)
    scores = []
    for r in rows:
        try:
            q = json.loads(r["llm_qualitative_json"] or "{}")
            data = q.get("data") or {}
            if data.get("overall") is not None:
                scores.append(float(data["overall"]))
        except Exception:
            pass
    return {
        "overall_median_seconds": _st.median(medians) if medians else None,
        "overall_ratio": (op_chars / cl_chars) if cl_chars > 0 else None,
        "total_op_chars": op_chars,
        "total_cl_chars": cl_chars,
        "total_n": total_n,
        "reports": len(rows),
        "avg_ai_score": (sum(scores) / len(scores)) if scores else None,
        "n_ai_scores": len(scores),
        "n_interim": sum(1 for r in rows if r["interim"]),
    }


def get_overall_stats_all(uploaded_by: int = None) -> Dict:
    """Сводная статистика по анализам. uploaded_by задан → только загрузки
    этого пользователя (для изоляции отчётов между админами)."""
    import statistics as _st
    with _db() as conn:
        cur = conn.cursor()
        _sql = """
        SELECT
            CAST(json_extract(metrics_json, '$.median') AS REAL) AS median,
            CAST(json_extract(metrics_json, '$.n')      AS INTEGER) AS n,
            CAST(json_extract(metrics_json, '$.chars_op') AS INTEGER) AS chars_op,
            CAST(json_extract(metrics_json, '$.chars_cl') AS INTEGER) AS chars_cl
        FROM analyses
    """
        _params = []
        if uploaded_by is not None:
            _sql += " WHERE uploaded_by = ?"
            _params.append(uploaded_by)
        cur.execute(_sql, _params)
        rows = cur.fetchall()
    medians = [r["median"] for r in rows if r["median"] is not None]
    op_chars = sum((r["chars_op"] or 0) for r in rows)
    cl_chars = sum((r["chars_cl"] or 0) for r in rows)
    return {
        "overall_median_seconds": _st.median(medians) if medians else None,
        "overall_ratio": (op_chars / cl_chars) if cl_chars > 0 else None,
        "total_op_chars": op_chars,
        "total_cl_chars": cl_chars,
        "total_n": sum((r["n"] or 0) for r in rows),
        "reports": len(rows),
    }


def delete_operator(operator_id: int) -> bool:
    """Удалить оператора и все связанные данные:
    - analyses
    - chats
    - clients
    - users (логины операторов)
    - llm_group_summaries / llm_group_history / llm_group_qa / llm_conclusions
    - сам оператор
    Только админ может вызывать.
    Возвращает True если оператор существовал и был удалён.
    """
    conn = get_conn()
    cur = conn.cursor()

    try:
        # Проверим существование
        cur.execute("SELECT 1 FROM operators WHERE id = ?", (operator_id,))
        existed = cur.fetchone() is not None

        if not existed:
            conn.commit()
            return False

        # Удаляем в правильном порядке (нет FK, но чтобы избежать сирот)
        cur.execute("DELETE FROM chat_comparisons WHERE lo_id IN (SELECT id FROM analyses WHERE operator_id = ?) "
                    "OR hi_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id, operator_id))
        cur.execute("DELETE FROM outcome_set_items WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_tags WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_base_notes WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM analyses WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM chats WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM clients WHERE operator_id = ?", (operator_id,))
        # Наборы удаляемых пользователей остаются без владельца: id пользователя могут выдать заново
        cur.execute("UPDATE outcome_sets SET owner_id = NULL WHERE owner_id IN (SELECT id FROM users WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM users WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_group_summaries WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_group_history WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_group_qa WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_conclusions WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM ai_feedback WHERE operator_id = ?", (operator_id,))
        _prune_batch_titles(conn)
        cur.execute("DELETE FROM operators WHERE id = ?", (operator_id,))

        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()
