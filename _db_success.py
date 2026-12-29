# Временный скан: исходы анализов, отбор «закрытых» переписок, формат raw_data.
import json
import sqlite3
import sys

db = sys.argv[1] if len(sys.argv) > 1 else "analis-database/analis.db"
con = sqlite3.connect(db)
cur = con.cursor()

outs = {}
for aid, oai, ou, fname in cur.execute(
        "select a.id, a.outcome_ai, a.outcome_user, c.original_filename "
        "from analyses a join chats c on c.id = a.chat_id"):
    key = None
    for raw in (oai, ou):
        if raw:
            try:
                key = json.loads(raw).get("outcome")
            except Exception:
                key = raw
            if key:
                break
    outs.setdefault(key, []).append((aid, fname))
print("== outcomes:")
for k, v in sorted(outs.items(), key=lambda kv: -len(kv[1])):
    print(f"  {k}: {len(v)} -> {v[:8]}")

# формат raw_data одной переписки
row = cur.execute("select raw_data from chats where id = 45").fetchone()
if row:
    raw = row[0]
    print("\n== raw_data chat 45 type:", type(raw), "len:", len(raw or ""))
    print((raw or "")[:400])