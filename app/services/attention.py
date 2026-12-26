"""«На что обратить внимание»: переписки с проблемами по разбору ИИ.

Источник — analyses.llm_qualitative_json → data (готовый разбор). Признаки:
- проваленная фаза продажника (phases.fK.status == "failed") — серьёзнее всего;
- низкий шанс (continuation_chance ≤ LOW_CHANCE из 10). У продажника — только в разборах
  с фазами: в старых шанс был на продолжение общения, а не на покупку (как в блоке «Итог»);
- низкая общая оценка ИИ (overall ≤ LOW_OVERALL из 10).
Видимость решает вызывающий код: сюда приходят только строки, доступные пользователю.
"""
import json
import logging
from typing import Callable, Dict, List, Optional

logger = logging.getLogger("analis")

LOW_CHANCE = 3      # шанс 0–10: «3 из 10» и ниже — почти без перспективы
LOW_OVERALL = 6.5   # общая оценка 0–10; ниже 6.5 — заметно слабый (у продажника по шкале с 24.11.2026 — в среднем больше замечания на критерий)

PHASE_RU = {"f2": "Ф2 · доверие и цели", "f3": "Ф3 · возражения", "f4": "Ф4 · желание купить"}
STAGE_RU = {1: "Набивщик", 2: "Продажник"}
REASON_MAX = 220


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _short(s, limit: int = REASON_MAX) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= limit else s[:limit - 1].rstrip(" ,.;:—-") + "…"


def ai_data(row: Dict) -> Optional[Dict]:
    raw = row.get("llm_qualitative_json")
    try:
        q = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return None
    if not isinstance(q, dict) or not q.get("md"):
        return None  # разбора нет (только статус running/error)
    d = q.get("data")
    return d if isinstance(d, dict) else None


def issues_for(data: Dict, stage: int) -> List[Dict]:
    """Проблемы одного разбора: [{kind, title, reason, weight, group, group_label}] — weight для сортировки,
    group — для счётчиков и фильтра вверху страницы «Внимание»."""
    out = []
    stage = int(stage or 2)
    phases = data.get("phases") if isinstance(data.get("phases"), dict) else None
    if stage == 2 and phases:
        for k in ("f2", "f3", "f4"):
            ph = phases.get(k) if isinstance(phases.get(k), dict) else {}
            if ph.get("status") == "failed":
                fails = [x for x in (ph.get("fails") or []) if isinstance(x, str) and x.strip()]
                out.append({"kind": "phase", "phase": k, "title": f"Провал: {PHASE_RU[k]}",
                            "group": f"phase_{k}", "group_label": f"Провал: {PHASE_RU[k]}",
                            "reason": _short(fails[0] if fails else ph.get("summary")),
                            # Ранний провал хуже: дальше разговор уже не пошёл
                            "weight": 100 + (4 - int(k[1])) * 5})
    chance = data.get("continuation_chance")
    if _num(chance) and chance <= LOW_CHANCE and (stage == 1 or phases):
        out.append({"kind": "chance", "title": (f"Низкая готовность клиента купить: {chance:g} из 10" if phases
                                  else f"Низкий шанс продолжения: {chance:g} из 10"),
                    "group": "buy" if phases else "cont",
                    "group_label": "Низкая готовность купить" if phases else "Низкий шанс продолжения",
                    "reason": _short(data.get("verdict") or (phases or {}).get("overall")),
                    "weight": 50 + (LOW_CHANCE - chance) * 5})
    overall = data.get("overall")
    if _num(overall) and overall <= LOW_OVERALL:
        out.append({"kind": "overall", "title": f"Низкая оценка ИИ: {overall:g} из 10",
                    "group": "overall", "group_label": "Низкая оценка ИИ",
                    "reason": _short(data.get("overall_note")),
                    "weight": 30 + (LOW_OVERALL - overall) * 5})
    return out


def _list(v) -> list:
    return v if isinstance(v, list) else []


def _examples(data: Dict, issue: Dict) -> List[List[Dict]]:
    """Кандидаты «как это было» из разбора, лучший — первым: [[{who, text}]], who: client | seller | "" (пункт ИИ с цитатой)."""
    kind = issue["kind"]
    dicts = lambda k: [x for x in _list(data.get(k)) if isinstance(x, dict)]
    text = lambda v: v.strip() if isinstance(v, str) else ""
    signals = [[{"who": "client", "text": text(m.get("quote"))}]
               + ([{"who": "seller", "text": text(m.get("operator_reply"))}] if text(m.get("operator_reply")) else [])
               for m in dicts("missed_signals") if text(m.get("quote"))]
    wrote = [[{"who": "seller", "text": text(r.get("original"))}] for r in dicts("recommendations") if text(r.get("original"))]
    phases = data.get("phases") if isinstance(data.get("phases"), dict) else {}
    fails_of = lambda *ks: [x for k in ks if isinstance(phases.get(k), dict) for x in _list(phases[k].get("fails"))]
    points = lambda xs: [[{"who": "", "text": x.strip()}] for x in xs if isinstance(x, str) and "«" in x]
    if kind == "phase":                 # пример — только из этой же фазы
        return points(fails_of(issue.get("phase")))
    fails = fails_of("f4", "f3", "f2")
    weak = points(_list(data.get("weaknesses")))
    # Оценка — о том, как писал оператор; готовность и шанс — о том, что сказал клиент
    return wrote + weak + signals + points(fails) if kind == "overall" else signals + points(fails) + wrote + weak


def add_examples(issues: List[Dict], data: Dict) -> None:
    """Причине без цитаты — пример из переписки (i["example"]); один и тот же пример дважды не показываем."""
    used = {i.get("reason") for i in issues}
    for i in issues:
        if "«" in (i.get("reason") or ""):
            continue
        ex = next((e for e in _examples(data, i) if _short(e[0]["text"]) not in used), None)
        if ex:
            used.add(_short(ex[0]["text"]))
            i["example"] = [{"who": x["who"], "text": " ".join(x["text"].split())} for x in ex]


def attention_items(rows: List[Dict], op_id: Optional[int] = None, stage: Optional[int] = None,
                    clean: Callable[[int, Dict], Dict] = None) -> List[Dict]:
    """Переписки, требующие внимания, по убыванию серьёзности (при равной — новые выше).

    rows — db.get_attention_rows (уже отфильтрованные по видимости); clean(id, разбор) — разбор без пунктов,
    скрытых после спора: примеры берём из него."""
    items = []
    for r in rows:
        st = int(r.get("stage") or 2)
        if op_id is not None and r.get("operator_id") != op_id:
            continue
        if stage is not None and st != stage:
            continue
        d = ai_data(r)
        if not d:
            continue
        iss = issues_for(d, st)
        if not iss:
            continue
        iss.sort(key=lambda x: -x["weight"])
        try:
            add_examples(iss, clean(r.get("id"), d) if clean else d)
        except Exception:                   # кривой разбор — причина без примера, а не упавшая страница
            logger.exception("attention: example failed for analysis %s", r.get("id"))
        items.append({
            "analysis_id": r.get("id"),
            "operator_id": r.get("operator_id"),
            "operator_name": r.get("operator_name") or "—",
            "client_name": r.get("client_name") or "Собеседник",
            "interim": bool(r.get("interim")),   # переписка ещё идёт — в списке с пометкой
            "stage": st,
            "stage_label": STAGE_RU.get(st, str(st)),
            "created_at": r.get("created_at"),
            "issues": iss,
            "severity": round(sum(x["weight"] for x in iss), 1),
            "chance": d.get("continuation_chance") if _num(d.get("continuation_chance")) else None,
            "overall": d.get("overall") if _num(d.get("overall")) else None,
        })
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    items.sort(key=lambda x: -x["severity"])
    return items


def operators_of(rows: List[Dict]) -> List[Dict]:
    ops = {r["operator_id"]: r.get("operator_name") or "—" for r in rows if r.get("operator_id")}
    return sorted(({"id": k, "name": v} for k, v in ops.items()), key=lambda o: o["name"].lower())
