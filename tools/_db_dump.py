"""Полный текст транскрипта одного диалога из локальной базы."""
import sqlite3
import sys

aid = int(sys.argv[1]) if len(sys.argv) > 1 else 12
conn = sqlite3.connect("data/analis.db")
row = conn.execute(
    "SELECT json_extract(c.raw_data, '$.transcript') FROM analyses a "
    "JOIN chats c ON a.chat_id = c.id WHERE a.id = ?", (aid,)
).fetchone()
print(row[0] if row and row[0] else "(пусто)")