"""Проба правил разметки v3 на нескольких переписках. В базу продажника НЕ пишет.
  без ключей — показать, какие переписки войдут и сколько это стоит (бесплатно, ИИ не вызывается);
  --pay      — сделать платные запросы (не больше MAX_CHATS), ответы сложить в data/trial_v3.json (его читает только код).
Печатает только номера, коды пунктов и счётчики — ни текстов, ни цитат, ни имён."""
import json, os, sys, threading
from collections import Counter
CODE = os.environ["CODE"]                          # папка с черновиком правил
LIVE = "/root/analis"
os.environ["ANALIS_DB_PATH"] = f"{LIVE}/data/analis.db"
sys.path.insert(0, CODE)
from dotenv import load_dotenv
load_dotenv(f"{LIVE}/.env")
from app.db import get_analysis_by_id, get_chat_transcript, get_conn
from app.services import seller_base as B, seller_tags as S, seller_taxonomy as T
from app.services.llm_usage import llm_context, avg_run_cost
assert T.TAXONOMY_VERSION == 3 and S.__file__.startswith(CODE), "не тот код"
MAX_CHATS, OUT = 10, f"{LIVE}/data/trial_v3.json"    # {"ids": {номер: группа}, "chats": {номер: ответы}}
WATCH = ("e_goals", "e_no_argument", "e_missed_signal", "e_legend")

def pick(cs):
    """Поровну: спорные «цели», расхождения по легенде и сигналам, и две обычные — проверить, что там ничего не ломается."""
    st = lambda c, k: c["items"][k]["state"]
    has = lambda c, k: bool(c["data"].get(k))
    talk = lambda c: c["metrics"].get("chars_client") or 0
    order = sorted(cs, key=lambda c: c["id"])
    groups = [("цели", 3, [c for c in sorted(order, key=talk, reverse=True) if st(c, "e_goals") == "yes"]),
              ("легенда", 3, [c for c in order if has(c, "legend_slips") and st(c, "e_legend") != "yes"]),
              ("сигнал", 2, [c for c in order if has(c, "missed_signals") and "yes" not in (st(c, "e_missed_signal"), st(c, "e_no_argument"))]),
              ("обычная", 2, [c for c in order if all(st(c, k) == "no" for k in WATCH) and not has(c, "legend_slips") and not has(c, "missed_signals")])]
    out, ops = {}, Counter()
    for name, n, rows in groups:
        for _ in range(n):
            left = [c for c in rows if c["id"] not in out]
            if not left:
                break
            c = min(left, key=lambda x: ops[x["operator_id"]])       # по возможности разные продажники
            out[c["id"]], ops[c["operator_id"]] = (name, c), ops[c["operator_id"]] + 1
    return out

done = json.load(open(OUT)) if os.path.exists(OUT) else {"ids": {}, "chats": {}}
allc = {c["id"]: c for c in B._load(None)}
# список переписок закрепляется при первой оплате: повторный запуск не возьмёт (и не оплатит) другие
chosen = ({int(i): (n, allc[int(i)]) for i, n in done["ids"].items() if int(i) in allc} if done["ids"] else
          pick([c for c in allc.values() if c["tag_state"]["code"] == "done"]))
conn = get_conn(); conn.row_factory = __import__("sqlite3").Row
rows = [dict(r) for r in conn.execute("SELECT * FROM llm_usage WHERE purpose IN ('seller_tag','seller_check') AND model = ?", (S.tag_model(),))]
conn.close()
price = sum(avg_run_cost([r for r in rows if r["purpose"] == p])[0] or 0 for p in ("seller_tag", "seller_check"))
print(f"переписок {len(chosen)}: {dict(Counter(n for n, _ in chosen.values()))}, продажников {len({c['operator_id'] for _, c in chosen.values()})}; "
      f"модель {S.tag_model()}; примерно ${price * len(chosen):.2f} (по ${price:.3f})")
if "--pay" not in sys.argv:
    print("ИИ не вызывался."); sys.exit()
assert len(chosen) <= MAX_CHATS and os.environ.get("ANTHROPIC_API_KEY")
lock = threading.Lock()

def save():
    tmp = OUT + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f: json.dump(done, f, ensure_ascii=False)
    os.replace(tmp, OUT)

def keep(aid, **kw):                               # каждый оплаченный ответ — сразу на диск
    with lock:
        done["chats"].setdefault(str(aid), {}).update(kw); save()

done["ids"] = {str(i): n for i, (n, _) in chosen.items()}; save()

def one(aid):
    a = get_analysis_by_id(aid); tx = get_chat_transcript(aid) or ""
    ph, interim, rev = S._phases_of(a), bool(a.get("interim")), S.review_of(S._data_of(a)); na = T.code_na(ph, interim)
    block = S.transcript_block(tx, ph, interim)
    try:
        with llm_context(analysis_id=aid, operator_id=a.get("operator_id"), stage=2):
            tag = (done["chats"].get(str(aid)) or {}).get("tag")
            if not tag:
                tag = S._ask_tag(block, S.tag_model())
                if not S._items(tag):
                    print("пустой ответ", aid); return      # до платной проверки
                keep(aid, tag=tag)
            check = S._ask_check(block, S._check_task(tag, na, rev), S.tag_model())
            keep(aid, check=check, review=rev, phases=ph)
        keep(aid, result=S.merge(tag, check, tx, a.get("client_name") or "", na, rev))
    except Exception as e:
        print("ошибка", aid, type(e).__name__)

todo = [i for i in chosen if "check" not in (done["chats"].get(str(i)) or {})]   # повторный запуск не платит второй раз
if todo:
    one(todo[0])                                   # первый — один: прогревает общий кэш правил
    sem = threading.Semaphore(4)
    def lim(i):
        with sem: one(i)
    ts = [threading.Thread(target=lim, args=(i,)) for i in todo[1:]]
    [t.start() for t in ts]; [t.join() for t in ts]
moves = Counter()
for aid, (name, c) in chosen.items():
    new = (done["chats"].get(str(aid)) or {}).get("result")
    if not new: print(aid, name, "нет ответа"); continue
    old = json.loads(c["tag"]["result_json"])      # прежний ответ ИИ, без ручных отметок
    d = [(k, a, b) for k in T.AI_CODES for a, b in [((old.get(k) or {}).get("state"), (new.get(k) or {}).get("state"))] if a != b]
    moves.update(d); print(aid, name, d or "без изменений")
print("итого изменений:", *[f"{k}: {a}→{b} ×{n}" for (k, a, b), n in sorted(moves.items(), key=str)], sep="\n  ")
