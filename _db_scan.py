# Временный скан базы: таблицы, исходы, оценки, хвосты переписок.
import sqlite3
import sys

db = sys.argv[1] if len(sys.argv) > 1 else "data/analis.db"
con = sqlite3.connect(db)
cur = con.cursor()
tables = [r[0] for r in cur.execute("select name from sqlite_master where type='table'")]
print("tables:", tables)
for t in tables:
    cols = [r[1] for r in cur.execute(f"pragma table_info({t})")]
    n = cur.execute(f"select count(*) from {t}").fetchone()[0]
    print(f"\n== {t} rows={n} cols={cols}")

# candidate outcome/rating columns
for t in tables:
    cols = [r[1] for r in cur.execute(f"pragma table_info({t})")]
    interesting = [c for c in cols if any(k in c.lower() for k in
                 ("outcome", "result", "rate", "rating", "score", "status", "phase", "sale", "close"))]
    if interesting:
        print(f"\n-- {t} interesting cols: {interesting}")
        for c in interesting:
            rows = cur.execute(f"select {c}, count(*) from {t} group by {c} order by 2 desc limit 12").fetchall()
            print(f"   {c}: {rows}")