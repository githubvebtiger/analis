# Временный скан: где в анализах «оценки» (метрики/скоры), отбор лучших переписок.
import json
import sqlite3
import sys

db = sys.argv[1] if len(sys.argv) > 1 else "analis-database/analis.db"
con = sqlite3.connect(db)
cur = con.cursor()

row = cur.execute("select metrics_json, profiles_json from analyses where id = 45").fetchone()
for name, raw in zip(("metrics_json", "profiles_json"), row):
    if raw:
        try:
            d = json.loads(raw)
            print(f"== {name} keys: {list(d.keys()) if isinstance(d, dict) else type(d)}")
            print(json.dumps(d, ensure_ascii=False)[:600])
        except Exception as e:
            print(f"== {name}: parse err {e}; head: {raw[:200]}")
    else:
        print(f"== {name}: empty")

# есть ли поле с оценкой/скором где-то: пройдём по ключам всех metrics_json
keys = set()
for (mj,) in cur.execute("select metrics_json from analyses where metrics_json is not null"):
    try:
        d = json.loads(mj)
        if isinstance(d, dict):
            keys.update(d.keys())
    except Exception:
        pass
print("\n== all metrics keys:", sorted(keys))

# outcome_set_items: какие переписки в наборе
items = cur.execute("select analysis_id from outcome_set_items order by analysis_id").fetchall()
print("== outcome_set_items:", [r[0] for r in items])