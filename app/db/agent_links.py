"""Ссылки-пропуска для ИИ-агентов (services/agent_access.py). Сам ключ не хранится — только его sha256."""
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.db.connection import _db

KEEP_DAYS = 30      # сколько дней недействующие пропуска ещё видны в списке


def add_agent_link(token_hash: str, title: str, created_by: int, expires_at: str, operator_id: int = None,
                   with_texts: bool = False) -> int:
    now = datetime.now()
    with _db() as conn:
        old = (now - timedelta(days=KEEP_DAYS)).isoformat()
        conn.execute("DELETE FROM agent_links WHERE expires_at < ?", (old,))
        cur = conn.execute(
            "INSERT INTO agent_links (token_hash, title, operator_id, with_texts, created_by, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (token_hash, title, operator_id, int(bool(with_texts)), created_by, now.isoformat(), expires_at))
        return cur.lastrowid


def find_agent_link(token_hash: str) -> Optional[Dict]:
    with _db() as conn:
        row = conn.execute("SELECT * FROM agent_links WHERE token_hash = ?", (token_hash,)).fetchone()
    return dict(row) if row else None


def list_agent_links() -> List[Dict]:
    with _db() as conn:
        rows = conn.execute(
            "SELECT l.id, l.title, l.operator_id, l.with_texts, l.created_by, l.created_at, l.expires_at, l.revoked_at, "
            "l.last_used_at, l.uses, o.name AS operator_name, u.username AS created_by_name FROM agent_links l "
            "LEFT JOIN operators o ON o.id = l.operator_id LEFT JOIN users u ON u.id = l.created_by "
            "ORDER BY l.id DESC").fetchall()
    return [dict(r) for r in rows]


def revoke_agent_link(link_id: int) -> bool:
    with _db() as conn:
        return conn.execute("UPDATE agent_links SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                            (datetime.now().isoformat(), int(link_id))).rowcount > 0


def touch_agent_link(link_id: int) -> None:
    with _db() as conn:
        conn.execute("UPDATE agent_links SET last_used_at = ?, uses = uses + 1 WHERE id = ?",
                     (datetime.now().isoformat(), int(link_id)))


def get_agent_rows(operator_id: int = None) -> List[Dict]:
    """Переписки для раздела агента, новые первыми: цифры и разбор ИИ, без текста переписки."""
    sql = """SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.batch_id, a.created_at,
                    COALESCE(a.stage, 2) AS stage, COALESCE(a.interim, 0) AS interim, a.parsed_messages,
                    a.metrics_json, a.llm_qualitative_json
             FROM analyses a JOIN chats c ON c.id = a.chat_id JOIN clients cl ON cl.id = c.client_id
             JOIN operators o ON o.id = a.operator_id"""
    args = []
    if operator_id is not None:
        sql += " WHERE a.operator_id = ?"
        args.append(int(operator_id))
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]
