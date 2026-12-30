"""База продажника: итог по пункту (ручная > код > ИИ), доли среди «был повод», статусы, данные страниц.
Здесь ИИ не зовётся — всё считается при открытии страницы."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from typing import Dict, List, Optional

from app import errors
from app.terms import human_terms
from app.services import outcomes as O
from app.services import seller_progress as P
from app.services import seller_taxonomy as T
from app.services.analyses_filter import upload_key
from app.services.llm_analysis import scale_era
from app.services.reply_stats import ref_day, safe_chat_replies
from src.reply_pool import pool

logger = logging.getLogger(__name__)

# Статусы пунктов — services/seller_progress.py (начало / недавно / сейчас по всей истории загрузок)
MIN_APPLICABLE = P.LIKELY_N        # «частая ошибка» в списке продажников — от стольких переписок с поводом
# «не размечено» в выводе ИИ — только эти коды (no_text, no_messages, analysis_newer — не в счёт)
UNTAGGED_CODES = ("none", "error", "interrupted", "running", "stale_text")
SCORE_KEYS = ("emotion", "human", "reactions", "balance", "finale", "sale")
# названия фаз продажника — как в отчётах («Ф2 · доверие и цели»)
PHASE_RU = {2: "доверие и цели", 3: "возражения", 4: "желание купить"}
SCORE_RU = {"emotion": "Эмоции", "human": "Человечность", "reactions": "Реакции", "balance": "Баланс",
            "finale": "Финал", "sale": "Продажа"}
COST_PER_CHAT, COST_PER_NOTE = 0.18, 0.05     # оценка для подтверждений, $ (описание, раздел «Цена»)


def _j(raw):
    try:
        v = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return v


def ai_data(row: dict) -> dict:
    q = _j(row.get("llm_qualitative_json"))
    d = q.get("data") if isinstance(q, dict) else None
    return d if isinstance(d, dict) else {}


def chat_items(row: dict, tag: Optional[dict], overrides: Optional[dict], rem: Optional[dict]) -> Dict[str, dict]:
    """Итог по каждому пункту справочника для одной переписки.
    state: yes | no | na | disputed | untagged; source: user | code | ai | ''."""
    data = ai_data(row)
    na = T.code_na(data.get("phases"), bool(row.get("interim")))
    res = _j((tag or {}).get("result_json"))
    res = res if isinstance(res, dict) else {}
    out: Dict[str, dict] = {}
    for it in T.ITEMS:
        c = it["code"]
        r = res.get(c) if isinstance(res.get(c), dict) else {}
        if c == "e_reminders":
            errs = (rem or {}).get("errors") or []
            e = {"state": "na" if rem is None else ("yes" if errs else "no"), "source": "code", "v": it["v"],
                 "quote": "; ".join(f"{x['label']} — {', '.join(x['when'])}" for x in errs)}
        elif c in na:
            e = {"state": "na", "source": "code", "v": it["v"]}
        elif r.get("state") in ("yes", "no", "na", "disputed"):
            e = {"state": r["state"], "source": "ai", "v": r.get("v") or 1, "quote": r.get("quote") or "",
                 "why": r.get("why") or "", "check_note": r.get("check_note") or ""}
        else:
            # skipped — ИИ не ответил по пункту: v помнит, что спрашивали; None — пункта при разметке ещё не было
            e = {"state": "untagged", "source": "", "v": r.get("v") if r.get("state") == "skipped" else None}
        ov = (overrides or {}).get(c)
        if ov in ("yes", "no", "na"):
            e = dict(e, state=ov, source="user", ai_state=e["state"])
        out[c] = e
    return out


def _avg(xs, nd=1):
    xs = [float(x) for x in xs if isinstance(x, (int, float)) and math.isfinite(x)]   # в старых строках бывает Infinity
    return round(sum(xs) / len(xs), nd) if xs else None


def upload_stats(chats: List[dict]) -> dict:
    """chats — [{items, data, metrics, outcome (effective), interim, script}] одной загрузки."""
    items = {}
    for it in T.ITEMS:
        c = it["code"]
        sts = [ch["items"][c] for ch in chats]
        yes = sum(1 for s in sts if s["state"] == "yes")
        app = sum(1 for s in sts if s["state"] in ("yes", "no"))
        vs = sorted({s["v"] for s in sts if s["state"] in ("yes", "no") and s["source"] == "ai" and s.get("v")})
        items[c] = {"yes": yes, "applicable": app, "pct": round(yes * 100 / app) if app else None,
                    "disputed": sum(1 for s in sts if s["state"] == "disputed"),
                    "untagged": sum(1 for s in sts if s["state"] == "untagged"),
                    "versions": vs, "old": bool(vs) and vs != [it["v"]]}
    datas = [ch["data"] for ch in chats]
    scored = [d for d in datas if isinstance(d.get("scores"), dict)]
    scales = {scale_era(d) for d in scored}
    ph = [d.get("phases") if isinstance(d.get("phases"), dict) else {} for d in datas]
    reached = [p.get("reached") if isinstance(p.get("reached"), int) else 0 for p in ph]
    n = len(chats)
    oc = [ch["outcome"] for ch in chats]
    metrics = [ch["metrics"] or {} for ch in chats]
    return {
        "n": n, "interim": sum(1 for ch in chats if ch["interim"]), "items": items,
        "scale": scales.pop() if len(scales) == 1 else ("mixed" if scales else "none"),
        "overall": _avg(d.get("overall") for d in scored),
        "chance": _avg(d.get("continuation_chance") for d in scored),
        "scores": {k: _avg((d.get("scores") or {}).get(k) for d in scored) for k in SCORE_KEYS},
        "reach": {k: sum(1 for r in reached if r >= k) for k in (2, 3, 4)},
        "achieved": {k: sum(1 for p in ph if isinstance(p.get(f"f{k}"), dict) and p[f"f{k}"].get("status") == "achieved")
                     for k in (2, 3, 4)},
        "reach_f4_pct": round(sum(1 for r in reached if r >= 4) * 100 / n) if n else None,
        "outcomes": {k: sum(1 for e in oc if e.get("state") == "ok" and e.get("outcome") == k) for k in O.OUTCOMES},
        "reminders_pct": items["e_reminders"]["pct"],
        "reply": pool(ch.get("replies") for ch in chats),       # время ответа — по всем ответам сразу
        "ratio": _avg(m.get("ratio_operator_over_client") for m in metrics),
        # доля 0..1, шаблон показывает её в процентах — округлять до 1 знака нельзя (0.149 → 0.1)
        "script": _avg(((ch["script"] or {}).get("copied") for ch in chats if ch.get("script")), nd=3),
    }


def _scales_ok(sa, sb, key: str) -> bool:
    """Можно ли сравнивать средние key между статистиками со шкалами sa и sb (upload_stats()["scale"]).
    Строгая шкала продажника меняет баллы, но не «готовность купить»: её между new и strict сравниваем."""
    if key == "chance" and {sa, sb} <= {"new", "strict"}:
        return True
    return sa == sb and sa not in ("mixed", "none")


def score_delta(a: dict, b: dict, key: str) -> dict:
    """Изменение средней оценки А → Б; разные шкалы — без числа, с пометкой. Оценок нет у обеих — без пометки."""
    if a.get("scale") == "none" and b.get("scale") == "none":
        return {"delta": None, "note": ""}
    if not _scales_ok(a.get("scale"), b.get("scale"), key):
        return {"delta": None, "note": "разные шкалы оценок — пересоздайте разборы старой загрузки"}
    va, vb = a.get(key), b.get(key)
    if va is None or vb is None:
        return {"delta": None, "note": ""}
    return {"delta": round(vb - va, 1), "note": ""}


_NUMS_LEAD = re.compile(r"^\s*Было\s+\d+\s+из\s+\d+[^.!?]*?загрузк[^.!?]*[.!?]\s+(?=\S)", re.I)


def point_advice(text: str) -> str:
    """Текст пункта вывода ИИ без первого предложения с цифрами («Было 2 из 6 (загрузка 1), стало …, похоже, хуже.»):
    на странице цифры и статус стоят рядом. Нет такого вступления — текст как есть."""
    return _NUMS_LEAD.sub("", text, count=1) or text


_STAGE_CODE = re.compile(r"(?<!\w)([Дд])о\s+(?:(?:фазы|этапа)\s+)?Ф4(?!\w)")


def human_stages(text: str) -> str:
    """«дошли до Ф4» → «дошли до желания купить»: фаза словами, как на странице. Старые выводы ИИ писали код."""
    return human_terms(_STAGE_CODE.sub(r"\1о желания купить", text)) if isinstance(text, str) else text


def note_src(ups: List[dict], j: int) -> str:
    """Отметка входа вывода ИИ по загрузке j: итоговые отметки этой и всех прошлых загрузок (вывод смотрит всю историю).
    Порядок «новая, прошлая, …» и пустая прошлая у первой — как у прежней отметки по двум загрузкам: выводы,
    написанные по двум загрузкам, не становятся «устаревшими» от смены формулы. Исходы не входят (их правят вручную)."""
    def part(chats):
        return sorted((ch["id"], c, e["state"]) for ch in chats for c, e in ch["items"].items()
                      if e["state"] in ("yes", "no", "na", "disputed"))
    parts = [part(ups[k]["chats"]) for k in range(j, -1, -1)] + ([[]] if j == 0 else [])
    raw = json.dumps(parts, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _load(operator_id: Optional[int]) -> List[dict]:
    """Переписки продажника(ов) с итогом по пунктам и всем нужным для страницы."""
    from app.db import get_seller_overrides, get_seller_rows, get_seller_tags, get_transcripts, list_scripts
    from src.reminders import reminders as reminders_of
    from src.script_match import script_usage
    rows = get_seller_rows(operator_id)
    ids = [r["id"] for r in rows]
    tags, ovs, texts = get_seller_tags(ids), get_seller_overrides(ids), get_transcripts(ids)
    scripts = [x["text"] for x in list_scripts(2)]
    out = []
    for r in rows:
        text = texts.get(r["id"])
        ref = ref_day(r.get("created_at"), r.get("text_updated_at"))
        fa = _j(r.get("full_analysis_json")) or {}
        res = fa.get("results") if isinstance(fa, dict) else None
        # Один текст — одна переписка (как report_view.attach_daily): общий текст на несколько переписок
        # в старых строках — ни метрик, ни напоминаний, ни скрипта
        one = isinstance(res, list) and len(res) == 1 and isinstance(res[0], dict)
        metrics = (res[0].get("metrics") or {}) if one else {}
        rem = script = None
        if text and one:
            try:
                rem = reminders_of(text, ref)
            except Exception:
                logger.exception("seller base: reminders failed for analysis %s", r["id"])
            if scripts:
                try:
                    script = script_usage(text, scripts)
                except Exception:
                    logger.exception("seller base: script usage failed for analysis %s", r["id"])
        tag = tags.get(r["id"])
        out.append({
            "id": r["id"], "row": r, "batch_id": upload_key(r), "operator_id": r["operator_id"],
            "operator_name": r.get("operator_name") or "Без имени", "client_name": r.get("client_name") or "Без имени",
            "created_at": r.get("created_at"), "interim": bool(r.get("interim")), "data": ai_data(r), "metrics": metrics,
            "replies": safe_chat_replies(text if one else None, ref, metrics.get("n_response"),
                                         metrics.get("median_response_seconds"), r["id"]),
            "outcome": O.effective(r), "script": script,
            "items": chat_items(r, tag, ovs.get(r["id"]), rem), "tag": tag, "tag_state": tag_state(r, tag),
        })
    return out


def tag_state(row: dict, tag: Optional[dict]) -> dict:
    """Состояние разметки переписки для страницы: code и подпись."""
    from app.db import INTERIM_CHANGED_SRC, text_stamp
    if not row.get("has_text", 1):
        return {"code": "no_text", "label": "Нет текста"}
    if not tag or (not tag.get("status") and not tag.get("result_json")):
        return {"code": "none", "label": "Не размечено"}
    if tag.get("status") in ("queued", "running"):
        return {"code": "interrupted", "label": errors.SELLER_TAG_INTERRUPTED} if tag.get("dead") else \
               {"code": "running", "label": "Размечается"}
    if tag.get("status") == "error":
        if tag.get("error") == errors.SELLER_NO_MESSAGES:
            return {"code": "no_messages", "label": errors.SELLER_NO_MESSAGES}
        return {"code": "error", "label": tag.get("error") or errors.AI_INTERNAL}
    if tag.get("src") == INTERIM_CHANGED_SRC:
        return {"code": "stale_text", "label": "Отметка «ещё идёт» изменилась после разметки"}
    if tag.get("src") != text_stamp(row):
        return {"code": "stale_text", "label": "Текст обновлён после разметки"}
    if (_j(tag.get("phases_json")) or {}) != (ai_data(row).get("phases") or {}):
        return {"code": "analysis_newer", "label": "Разбор пересоздан после разметки"}
    return {"code": "done", "label": "Размечено"}


def rules_changed(chat: dict) -> bool:
    """Размечена по старому описанию какого-то пункта, или в справочнике появился пункт, которого в разметке нет."""
    return any((it.get("source") == "ai" and it.get("v") and it["v"] != T.BY_CODE[cc]["v"])
               or (cc in T.AI_CODES and it.get("state") == "untagged" and it.get("v") != T.BY_CODE[cc]["v"])
               for cc, it in chat["items"].items())


def _uploads(chats: List[dict]) -> List[dict]:
    by: Dict[str, dict] = {}
    for ch in chats:
        u = by.setdefault(ch["batch_id"], {"batch_id": ch["batch_id"], "at": ch["created_at"], "chats": []})
        u["at"] = min(u["at"] or "", ch["created_at"] or "") or ch["created_at"]
        u["chats"].append(ch)
    ups = sorted(by.values(), key=lambda u: (u["at"] or "", min(c["id"] for c in u["chats"])))
    from app.db import get_batch_curated
    curated = get_batch_curated([u["batch_id"] for u in ups])
    for k, u in enumerate(ups, 1):
        u["num"], u["first_id"] = k, min(c["id"] for c in u["chats"])
        u["label"] = f"Загрузка {k} · {(u['at'] or '')[8:10]}.{(u['at'] or '')[5:7]}"
        u["curated"] = u["batch_id"] in curated
        u["stats"] = upload_stats(u["chats"])
        u["tagging"] = {s: sum(1 for c in u["chats"] if c["tag_state"]["code"] == s)
                        for s in ("done", "running", "error", "none", "stale_text", "interrupted", "analysis_newer",
                                  "no_messages")}
    return ups


def _own_quote(it: dict) -> str:
    """Цитата отметки «есть»: у ручной правки — только если ИИ тоже отметил «есть», иначе цитата о другом."""
    if it.get("source") == "user" and it.get("ai_state") not in ("yes", "disputed"):
        return ""
    return it.get("quote") or ""


def month_error_top(ups: List[dict], days: int = 30, limit: int = 3) -> List[dict]:
    """«Топ-ошибки за месяц этого месяца»: ошибки в загрузках за последние `days` дней,
    для сравнения — предыдущий отрезок той же длины. Только там, где ошибка встречалась.
    → [{"code", "title", "yes", "of", "prev_yes", "prev_of"}], по числу встреч."""
    from datetime import datetime, timedelta
    now = datetime.now()
    cur_cut = (now - timedelta(days=days)).strftime("%Y-%m-%d")
    prev_cut = (now - timedelta(days=2 * days)).strftime("%Y-%m-%d")
    cur = [u for u in ups if (u["at"] or "")[:10] >= cur_cut]
    prev = [u for u in ups if prev_cut <= (u["at"] or "")[:10] < cur_cut]
    if not cur:
        return []
    out = []
    for it in T.ITEMS:
        if it["kind"] != "error":
            continue
        c = it["code"]
        yes = sum(u["stats"]["items"][c]["yes"] for u in cur)
        of = sum(u["stats"]["items"][c]["applicable"] for u in cur)
        if not yes:
            continue
        p_yes = sum(u["stats"]["items"][c]["yes"] for u in prev) if prev else None
        p_of = sum(u["stats"]["items"][c]["applicable"] for u in prev) if prev else None
        out.append({"code": c, "title": it["title"], "yes": yes, "of": of, "prev_yes": p_yes, "prev_of": p_of})
    out.sort(key=lambda r: (-r["yes"], r["code"]))
    return out[:limit]


def point_evidence(code, praise: bool, ups: List[dict], j: int) -> Optional[dict]:
    """Где это было — для пункта вывода ИИ: пример из переписки (клиент и цитата) и ссылка на загрузку.
    Ошибка в «над чем работать» и сильная сторона — сначала выбранная загрузка, иначе ближайшая прошлая;
    исправленная ошибка в «стало лучше» — где она была раньше; несделанная сильная сторона — у кого не сделал.
    kind: quote | names | missed; when: now | before."""
    if not isinstance(code, str) or code not in T.BY_CODE:
        return None
    err = T.BY_CODE[code]["kind"] == "error"
    if not praise and not err:          # сильная сторона, которой не хватает: цитаты нет — только у кого
        u = ups[j]
        names = [c["client_name"] for c in u["chats"] if c["items"][code]["state"] == "no"]
        return {"kind": "missed", "when": "now", "batch_id": u["batch_id"], "num": u["num"],
                "names": names[:3], "rest": max(0, len(names) - 3)} if names else None
    # ошибка ушла — показываем, какой она была; на первой загрузке «раньше» нет
    order = range(j - 1, -1, -1) if (praise and err) else range(j, -1, -1)
    for k in order:
        u = ups[k]
        hits = [c for c in u["chats"] if c["items"][code]["state"] == "yes"]
        if not hits:
            continue
        ex = next((c for c in hits if _own_quote(c["items"][code])), None)
        base = {"when": "now" if k == j else "before", "batch_id": u["batch_id"], "num": u["num"]}
        if ex is None:
            return dict(base, kind="names", names=[c["client_name"] for c in hits[:3]], rest=max(0, len(hits) - 3))
        return dict(base, kind="quote", chat_id=ex["id"], client_name=ex["client_name"],
                    quote=_own_quote(ex["items"][code]), more=len(hits) - 1)
    return None


def _name_authors(evs: List[tuple]) -> None:
    """Чьи слова в цитатах примеров [(код, point_evidence)] — по самим перепискам, на месте."""
    from app.db import get_transcripts
    from app.services.seller_tags import quote_author
    evs = [e for code, e in evs if e and e["kind"] == "quote" and code != "e_reminders"]    # там не слова, а время
    texts = get_transcripts([e["chat_id"] for e in evs]) if evs else {}
    for e in evs:
        e["quote_by"] = quote_author(e["quote"], texts.get(e["chat_id"]) or "", e["client_name"])


def _span(a: int, b: int) -> str:
    """Подпись окна по индексам загрузок (с нуля, включительно): «загрузка 3» или «загрузки 2–3»."""
    return f"загрузка {a + 1}" if a == b else f"загрузки {a + 1}–{b + 1}"


def _pool(ups: List[dict], w) -> Optional[dict]:
    """Переписки загрузок окна w вместе: статистика как у одной загрузки и подпись окна."""
    if not w:
        return None
    a, b = w
    chats = [c for u in ups[a:b + 1] for c in u["chats"]]
    return {"first": a + 1, "last": b + 1, "span": _span(a, b), "pooled": a != b, "chats": chats,
            "stats": upload_stats(chats)}


def upload_sizes(ups: List[dict]) -> List[int]:
    """Сколько переписок в каждой загрузке — для окон seller_progress.near_windows."""
    return [len(u["chats"]) for u in ups]


def _score_vals(chats: List[dict], key: str) -> List[float]:
    """Оценки переписок, из которых upload_stats считает среднее key (overall, chance или критерий)."""
    out = []
    for ch in chats:
        d = ch["data"]
        if not isinstance(d.get("scores"), dict):
            continue
        v = (d.get("overall") if key == "overall" else d.get("continuation_chance") if key == "chance"
             else d["scores"].get(key))
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(float(v))
    return out


def _counts(st: dict, key: str):
    """(сколько «да», из скольких) для долей окна: f4 — дошли до Ф4, rem — частые напоминания,
    reach:k / achieved:k — фазы, bought — купили из переписок с исходом (купил, отказался, пропал)."""
    if key == "f4":
        return st["reach"][4], st["n"]
    if key == "rem":
        it = st["items"]["e_reminders"]
        return it["yes"], it["applicable"]
    if key == "bought":
        oc = st["outcomes"]
        return oc.get("bought", 0), sum(oc.get(k, 0) for k in ("bought", "refused", "ghosted"))
    kind, k = key.split(":")
    return st[kind][int(k)], st["n"]


_NEAR_MEANS = ("overall", "chance") + tuple(f"score:{k}" for k in SCORE_KEYS)
_NEAR_PROPS = ("f4", "rem", "bought") + tuple(f"{x}:{k}" for x in ("reach", "achieved") for k in (2, 3, 4))
_GOOD_DOWN = ("rem",)


def near_block(ups: List[dict], j: int) -> dict:
    """«Как сейчас по сравнению с недавним прошлым» — одни точки отсчёта для карточек, «Критериев и фаз» и списка:
    «недавно» (последние две загрузки по j, маленькие — три) против «до этого» (столько же перед ними; окна —
    seller_progress.near_windows), с проверкой на случайность
    (seller_progress.prop_verdict / mean_verdict). Разные шкалы оценок — баллы не сравниваем."""
    wb, wr = P.near_windows(upload_sizes(ups), j)
    R, Bf = _pool(ups, wr), _pool(ups, wb)
    # выборочные загрузки (curated) в окне сравнения — предупреждение: разница может быть артефактом отбора
    def _curated_in(w):
        return any(ups[i].get("curated") for i in range(w[0], w[1] + 1)) if w else False
    cur_flag = _curated_in(wr) or _curated_in(wb)
    cur_warn = ("В сравнении есть выборочная загрузка — часть разницы может быть артефактом отбора, "
                "а не динамикой.") if cur_flag else ""
    cmp = {}
    for key in _NEAR_MEANS:
        k = key.split(":")[-1]
        rv = R["stats"]["overall" if k == "overall" else "chance" if k == "chance" else "scores"]
        now = rv[k] if isinstance(rv, dict) else rv
        if not Bf:
            cmp[key] = {"now": now, "before": None, "verdict": None}
            continue
        bv = Bf["stats"]["overall" if k == "overall" else "chance" if k == "chance" else "scores"]
        before = bv[k] if isinstance(bv, dict) else bv
        if "none" in (Bf["stats"]["scale"], R["stats"]["scale"]):
            v = None                    # в одном из окон оценок нет вовсе — сравнивать нечего, «шкалы разные» не пишем
        elif not _scales_ok(Bf["stats"]["scale"], R["stats"]["scale"], "chance" if k == "chance" else "overall"):
            v = {"code": "scale", "label": "шкалы оценок разные — не сравниваем", "tone": "muted"}
        else:
            v = P.mean_verdict(_score_vals(Bf["chats"], k), _score_vals(R["chats"], k))
        cmp[key] = {"now": now, "before": before, "verdict": v}
    for key in _NEAR_PROPS:
        y2, n2 = _counts(R["stats"], key)
        e = {"now": round(y2 * 100 / n2) if n2 else None, "now_yes": y2, "now_n": n2,
             "before": None, "verdict": None}
        if Bf:
            y1, n1 = _counts(Bf["stats"], key)
            e.update(before=round(y1 * 100 / n1) if n1 else None, before_yes=y1, before_n=n1,
                     verdict=P.prop_verdict(y1, n1, y2, n2, good_up=key not in _GOOD_DOWN))
        cmp[key] = e
    return {"recent": {k: R[k] for k in ("first", "last", "span", "pooled")}, "stats_r": R["stats"],
            "before": {k: Bf[k] for k in ("first", "last", "span", "pooled")} if Bf else None,
            "stats_b": Bf["stats"] if Bf else None, "cmp": cmp,
            "curated": cur_flag, "curated_warn": cur_warn}


TEAM_DAYS = 60          # в «команду» — продажники, чья последняя загрузка не старше 60 дней до последней у этого
TEAM_TTL = 120          # секунд: команда считается по всем перепискам всех продажников — не на каждое открытие
_team_cache: Dict[tuple, tuple] = {}


def _team_since(ref_at: str) -> str:
    from datetime import datetime, timedelta
    try:
        return (datetime.fromisoformat((ref_at or "")[:10]) - timedelta(days=TEAM_DAYS)).isoformat()
    except ValueError:
        return ""


def _hidden_ops() -> set:
    from app.db import get_all_operators
    return {o["id"] for o in get_all_operators(include_hidden=True) if o.get("hidden")}


def _team_from(ups_by: Dict[int, List[dict]], operator_id: int, ref_at: str, hidden: set) -> Optional[dict]:
    """Команда из уже разобранных загрузок всех продажников ({продажник: _uploads(...)}) — без пересчёта на каждого."""
    since = _team_since(ref_at)
    pooled, n_ops = [], 0
    for op, ups in ups_by.items():
        if op == operator_id or op in hidden or (since and (ups[-1]["at"] or "") < since):
            continue
        _, (a, b) = P.near_windows(upload_sizes(ups), len(ups) - 1)
        pooled += [c for u in ups[a:b + 1] for c in u["chats"]]
        n_ops += 1
    return None if n_ops < 2 else _team_stats(pooled, n_ops)


def _team_cached(key: tuple, make) -> Optional[dict]:
    import time
    hit = _team_cache.get(key)
    if hit and time.monotonic() - hit[0] < TEAM_TTL:
        return hit[1]
    out = make()
    if len(_team_cache) > 200:
        _team_cache.clear()
    _team_cache[key] = (time.monotonic(), out)
    return out


def team_block(operator_id: int, ref_at: str = "") -> Optional[dict]:
    """«У команды»: остальные продажники вместе, у каждого — его «недавно» (P.near_windows). Без скрытых
    и без тех, кто давно не загружал переписки (TEAM_DAYS до ref_at — последней загрузки этого продажника).
    None — таких продажников меньше двух: сравнивать с одним человеком — не «команда»."""
    def make():
        hidden = _hidden_ops()
        by: Dict[int, List[dict]] = {}
        for c in _load(None):
            if c["operator_id"] != operator_id and c["operator_id"] not in hidden:
                by.setdefault(c["operator_id"], []).append(c)
        return _team_from({op: _uploads(cs) for op, cs in by.items()}, operator_id, ref_at, hidden)
    return _team_cached((operator_id, (ref_at or "")[:10]), make)


def _team_stats(pooled: List[dict], n_ops: int) -> dict:
    st = upload_stats(pooled)
    return {"n_ops": n_ops, "n": st["n"], "stats": st,
            "f4": st["reach_f4_pct"], "rem": st["reminders_pct"], "overall": st["overall"], "chance": st["chance"],
            "scale": st["scale"]}


TEAM_FEW = 5          # у команды повод был меньше чем в стольких переписках — «мало данных», в общие не идёт
TEAM_COMMON_PCT = 10  # некритичная ошибка «общая», только если у команды она хотя бы в стольких % переписок
_matrix_cache: Dict[str, tuple] = {}


def team_matrix(fresh: bool = False) -> dict:
    """Вкладка «Команда»: пункт × продажник. У каждого продажника — его «недавно» (P.near_windows: при двух
    загрузках — последняя, с трёх — две последние, маленькие — три), как у столбца «Команда» на его странице; без скрытых, без тех,
    кто не загружал переписки TEAM_DAYS до последней загрузки по всем продажникам, и без тех, у кого в «недавно»
    нет ни одной размеченной переписки. Ошибка «общая» — была хотя бы у половины продажников, у которых был повод
    (и не меньше чем у двух), и — если не критичная — хотя бы в TEAM_COMMON_PCT % переписок команды; «у отдельных» —
    у остальных, где была хоть раз; сильная сторона — так же, по тем, кто её показывал.
    src — отметка цифр: по ней вывод ИИ понимает, что устарел. Кэш — TEAM_TTL, как у team_block;
    fresh — посчитать заново (перед платным выводом)."""
    import time
    hit = _matrix_cache.get("m")
    if hit and not fresh and time.monotonic() - hit[0] < TEAM_TTL:
        return hit[1]
    out = _team_matrix()
    _matrix_cache["m"] = (time.monotonic(), out)
    return out


def _team_matrix() -> dict:
    from datetime import datetime, timedelta
    from app.db import get_all_operators
    hidden = {o["id"] for o in get_all_operators(include_hidden=True) if o.get("hidden")}
    by: Dict[int, List[dict]] = {}
    for c in _load(None):
        if c["operator_id"] not in hidden:
            by.setdefault(c["operator_id"], []).append(c)
    sellers = []
    trends: Dict[int, Dict[str, dict]] = {}      # п.11: динамика пункта по загрузкам продажника
    for op, cs in by.items():
        ups = _uploads(cs)
        _, (a, b) = P.near_windows(upload_sizes(ups), len(ups) - 1)
        pooled = [c for u in ups[a:b + 1] for c in u["chats"]]
        sellers.append({"operator_id": op, "name": cs[0]["operator_name"], "last_at": ups[-1]["at"] or "",
                        "span": _span(a, b), "n": len(pooled), "stats": upload_stats(pooled), "chats": pooled})
        # Твёрдые статусы (как на странице продажника): «исправляется», «стало хуже»… — только win/lose
        if len(ups) >= 2:
            sizes = upload_sizes(ups)
            trends[op] = {}
            for it in T.ITEMS:
                st = (P.item_progress(it["kind"], [u["stats"]["items"][it["code"]] for u in ups],
                                      len(ups) - 1, critical=it["code"] in T.CRITICAL,
                                      sizes=sizes).get("status") or {})
                if st.get("tone") in ("win", "lose"):
                    trends[op][it["code"]] = {"label": st.get("label"), "tone": st["tone"]}
    latest = max((x["last_at"] for x in sellers), default="")
    try:
        since = (datetime.fromisoformat(latest[:10]) - timedelta(days=TEAM_DAYS)).isoformat()
    except ValueError:
        since = ""
    old = sorted((x["name"] for x in sellers if since and x["last_at"] < since), key=str.lower)
    fresh = [x for x in sellers if not (since and x["last_at"] < since)]
    tagged = lambda x: any(c["tag_state"]["code"] == "done" for c in x["chats"])     # хоть одна размеченная переписка
    untagged = sorted((x["name"] for x in fresh if not tagged(x)), key=str.lower)
    ops = sorted((x for x in fresh if tagged(x)), key=lambda x: x["name"].lower())
    n_ops = len(ops)
    team = upload_stats([c for x in ops for c in x["chats"]]) if ops else None
    rows: Dict[str, List[dict]] = {"error": [], "strength": []}
    for it in T.ITEMS:
        code = it["code"]
        cells = [dict(operator_id=x["operator_id"], trend=(trends.get(x["operator_id"]) or {}).get(code),
                      **{k: x["stats"]["items"][code][k] for k in ("yes", "applicable", "pct")})
                 for x in ops]
        t = team["items"][code] if team else {"yes": 0, "applicable": 0, "pct": None}
        n_with = sum(1 for c in cells if c["yes"])
        n_app = sum(1 for c in cells if c["applicable"])
        crit = code in T.CRITICAL
        few = t["applicable"] < TEAM_FEW and not crit          # у критичной важен каждый случай
        often = crit or it["kind"] != "error" or (t["pct"] or 0) >= TEAM_COMMON_PCT
        group = ("none" if not n_with else
                 "common" if not few and often and n_with >= 2 and 2 * n_with >= n_app else "some")
        rows[it["kind"]].append({"code": code, "title": it["title"], "section": it["section"], "kind": it["kind"],
                                 "critical": crit, "cells": cells, "n_with": n_with, "n_app": n_app,
                                 "team": {k: t[k] for k in ("yes", "applicable", "pct")}, "few": few, "group": group})
    for k in rows:
        rows[k].sort(key=lambda r: (-r["n_with"], -(r["team"]["pct"] or 0), r["title"]))
    src_data = [n_ops] + [(r["code"], r["n_with"], r["team"]["yes"], r["team"]["applicable"])
                          for k in ("error", "strength") for r in rows[k]]
    src = hashlib.sha1(json.dumps(src_data).encode()).hexdigest()[:16]
    return {"ops": [{k: x[k] for k in ("operator_id", "name", "span", "n")} for x in ops], "n_ops": n_ops,
            "n_chats": sum(x["n"] for x in ops), "old": old, "untagged": untagged, "rows": rows, "src": src}


def _team_item(kind: str, team: dict, code: str, y: int, n: int) -> Optional[dict]:
    """Доля пункта у команды и сравнение с продажником (его y из n). Без повода у команды — None."""
    t = team["stats"]["items"][code]
    if not t["applicable"]:
        return None
    v = P.prop_verdict(t["yes"], t["applicable"], y, n, good_up=kind == "strength")
    word = {"better": "лучше команды", "worse": "хуже команды", "maybe_better": "похоже, лучше команды",
            "maybe_worse": "похоже, хуже команды"}.get(v["code"])
    return {"pct": t["pct"], "yes": t["yes"], "applicable": t["applicable"],
            "cmp": {"label": word, "tone": v["tone"]} if word else None}


def build_page(operator_id: int, a_batch: str = None, b_batch: str = None, code: str = None,
               cell_batch: str = None, viewer: dict = None, with_team: bool = True) -> Optional[dict]:
    """Всё для /sellers/{id} на момент выбранной загрузки sel_b (по умолчанию последняя).
    Статусы пунктов — по всей истории до sel_b (seller_progress); карточки и «Критерии и фазы» — «недавно» против
    «до этого» (near_block); «у команды» — только у последней загрузки и при with_team.
    a_batch не используется — оставлен, чтобы не ломать старые ссылки «Сравнить … с …»."""
    from app.db import get_seller_notes, get_transcripts
    from app.services.seller_tags import quote_author, quote_marks, quote_sides
    chats = _load(operator_id)
    if not chats:
        return None
    ups = _uploads(chats)
    idx = {u["batch_id"]: k for k, u in enumerate(ups)}
    j = idx.get(b_batch, len(ups) - 1)
    i = j - 1 if j > 0 else j
    # «у команды» — только у последней загрузки: команду берём «как сейчас»
    team = team_block(operator_id, ups[-1]["at"] or "") if with_team and j == len(ups) - 1 else None
    near = near_block(ups, j)
    if team:        # средние баллы команды — только по той же шкале, что «недавно» продажника
        team["overall_ok"] = _scales_ok(team["scale"], near["stats_r"]["scale"], "overall")
        team["chance_ok"] = _scales_ok(team["scale"], near["stats_r"]["scale"], "chance")
    from app.access import _can_access_analysis   # лёгкий модуль: app.access без шаблонов
    for u in ups:                    # ссылка «Отчёт» в ленте — по первой переписке загрузки
        first = next(c["row"] for c in u["chats"] if c["id"] == u["first_id"])
        u["can_open"] = bool(viewer) and _can_access_analysis(viewer, first)
    rows = {"error": [], "strength": []}
    for it in T.ITEMS:
        series = [u["stats"]["items"][it["code"]] for u in ups]
        pr = P.item_progress(it["kind"], series, j, critical=it["code"] in T.CRITICAL, sizes=upload_sizes(ups))
        S, R = pr["start"], pr["recent"]
        cells = [{"batch_id": u["batch_id"], "num": u["num"], "label": u["label"],
                  "yes": s["yes"], "applicable": s["applicable"], "pct": s["pct"], "disputed": s["disputed"],
                  "untagged": s["untagged"], "old": s["old"],
                  "in_start": bool(S) and S["first"] <= u["num"] <= S["last"],
                  "in_recent": bool(R) and R["first"] <= u["num"] <= R["last"]}
                 for u, s in zip(ups[:j + 1], series[:j + 1])]
        status = pr["status"]
        if status and status["code"] == "few" and not any(c["applicable"] for c in cells):
            status = None            # повода не было ни в одной загрузке — не «мало данных», а «ни разу не встретились»
        # «тихий» пункт — без статуса и ни в одной загрузке не встретился и не под вопросом: свёрнут в конец
        quiet = not status and all(c["yes"] == 0 and c["disputed"] == 0 for c in cells)
        mine = near["stats_r"]["items"][it["code"]]     # с командой — то же «недавно», что у команды
        rows[it["kind"]].append({"code": it["code"], "title": it["title"], "section": it["section"],
                                 "cells": cells, "now": cells[-1], "start": S, "recent": R,
                                 "status": status, "quiet": quiet and not (status and status["code"] == "critical"),
                                 "is_crit": bool(status and status["code"] == "critical"),
                                 "critical": it["code"] in T.CRITICAL,
                                 "team": _team_item(it["kind"], team, it["code"], mine["yes"], mine["applicable"])
                                 if team else None,
                                 "group": P.ORDER.get(status["code"], 9) if status else 9})
    # Библиотека лучших приёмов (п.15 плана): по каждой сильной стороне — топ переписок
    # (оценка ИИ, купившиеся раньше), с цитатой и ссылкой: «как это выглядит в живой переписке».
    plays = []
    _ptexts = get_transcripts([c["id"] for c in chats if c["data"]])
    for it in T.ITEMS:
        if it["kind"] != "strength":
            continue
        ex = [c for c in chats if c["data"] and c["items"][it["code"]]["state"] == "yes"]
        if not ex:
            continue
        def _plays_key(c):
            d = c["data"] or {}
            sc = d.get("overall") if isinstance(d.get("overall"), (int, float)) else 0
            return (sc, 1 if (c["outcome"] or {}).get("outcome") == "bought" else 0, c["id"])
        ex.sort(key=_plays_key, reverse=True)
        top = []
        for c in ex[:3]:
            itm = c["items"][it["code"]]
            top.append({"id": c["id"], "client_name": c["client_name"], "at": c["created_at"],
                        "batch_label": next((u["label"] for u in ups if u["batch_id"] == c["batch_id"]), None),
                        "score": (c["data"] or {}).get("overall"),
                        "outcome_label": (c["outcome"] or {}).get("label") or "",
                        "outcome_tone": {"bought": "win", "refused": "lose", "ghosted": "lose"}.get((c["outcome"] or {}).get("outcome"), "muted"),
                        "quote": itm.get("quote") or "",
                        "quote_by": quote_author(itm.get("quote") or "", _ptexts.get(c["id"]) or "", c["client_name"])
                        if itm.get("quote") else None,
                        "why": itm.get("why") or "",
                        "can_open": bool(viewer) and _can_access_analysis(viewer, c["row"])})
        plays.append({"code": it["code"], "title": it["title"], "section": it["section"], "n": len(ex), "examples": top})
    plays.sort(key=lambda x: -x["n"])
    plays = plays[:PLAYS_MAX_ITEMS]
    # Личный план (п.14 плана): цель «над чем работать» и авто-проверка — доля пункта «сейчас»
    # (окно «недавно») против загрузки, на момент которой цель поставили.
    from app.db import get_seller_goals
    _goal_word = {"better": "цель достигнута", "worse": "не достигнута", "maybe_better": "похоже, движется",
                  "maybe_worse": "похоже, хуже", "same": "пока без заметных сдвигов", "few": "мало переписок, чтобы судить"}
    goals, goal_options = [], []
    _by_code = {r["code"]: r for r in rows["error"] + rows["strength"]}
    _goal_codes = set()
    for g in get_seller_goals(operator_id):
        r = _by_code.get(g["code"])
        if not r:
            continue
        _goal_codes.add(g["code"])
        base = next((c for c in r["cells"] if c["batch_id"] == g["base_batch"]), None)
        rec = r["recent"]
        if base and rec and base["applicable"] and rec["applicable"]:
            v = P.prop_verdict(base["yes"], base["applicable"], rec["yes"], rec["applicable"],
                               good_up=T.BY_CODE[g["code"]]["kind"] == "strength")
            status = {"code": v["code"], "label": _goal_word[v["code"]], "tone": v["tone"]}
        else:   # на момент цели не было повода (или нет свежих загрузок) — статус пункта, как на странице
            status = dict(r["status"] or {"code": "", "label": "пока сравнить не с чем", "tone": "muted"})
        goals.append({"code": g["code"], "title": T.BY_CODE[g["code"]]["title"], "kind": T.BY_CODE[g["code"]]["kind"],
                      "section": r["section"], "set_at": g["created_at"], "base_num": base["num"] if base else None,
                      "base_label": base["label"] if base else None, "status": status, "now": r["now"]})
    for r in rows["error"] + rows["strength"]:
        if r["code"] in _goal_codes or r["quiet"]:
            continue
        if any(c["applicable"] for c in r["cells"]):   # предмет выбора — то, что хоть раз встречалось
            goal_options.append({"code": r["code"], "title": r["title"],
                                 "kind": T.BY_CODE[r["code"]]["kind"], "section": r["section"]})
    drill = None
    if code in T.BY_CODE and cell_batch in idx:
        dchats = [c for c in ups[idx[cell_batch]]["chats"] if c["items"][code]["state"] in ("yes", "disputed", "no", "na")]
        texts = get_transcripts([c["id"] for c in dchats if c["items"][code].get("quote") or c["items"][code].get("why")])
        drill = {"code": code, "title": T.BY_CODE[code]["title"], "label": ups[idx[cell_batch]]["label"],
                 "batch_id": cell_batch, "chats": [
                     {"id": c["id"], "client_name": c["client_name"], **c["items"][code],
                      # чьи слова в цитате — по самой переписке (у напоминаний цитата — посчитанные времена)
                      "quote_by": (quote_author(c["items"][code]["quote"], texts.get(c["id"]) or "", c["client_name"])
                                   if c["items"][code].get("quote") and code != "e_reminders" else None),
                      # «Почему ИИ так решил»: у цитат «…» в тексте — чьи это слова, по этой же переписке
                      "why_parts": quote_marks(c["items"][code].get("why") or "", quote_sides([texts.get(c["id"]) or ""])),
                      "can_open": bool(viewer) and _can_access_analysis(viewer, c["row"])}
                     for c in dchats]}
    a, b = ups[i]["stats"], ups[j]["stats"]
    notes = get_seller_notes(operator_id)
    note = notes.get(ups[j]["batch_id"])
    prev_batch = ups[j - 1]["batch_id"] if j > 0 else None
    if note:
        res = _j(note.get("result_json")) or {}
        if isinstance(res, dict):       # совет без вступления «Было … → стало …»: цифры и статус страница показывает рядом
            res = dict(res, **{k: [dict(w, advice=human_stages(point_advice(w.get("text") or ""))) if isinstance(w, dict) else w
                                   for w in (res.get(k) or [])] for k in ("work_on", "praise")})
            if res.get("summary"):
                res["summary"] = human_stages(res["summary"])
        if isinstance(res, dict):       # где это было: пример из переписки под каждым пунктом
            evs = [(w, point_evidence(w.get("code") or "", k == "praise", ups, j))
                   for k in ("work_on", "praise") for w in (res.get(k) or []) if isinstance(w, dict)]
            _name_authors([(w.get("code"), e) for w, e in evs])
            for w, e in evs:
                w["ev"] = e
            # чьи слова в цитатах «…» внутри совета — по перепискам загрузки, о которой вывод
            quoted = [w for k in ("work_on", "praise") for w in (res.get(k) or [])
                      if isinstance(w, dict) and "«" in (w.get("advice") or "")]
            if quoted:
                note_texts = get_transcripts([c["id"] for c in ups[j]["chats"]])
                msgs = quote_sides([note_texts.get(c["id"]) or "" for c in ups[j]["chats"]])
                for w in quoted:
                    w["advice_parts"] = quote_marks(w["advice"], msgs)
        note = dict(note, result=res,
                    stale=note.get("src") != note_src(ups, j),
                    untagged=sum(1 for c in ups[j]["chats"] if c["tag_state"]["code"] in UNTAGGED_CODES))
    return {
        "operator_id": operator_id, "operator_name": chats[0]["operator_name"], "uploads": ups,
        "all_cols": all_table_cols(ups),
        "sel_a": i, "sel_b": j, "n_chats": len(chats), "first_at": ups[0]["at"],
        "error_rows": rows["error"], "strength_rows": rows["strength"], "drill": drill,
        # личный план (п.14): цели со статусом проверки и список, что можно выбрать (не больше MAX_GOALS)
        "goals": goals, "goal_options": goal_options, "goals_full": len(goals) >= MAX_GOALS,
        # библиотека лучших приёмов (п.15): топ переписок по каждой сильной стороне, с цитатами
        "plays": plays,
        # «как у лучших» — по сильным сторонам, где другие продажники явно впереди
        "others": others_gap(operator_id, viewer),
        # топ-ошибки за месяц — со сравнением с предыдущим месяцем
        "month_errors": month_error_top(ups),
        # крупные числа карточек — выбранная загрузка; сравнение под ними — near
        "kpi": {k: {"b": b.get(k)} for k in ("overall", "chance")},
        "kpi_f4": {"b": b["reach_f4_pct"]}, "kpi_rem": {"b": b["reminders_pct"]},
        "near": near, "team": team,
        "note": note, "prev_batch": prev_batch,
        "running": sum(1 for c in chats if c["tag_state"]["code"] == "running"),
        "need_tag": [c["id"] for c in chats if c["tag_state"]["code"] in ("none", "error", "interrupted", "stale_text")
                     and c["data"]],
        "cost_per_chat": COST_PER_CHAT,
        # размечены по старому описанию пункта — баннер «Справочник обновился» (сами не перезапускаются)
        # или в справочнике появился пункт, которого в разметке нет
        "retag_old": [c["id"] for c in chats if c["tag_state"]["code"] in ("done", "analysis_newer") and rules_changed(c)],
    }


MAX_GOALS = 2         # личный план: не больше двух пунктов «над чем работать» (п.14)
PLAYS_MAX_ITEMS = 3   # библиотека приёмов: не больше трёх сильных сторон с примерами (п.15)
VS_MAX_EXAMPLES = 3   # сравнение приёмов: столько лучших переписок на продажника (п.15+)


def compare_operators() -> List[dict]:
    """Продажники с готовой разметкой — для выбора на странице «Сравнение приёмов»."""
    seen: Dict[int, str] = {}
    for c in _load(None):
        if c["data"] and c["tag_state"]["code"] == "done":
            seen.setdefault(c["operator_id"], c["operator_name"])
    return [{"operator_id": k, "name": v} for k, v in sorted(seen.items())]


def compare_plays(operator_a: int, operator_b: int, code: str = None, viewer: dict = None) -> Optional[dict]:
    """Сравнение приёмов между продажниками (п.15+): лучшие переписки двух продажников
    по одной и той же сильной стороне рядом. Порядок — как в «Лучших приёмах» страницы
    продажника: оценка ИИ, купившиеся первыми."""
    from app.db import get_transcripts
    from app.services.seller_tags import quote_author
    from app.access import _can_access_analysis
    chats = {op: _load(op) for op in (operator_a, operator_b)}
    if not chats[operator_a] or not chats[operator_b]:
        return None
    labels = {op: {u["batch_id"]: u["label"] for u in _uploads(chats[op])} for op in (operator_a, operator_b)}

    def _yes(op: int, code: str) -> List[dict]:
        return [c for c in chats[op] if c["data"] and c["items"][code]["state"] == "yes"]

    def _key(c: dict):
        d = c["data"] or {}
        sc = d.get("overall") if isinstance(d.get("overall"), (int, float)) else 0
        return (sc, 1 if (c["outcome"] or {}).get("outcome") == "bought" else 0, c["id"])

    options = []
    for it in T.ITEMS:
        if it["kind"] != "strength":
            continue
        na, nb = len(_yes(operator_a, it["code"])), len(_yes(operator_b, it["code"]))
        if na or nb:
            options.append({"code": it["code"], "title": it["title"], "n_a": na, "n_b": nb})
    if not code or code not in T.BY_CODE or T.BY_CODE[code]["kind"] != "strength":
        code = options[0]["code"] if options else None
    texts = get_transcripts([c["id"] for c in chats[operator_a] + chats[operator_b] if c["data"]])
    sides = []
    for op in (operator_a, operator_b):
        ex = sorted(_yes(op, code), key=_key, reverse=True) if code else []
        sides.append({
            "operator_id": op, "operator_name": chats[op][0]["operator_name"], "n": len(ex),
            "examples": [{"id": c["id"], "client_name": c["client_name"], "at": c["created_at"],
                          "batch_label": labels[op].get(c["batch_id"]),
                          "score": (c["data"] or {}).get("overall"),
                          "outcome_label": (c["outcome"] or {}).get("label") or "",
                          "quote": (c["items"][code].get("quote") or "") if code else "",
                          "quote_by": (quote_author(c["items"][code].get("quote") or "", texts.get(c["id"]) or "", c["client_name"])
                                       if code and c["items"][code].get("quote") else None),
                          "why": (c["items"][code].get("why") or "") if code else "",
                          "can_open": bool(viewer) and _can_access_analysis(viewer, c["row"])}
                         for c in ex[:VS_MAX_EXAMPLES]],
        })
    item = T.BY_CODE[code] if code else None
    return {"item": item, "options": options, "sides": sides, "same_op": operator_a == operator_b}


GAP_MAX_ITEMS = 3          # «как у лучших»: столько пунктов отбора, чем отстали от лидера


def others_gap(operator_id: int, viewer: dict = None, limit: int = GAP_MAX_ITEMS) -> List[dict]:
    """«Как у лучших»: по каждой сильной стороне — сколько переписок с этим приёмом у этого
    продажника и максимум у остальных. Берём, только где другие явно впереди (лидер ≥2 и больше,
    чем у этого). Пример — лучшая переписка лидера (оценка ИИ, купившиеся первыми).
    → [{"code", "title", "section", "n_me", "n_top", "top_name", "top_op", "example"}]."""
    from app.db import get_transcripts
    from app.services.seller_tags import quote_author
    from app.access import _can_access_analysis
    mine_done = [c for c in _load(operator_id) if c["data"] and c["tag_state"]["code"] == "done"]
    by_op: Dict[int, List[dict]] = {}
    for c in _load(None):
        if c["operator_id"] != operator_id and c["data"] and c["tag_state"]["code"] == "done":
            by_op.setdefault(c["operator_id"], []).append(c)
    if not mine_done or not by_op:
        return []

    def _key(c):
        d = c["data"] or {}
        sc = d.get("overall") if isinstance(d.get("overall"), (int, float)) else 0
        return (sc, 1 if (c["outcome"] or {}).get("outcome") == "bought" else 0, c["id"])

    rows = []
    for it in T.ITEMS:
        if it["kind"] != "strength":
            continue
        n_me = sum(1 for c in mine_done if c["items"][it["code"]]["state"] == "yes")
        for oid, cs in by_op.items():
            n_top = sum(1 for c in cs if c["items"][it["code"]]["state"] == "yes")
            if n_top >= 2 and n_top > n_me:
                rows.append({"code": it["code"], "title": it["title"], "section": it["section"],
                             "n_me": n_me, "n_top": n_top, "top_name": cs[0]["operator_name"], "top_op": oid})
    chosen = {}
    for r in sorted(rows, key=lambda x: (-x["n_top"], x["code"], x["top_name"])):
        if r["code"] not in chosen:
            chosen[r["code"]] = r                    # у одного пункта — самый сильный лидер
    picks, ids = {}, []
    for r in chosen.values():
        cs = [c for c in by_op[r["top_op"]] if c["items"][r["code"]]["state"] == "yes"]
        if cs:
            cs.sort(key=_key, reverse=True)
            picks[r["code"]] = cs[0]
            ids.append(cs[0]["id"])
    texts = get_transcripts(ids)
    for r in chosen.values():
        c = picks.get(r["code"])
        if not c:
            continue
        itm = c["items"][r["code"]]
        oc = (c["outcome"] or {}).get("outcome")
        r["example"] = {"id": c["id"], "client_name": c["client_name"], "at": c["created_at"],
                        "score": (c["data"] or {}).get("overall"),
                        "outcome_label": (c["outcome"] or {}).get("label") or "",
                        "outcome_tone": {"bought": "win", "refused": "lose", "ghosted": "lose"}.get(oc, "muted"),
                        "quote": itm.get("quote") or "",
                        "quote_by": quote_author(itm.get("quote") or "", texts.get(c["id"]) or "", c["client_name"])
                        if itm.get("quote") else None,
                        "why": itm.get("why") or "",
                        "can_open": bool(viewer) and _can_access_analysis(viewer, c["row"])}
    out = [r for r in chosen.values() if r.get("example")]
    out.sort(key=lambda r: (-(r["n_top"] - r["n_me"]), -r["n_top"], r["code"]))
    return out[:limit]

ALL_COLS_MAX = 4      # «Все загрузки таблицей»: столько последних загрузок отдельно, ранние — одним столбцом


def all_table_cols(ups: List[dict]) -> List[dict]:
    """Столбцы таблицы «Все загрузки»: до пяти загрузок — каждая своим столбцом; больше — ранние вместе
    («Загрузки 1–k», средние пересчитаны по всем их перепискам, а не средние средних) и четыре последние."""
    if len(ups) <= ALL_COLS_MAX + 1:
        return [{"label": u["label"], "stats": u["stats"]} for u in ups]
    early = ups[:-ALL_COLS_MAX]
    first, last = (u["label"].split(" · ")[-1] for u in (early[0], early[-1]))
    pooled = {"label": f"Загрузки 1–{len(early)} · {first}–{last}", "stats": upload_stats([c for u in early for c in u["chats"]])}
    return [pooled] + [{"label": u["label"], "stats": u["stats"]} for u in ups[-ALL_COLS_MAX:]]


# Плашка пункта на карточке списка — у всех «слово · сколько из скольких»; где подпись статуса сама с цифрами
# («1 случай в загрузке 2», «Держится 2 загрузки»), берём короткое слово, а полная подпись остаётся в подсказке
_CARD_WORDS = {"critical": "Критично", "holds": "Держится", "repeats": "Повторяется"}


def _card_word(kind: str, status: dict, recent: Optional[dict]) -> str:
    if status["code"] == "holds" and kind == "error":       # держится улучшение, а рядом с ошибкой читалось бы «ошибка держится»
        return "Исправлено" if recent and not recent["yes"] else "Исправляется"
    return _CARD_WORDS.get(status["code"]) or status["label"]


def _often_word(code: str, pct: float) -> str:
    """Слово для ошибки без сравнения; пороги — как у цвета клеток на странице продажника (heat в seller_base.html)."""
    if code in T.CRITICAL:
        return "Критично"
    return "Иногда" if pct < 34 else "Часто" if pct < 67 else "Почти всегда"


def _card_share(kind: str, status: dict, recent: Optional[dict], series: List[dict], sizes: List[int]) -> Optional[dict]:
    """Цифры плашки — по тем же загрузкам, что и её слово: у критичной ошибки это near_windows, у остальных — «недавно»;
    откат бывает и по одной последней загрузке — тогда её цифры, если они хуже, чем «недавно» в целом."""
    if status["code"] == "rollback" and recent:
        n, last = len(series), series[-1]
        now = {"yes": last["yes"], "applicable": P._usable(last), "first": n, "last": n}
        if now["applicable"] >= P.LIKELY_N and (not recent["applicable"] or P._rate(kind, now) > P._rate(kind, recent)):
            return now
    if status["code"] != "critical":
        return recent
    _, (a, b) = P.near_windows(sizes, len(series) - 1)
    return {"yes": sum(s["yes"] for s in series[a:b + 1]), "applicable": sum(s["applicable"] for s in series[a:b + 1]),
            "first": a + 1, "last": b + 1}


def build_list() -> List[dict]:
    """Все продажники для /sellers: загрузки, тренд, главная проблема, состояние разметки,
    цифры последней загрузки, частые ошибки, счёт «в плюс / в минус» к прошлой загрузке.
    Вывода ИИ и цитат на карточке нет — они на странице продажника."""
    chats = _load(None)
    by: Dict[int, List[dict]] = {}
    for c in chats:
        by.setdefault(c["operator_id"], []).append(c)
    out = []
    ups_by = {op: _uploads(cs) for op, cs in by.items()}     # загрузки каждого — один раз, ими же считается команда
    hidden = None
    for op, cs in by.items():
        ups = ups_by[op]
        last, prev = ups[-1]["stats"], (ups[-2]["stats"] if len(ups) > 1 else None)
        tops = sorted((dict(code=it["code"], title=it["title"], **last["items"][it["code"]]) for it in T.ERRORS
                       if last["items"][it["code"]]["applicable"] >= MIN_APPLICABLE and last["items"][it["code"]]["pct"]),
                      key=lambda x: -x["pct"])
        for e in tops:
            e["word"] = _often_word(e["code"], 100 * e["yes"] / e["applicable"])
        top = tops[0] if tops else None
        tally, focus = None, []
        if prev:
            progs = [(it, P.item_progress(it["kind"], [u["stats"]["items"][it["code"]] for u in ups], len(ups) - 1,
                                          critical=it["code"] in T.CRITICAL, sizes=upload_sizes(ups)))
                     for it in T.ITEMS]
            # итог считает и «похоже, …» — иначе на карточке плашка «Похоже, хуже», а в итоге её нет
            sts = [pr["status"] or {} for _, pr in progs]
            tally = {"win": sum(1 for x in sts if x.get("tone") == "win" or x.get("code") == "maybe_better"),
                     "lose": sum(1 for x in sts if x.get("tone") == "lose" or x.get("code") == "maybe_worse")}
            # «Что изменилось по пунктам» на карточке — три строки: до 2 «требует внимания» и улучшение
            # (чего-то нет — добираем другим), внутри — по важности статуса
            bad, good = [], []
            for it, pr in sorted(progs, key=lambda x: P.ORDER.get(((x[1]["status"] or {}).get("code")), 99)):
                st = pr["status"]
                if not st or st["code"] not in P.ORDER:
                    continue
                (good if st["tone"] == "win" or st["code"] == "maybe_better" else bad).append(
                    {"code": it["code"], "title": it["title"], "kind": it["kind"], "status": st,
                     "start": pr["start"], "recent": pr["recent"],
                     "word": _card_word(it["kind"], st, pr["recent"]),
                     "share": _card_share(it["kind"], st, pr["recent"],
                                          [u["stats"]["items"][it["code"]] for u in ups], upload_sizes(ups))})
            good.sort(key=lambda f: f["status"]["code"] == "maybe_better")      # твёрдые улучшения — раньше «похоже»
            focus = bad[:2] + good[:1]
            focus += (bad[2:] + good[1:])[:max(0, 3 - len(focus))]
        # без прошлой загрузки сравнивать не с чем — на карточке рядом с цифрами команда, как на странице продажника
        team_cmp = None
        if not prev:
            hidden = _hidden_ops() if hidden is None else hidden
            ref = ups[-1]["at"] or ""
            tb = _team_cached((op, ref[:10]), lambda: _team_from(ups_by, op, ref, hidden))
            if tb:
                team_cmp = {"n_ops": tb["n_ops"], "f4": tb["f4"], "rem": tb["rem"],
                            "overall": tb["overall"] if _scales_ok(tb["scale"], last["scale"], "overall") else None,
                            "chance": tb["chance"] if _scales_ok(tb["scale"], last["scale"], "chance") else None}
        st = {s: sum(1 for c in cs if c["tag_state"]["code"] == s)
              for s in ("done", "running", "error", "none", "interrupted", "stale_text", "analysis_newer", "no_messages")}
        # Алерт руководителю (п.12): твёрдое ухудшение по загрузкам — «нужна встреча 1-на-1»
        alert = next(({"item": f["title"], "label": f["status"]["label"]}
                      for f in focus if f["status"]["tone"] == "lose"), None)
        out.append({"operator_id": op, "name": cs[0]["operator_name"], "uploads": len(ups), "chats": len(cs),
                    "last_at": ups[-1]["at"],
                    "overall": last["overall"], "top": top, "tops": tops[:3], "tagging": st,
                    "n_last": last["n"], "chance": last["chance"],
                    "f4": last["reach_f4_pct"], "rem": last["reminders_pct"],
                    "focus": focus, "near": near_block(ups, len(ups) - 1),
                    "tally": tally, "team": team_cmp, "alert": alert, "last_label": ups[-1]["label"]})
    out.sort(key=lambda x: x["name"].lower())
    return out


# ── Что было не так в отказах: ошибки и сильные стороны, которых не хватило ────

FAIL_MIN_CHATS = 5           # размеченных отказов (и поводов по пункту) — меньше долю не показываем
FAIL_MIN_HITS = 2            # один случай — ещё не «чаще всего»
FAIL_MIN_BUYS = 5            # столько размеченных покупок нужно, чтобы сравнивать отказы с удачными
FAIL_TOP = 5                 # строк в колонке


def fail_patterns(rows: List[dict]) -> Optional[dict]:
    """rows — строки get_outcome_rows с e = effective(row). По размеченным перепискам, где отказались или пропали:
    какие ошибки были и каких сильных сторон не было. Доля — среди переписок, где для пункта был повод (yes/no,
    ручная отметка > код > ИИ, как chat_items). Покупок хватает — рядом та же доля у купивших, а порядок по разнице.
    Считается при открытии страницы — ИИ не зовётся. None — размеченных отказов мало.
    → {fail_n, buy_n, compare, errors, missing}; строка: {code, title, n, of, pct, ids, buy: {n, of, pct} | None}."""
    sides = {r["id"]: "buy" if r["e"]["outcome"] == "bought" else "fail"
             for r in rows if r["e"]["state"] == "ok" and r["e"]["outcome"] in ("bought", "refused", "ghosted")}
    if not sides:
        return None
    seen: Dict[str, set] = {"fail": set(), "buy": set()}
    states: Dict[str, Dict[str, Dict[str, set]]] = {}      # code → fail/buy → yes/no → id переписок
    for chat in _load(None):
        aid, side = chat["id"], sides.get(chat["id"])
        got = {c: it for c, it in chat["items"].items() if it["state"] in ("yes", "no")}
        if side and any(it["source"] != "code" for it in got.values()):      # одни напоминания (код) — ещё не разметка
            seen[side].add(aid)
            for c, it in got.items():
                states.setdefault(c, {}).setdefault(side, {"yes": set(), "no": set()})[it["state"]].add(aid)
    fail_n, buy_n = len(seen["fail"]), len(seen["buy"])
    if fail_n < FAIL_MIN_CHATS:
        return None
    compare = buy_n >= FAIL_MIN_BUYS
    out: Dict[str, List[dict]] = {"error": [], "strength": []}
    for it in T.ITEMS:
        bad = "yes" if it["kind"] == "error" else "no"       # ошибка была / сильной стороны не было

        def share(side):
            s = states.get(it["code"], {}).get(side) or {"yes": (), "no": ()}
            n, of = len(s[bad]), len(s["yes"]) + len(s["no"])
            return {"n": n, "of": of, "pct": round(100 * n / of) if of else None, "ids": sorted(s[bad])}
        f, b = share("fail"), share("buy")
        if f["n"] < FAIL_MIN_HITS or f["of"] < FAIL_MIN_CHATS:
            continue
        out[it["kind"]].append(dict(f, code=it["code"], title=it["title"],
                                    buy=b if compare and b["of"] >= FAIL_MIN_BUYS else None))
    for xs in out.values():
        xs.sort(key=lambda x: (-(x["pct"] - x["buy"]["pct"]) if x["buy"] else 0 if compare else -x["pct"], -x["pct"], -x["n"]))
    return {"fail_n": fail_n, "buy_n": buy_n, "compare": compare,
            "errors": out["error"][:FAIL_TOP], "missing": out["strength"][:FAIL_TOP]}
