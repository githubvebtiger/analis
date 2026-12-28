"""Выборка диалогов с транскриптами из локальной базы для живого прогона вариантов."""
import sqlite3

conn = sqlite3.connect("data/analis.db")
conn.row_factory = sqlite3.Row
rows = conn.execute(
    """
    SELECT a.id AS aid, cl.name AS client, a.created_at,
           json_extract(c.raw_data, '$.transcript') AS t, c.message_count AS mc
    FROM analyses a JOIN chats c ON a.chat_id = c.id JOIN clients cl ON c.client_id = cl.id
    WHERE c.raw_data IS NOT NULL AND json_valid(c.raw_data)
      AND json_type(c.raw_data, '$.transcript') = 'text'
    ORDER BY a.created_at DESC
    """
).fetchall()
print("total with transcript:", len(rows))
for r in rows[:8]:
    t = r["t"] or ""
    first = t.splitlines()[0][:70] if t else ""
    print(r["aid"], "|", r["client"], "| mc=", r["mc"], "| len=", len(t), "|", first)