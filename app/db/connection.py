"""Соединение с базой. Путь к файлу — app.db.DB_PATH (один на всё приложение)."""
import sqlite3
from contextlib import contextmanager

from app import db


def get_conn():
    conn = sqlite3.connect(str(db.DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def _db():
    """Соединение на время блока: успех → commit (если была запись), исключение → rollback, всегда close."""
    conn = get_conn()
    try:
        yield conn
        if conn.in_transaction:
            conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
