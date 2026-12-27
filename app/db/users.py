"""Пользователи сайта и их пароли."""
from datetime import datetime
from typing import Dict, List, Optional

from app.db.connection import _db
from app.security import verify_password as _verify_password, get_password_hash, needs_rehash


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return _verify_password(plain_password, hashed_password)


def create_user(username: str, password: str, role: str = "operator", operator_id: int = None) -> int:
    with _db() as conn:
        cur = conn.cursor()
        hashed = get_password_hash(password)
        cur.execute("""
        INSERT INTO users (username, hashed_password, role, operator_id, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (username, hashed, role, operator_id, datetime.now().isoformat()))
        uid = cur.lastrowid
    return uid


def update_user_password(user_id: int, new_password: str) -> None:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET hashed_password = ? WHERE id = ?",
            (get_password_hash(new_password), user_id),
        )


def rehash_user_password(user_id: int, plain_password: str) -> None:
    """Перехешировать пароль после успешного входа со старым форматом."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT hashed_password FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if row and needs_rehash(row["hashed_password"]):
            cur.execute(
                "UPDATE users SET hashed_password = ? WHERE id = ?",
                (get_password_hash(plain_password), user_id),
            )
            conn.commit()


def count_users() -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM users")
        n = cur.fetchone()[0] or 0
    return int(n)


def get_user_by_username(username: str) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE username = ?", (username,))
        row = cur.fetchone()
    return dict(row) if row else None


def get_user_by_id(user_id: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def list_users_brief() -> List[Dict]:
    """Все пользователи для управления паролями (без хешей)."""
    with _db() as conn:
        rows = conn.execute("""
        SELECT u.id, u.username, u.role, u.operator_id, u.seller_base, u.created_at, o.name AS operator_name
        FROM users u LEFT JOIN operators o ON o.id = u.operator_id
        ORDER BY CASE WHEN u.role = 'admin' THEN 0 ELSE 1 END, u.username COLLATE NOCASE
    """).fetchall()
    return [dict(r) for r in rows]


def set_user_seller_base(user_id: int, on: bool) -> None:
    with _db() as conn:
        conn.execute("UPDATE users SET seller_base = ? WHERE id = ?", (1 if on else 0, int(user_id)))
