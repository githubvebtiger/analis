# Временный скан: курируемый batch, его переписки, оценки ai_feedback.
import sqlite3
import sys

db = sys.argv[1] if len(sys.argv) > 1 else "analis-database/analis.db"
con = sqlite3.connect(db)
cur = con.cursor()

curated = cur.execute("select batch_id, title, curated from batch_titles where curated = 1").fetchall()
print("== curated batches:", curated)
for bid, title, _ in curated:
    rows = cur.execute(
        "select a.id, c.original_filename, a.outcome_ai from analyses a join chats c on c.id=a.chat_id "
        "where a.batch_id = ? order by a.id", (bid,)).fetchall()
    print(f"== batch {bid} '{title}': {len(rows)} analyses")
    for r in rows:
        print("   ", r)

n = cur.execute("select count(*) from ai_feedback").fetchone()[0]
print("== ai_feedback rows:", n)
rows = cur.execute("select analysis_id, item_type, status, comment from ai_feedback limit 10").fetchall()
for r in rows:
    print("   ", r)