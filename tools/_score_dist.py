"""Распределение оценок: stage × ключи внутри data."""
import json
import sqlite3
from collections import Counter

con = sqlite3.connect("data/analis.db")
rows = con.execute(
    "SELECT stage, llm_qualitative_json, qualitative_json FROM analyses"
).fetchall()

dist = {}
n_seen = 0
for stage, l, q0 in rows:
    raw = l or q0
    if not raw:
        continue
    try:
        q = json.loads(raw)
    except Exception:
        continue
    d = q.get("data") if isinstance(q, dict) else None
    if not isinstance(d, dict):
        continue
    n_seen += 1
    for k, v in d.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            dist.setdefault((stage, k), Counter())[int(round(v))] += 1
        elif isinstance(v, dict):
            for k2, v2 in v.items():
                if isinstance(v2, (int, float)) and not isinstance(v2, bool):
                    dist.setdefault((stage, f"{k}.{k2}"), Counter())[int(round(v2))] += 1

print(f"разобрано {n_seen} из {len(rows)}")
for (stage, k), c in sorted(dist.items(), key=lambda x: (str(x[0][0]), x[0][1])):
    total = sum(c.values())
    mean = sum(b * n for b, n in c.items()) / total
    hist = " ".join(f"{b}:{n}" for b, n in sorted(c.items()))
    print(f"stage={stage} {k:20s} n={total:3d} mean={mean:.1f}  {hist}")