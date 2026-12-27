"""Сравнение двух переписок одной роли (операторы — любые).

Главное — вывод ИИ: какая переписка сильнее, достоинства и недостатки каждой с цитатами, ключевые
различия и что операторам перенять друг у друга (compare_dialogues). ИИ получает тексты обеих
переписок и их готовые разборы: баллы берёт из разборов как есть, поэтому сравнение не спорит с
отчётами. Рядом — таблица уже посчитанных данных (pair_rows), она ИИ не требует.

Результат хранится на пару без порядка (db.chat_comparisons) в том виде, как его написал ИИ:
«a» — переписка, которая в момент запуска стояла слева (a_id в результате). ИИ пишет «в А», «в Б»
прямо в тексте, поэтому готовый результат всегда показываем в этом порядке: пару, открытую
наоборот, страница переворачивает адресом (routers/compare.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date
from typing import Dict, List, Optional

from app import errors
from app.db import (
    fail_comparison, get_analysis_by_id, get_batch_titles, get_chat_transcript, get_llm_qualitative,
    get_operator_by_id, get_upload_rows, list_comparisons, llm_has_result, save_comparison,
)
from app.formatting import fmt_dur
from app.services.llm_analysis import (
    LLMCallError, LLMConfigError, _call_claude_structured, _model, _strip_leaks, answered_model, has_messages, qual_md_from_llm,
    scale_era,
)
from app.services.llm_usage import llm_purpose
from app.services.llm_usage import llm_context
from app.services.qual_prompts import PHASE_GOALS, _COMMON_RULES, _COMMON_RULES_SELLER, stage1_rules
from app.services.reply_stats import ref_day, safe_chat_replies
from src.daily_rounds import daily_rounds
from src.reply_pool import pool
from src.stage_slice import annotate_stage1

logger = logging.getLogger("analis.compare")

STAGE_RU = {1: "набивщика", 2: "продажника"}
SIDES = ("a", "b")

_TASK = """\
Ты — профессиональный аналитик переписок VK/Telegram. Тебе дают ДВЕ переписки {role}:
«Переписка А» и «Переписка Б» — текст каждой целиком и её готовый разбор, если он есть.
Сравни работу оператора в них и верни результат через инструмент compare_dialogues.

{rules}

КАК СРАВНИВАТЬ
- Оценивай работу операторов, а не собеседников: лёгкий собеседник — не заслуга, трудный —
  не вина. Если собеседники сильно разные по настрою, скажи это в verdict одной фразой.
- Баллы, фазы и шанс из готовых разборов бери как есть: не пересчитывай и не спорь с ними.
  Твоя задача — показать на конкретных местах переписок, откуда берётся разница.
- strengths и weaknesses — у каждой переписки свои, по 2–5 пунктов, только то, что видно в
  тексте. К пункту — короткая дословная цитата из ЭТОЙ ЖЕ переписки, без метки времени:
  реплика оператора; реплику собеседника начинай с «Собеседник: ». Нет подходящей цитаты —
  оставь quote пустым. Реплик не выдумывай и не переноси цитату из другой переписки.
- Недостаток — только настоящий промах по правилам выше. То, что правила называют нормой,
  верным ходом или шагом сценария, недостатком не пиши. Недостатков нет — пустой список,
  не добирай мелочами. Достоинство — без «но» и оговорок.
- differences — от трёх до шести главных различий, каждое про одну тему (например: контакт
  и тон, рассказ о себе, ответы на сомнения, давление, финал; у продажника — по фазам).
  В каждом: коротко, как это в А, как в Б, и у кого лучше — a, b или equal.
- learn_a — что оператору из А стоит перенять из Б; learn_b — наоборот. До трёх конкретных
  приёмов: только то, что в другой переписке сработало, а в этой так не делают. Перенимать
  нечего — пустой список; пункт с оговоркой «но здесь это и так есть» не пиши вовсе.
- verdict — два-три предложения: какая переписка сильнее и за счёт чего. Примерно равны —
  так и скажи. stronger — a, b или equal.
- Переписка с пометкой «ещё идёт» выгружена до финала: то, до чего в ней ещё не дошли, —
  не недостаток.
- Пиши коротко и обычным языком. Переписки называй «в А» и «в Б». Внутренние слова
  («боли», номера стандартов, названия полей) в текст не выноси.
"""

_POINT = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "Суть пункта одной-двумя фразами."},
        "quote": {"type": "string", "description": "Дословная цитата из этой переписки без метки времени или пустая строка."},
    },
    "required": ["text", "quote"],
}
_SIDE = {
    "type": "object",
    "properties": {
        "strengths": {"type": "array", "items": _POINT},
        "weaknesses": {"type": "array", "items": _POINT},
    },
    "required": ["strengths", "weaknesses"],
}
COMPARE_TOOL = {
    "name": "compare_dialogues",
    "description": "Сравнение двух переписок: вывод, достоинства и недостатки каждой, различия, что перенять.",
    "input_schema": {
        "type": "object",
        "properties": {
            "verdict": {"type": "string"},
            "stronger": {"type": "string", "enum": ["a", "b", "equal"]},
            "a": _SIDE,
            "b": _SIDE,
            "differences": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "aspect": {"type": "string"},
                        "a": {"type": "string"},
                        "b": {"type": "string"},
                        "better": {"type": "string", "enum": ["a", "b", "equal"]},
                    },
                    "required": ["aspect", "a", "b", "better"],
                },
            },
            "learn_a": {"type": "array", "items": {"type": "string"}},
            "learn_b": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["verdict", "stronger", "a", "b", "differences", "learn_a", "learn_b"],
    },
}


def system_compare(stage: int) -> str:
    """Системный промпт: те же правила оценки, что у разборов этой роли, плюс задача сравнения."""
    seller = int(stage or 2) != 1
    rules = (_COMMON_RULES_SELLER + PHASE_GOALS) if seller else stage1_rules(_COMMON_RULES)
    return _TASK.format(role=STAGE_RU[2 if seller else 1], rules=rules)


# ── Данные одной стороны ─────────────────────────────────────────────────────

def load_side(analysis_id: int) -> Optional[dict]:
    """Всё, что нужно сравнению по одной переписке: строка анализа, текст, готовый разбор, цифры."""
    a = get_analysis_by_id(int(analysis_id))
    if not a:
        return None
    op = get_operator_by_id(a["operator_id"]) if a.get("operator_id") else None
    llm = get_llm_qualitative(a["id"])
    data = (llm or {}).get("data") if llm_has_result(llm) else None
    try:
        res = (json.loads(a.get("full_analysis_json") or "{}").get("results") or [])
    except Exception:
        res = []
    transcript = get_chat_transcript(a["id"]) or ""
    stamp = max(str(a.get("created_at") or ""), str(a.get("text_updated_at") or ""))[:10]
    title = get_batch_titles([a.get("batch_id")]).get(a.get("batch_id")) or ""
    try:
        daily = daily_rounds(transcript, date.fromisoformat(stamp)) if transcript else None
    except Exception:
        logger.exception("daily rounds failed for analysis %s", a["id"])
        daily = None
    metrics = (res[0].get("metrics") or {}) if len(res) == 1 and isinstance(res[0], dict) else {}
    return {
        "id": a["id"], "stage": int(a.get("stage") or 2), "uploaded_by": a.get("uploaded_by"),
        "client": a.get("client_name") or "Собеседник", "operator": (op or {}).get("name") or "—",
        "batch_id": a.get("batch_id"), "created_at": a.get("created_at") or "",
        "title": title, "title_show": "" if _is_date_title(title, a.get("created_at")) else title,
        "interim": bool(a.get("interim")), "messages": a.get("parsed_messages"),
        "transcript": transcript,
        "md": qual_md_from_llm(llm, a.get("client_name") or "Собеседник") if data or llm_has_result(llm) else "",
        "data": data if isinstance(data, dict) else None,
        "metrics": metrics,
        "reply": pool([safe_chat_replies(transcript if metrics else None, ref_day(a.get("created_at"), a.get("text_updated_at")),
                                         metrics.get("n_response"), metrics.get("median_response_seconds"), a["id"])]),
        "daily": daily, "row": a,
    }


def _nice_day(created_at) -> str:
    day = str(created_at or "")[:10]
    return f"{day[8:10]}.{day[5:7]}.{day[0:4]}" if len(day) == 10 else ""


def _is_date_title(title: str, created_at) -> bool:
    """Название загрузки — просто её дата («23.11.2026»): рядом с датой его не повторяем."""
    return bool(title) and title.strip() == _nice_day(created_at)


def src_key(a: dict, b: dict) -> str:
    """Отпечаток того, что читал ИИ: поменялся текст или разбор — сравнение устарело.
    От порядка сторон не зависит."""
    parts = sorted(hashlib.sha256("\x00".join([s.get("transcript") or "", s.get("md") or "",
                                                 "interim" if s.get("interim") else ""]).encode("utf-8")).hexdigest()
                   for s in (a, b))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


# ── Вызов ИИ ─────────────────────────────────────────────────────────────────

def _side_block(letter: str, s: dict, stage: int) -> str:
    text = s["transcript"]
    if int(stage or 2) == 1:
        text = annotate_stage1(text)
    mark = " (ещё идёт — выгружена до финала)" if s.get("interim") else ""
    return (
        f"=== ПЕРЕПИСКА {letter}: оператор {s['operator']}, собеседник {s['client']}{mark} ===\n"
        f"--- готовый разбор переписки {letter} ---\n{s.get('md') or 'Разбора пока нет: сравнивай по тексту.'}\n\n"
        f"--- текст переписки {letter} ---\n{text}\n"
    )


_WHO = re.compile(r"^\s*(собеседник|оператор)\s*:\s*", re.IGNORECASE)


def _norm(text) -> str:
    """Для сверки цитаты с текстом: только буквы и цифры — знаки, смайлы и пробелы не мешают."""
    t = _WHO.sub("", str(text or "")).lower().replace("ё", "е")
    return " ".join(re.findall(r"\w+", t))


def _clean(result: dict, a: dict, b: dict) -> dict:
    """Привести ответ ИИ к виду для показа: только известные поля, пустое и дубли убрать,
    цитату, которой нет в тексте ЭТОЙ переписки, снять (пункт остаётся без цитаты)."""
    hay = {"a": f" {_norm(a['transcript'])} ", "b": f" {_norm(b['transcript'])} "}

    def points(side: str, key: str) -> List[dict]:
        box = result.get(side)
        out, seen = [], set()
        for p in ((box.get(key) if isinstance(box, dict) else None) or [])[:6]:
            if not isinstance(p, dict):
                continue
            text = str(p.get("text") or "").strip()
            if not text or text.lower() in seen:
                continue
            seen.add(text.lower())
            quote = str(p.get("quote") or "").strip().strip("«»\"")
            # Чья реплика: ИИ помечает слова собеседника «Собеседник: …» — подпись храним отдельно
            m = _WHO.match(quote)
            who = "client" if m and m.group(1).lower() == "собеседник" else "operator"
            quote = _WHO.sub("", quote).strip().strip("«»\"")
            q = _norm(quote)
            # Целыми словами и не короче двух слов: «окей» не должно «найтись» внутри чужого «окейно»
            if len(q) < 8 or f" {q} " not in hay[side]:
                quote = ""
            out.append({"text": text, "quote": quote, "who": who if quote else ""})
        return out

    def better(v) -> str:
        return v if v in ("a", "b", "equal") else "equal"

    diffs = []
    for d in (result.get("differences") or [])[:8]:
        if isinstance(d, dict) and str(d.get("aspect") or "").strip() and (d.get("a") or d.get("b")):
            diffs.append({"aspect": str(d["aspect"]).strip(), "a": str(d.get("a") or "").strip(),
                          "b": str(d.get("b") or "").strip(), "better": better(d.get("better"))})
    strs = lambda xs: [str(x).strip() for x in (xs or [])[:4] if str(x or "").strip()]
    return {
        "verdict": str(result.get("verdict") or "").strip(), "stronger": better(result.get("stronger")),
        "a": {"strengths": points("a", "strengths"), "weaknesses": points("a", "weaknesses")},
        "b": {"strengths": points("b", "strengths"), "weaknesses": points("b", "weaknesses")},
        "differences": diffs, "learn_a": strs(result.get("learn_a")), "learn_b": strs(result.get("learn_b")),
    }


@llm_purpose("compare")
def compare_dialogues(a: dict, b: dict, stage: int = 2) -> dict:
    """Один запрос к ИИ: сравнить переписку a (на странице слева) с b. → очищенный результат."""
    for s in (a, b):
        if not has_messages(s.get("transcript")):
            raise LLMCallError(f"В переписке с «{s['client']}» нет текста — сравнивать нечего. Загрузите её файл заново.")
    user = (
        f"Сравни две переписки {STAGE_RU[1 if int(stage or 2) == 1 else 2]}.\n\n"
        + _side_block("А", a, stage) + "\n" + _side_block("Б", b, stage)
    )
    raw = _strip_leaks(_call_claude_structured(system_compare(stage), user, COMPARE_TOOL, max_tokens=8000))
    result = _clean(raw if isinstance(raw, dict) else {}, a, b)
    if not result["verdict"] and not result["differences"]:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return result


def run_compare(a_id: int, b_id: int) -> None:
    """Фоновая задача: сравнить и сохранить. Пара уже занята (db.claim_comparison)."""
    try:
        a, b = load_side(a_id), load_side(b_id)
        if not a or not b:
            fail_comparison(a_id, b_id, "Одну из переписок удалили — сравнивать не с чем.")
            return
        with llm_context(analysis_id=a["id"], operator_id=a["row"].get("operator_id")):   # учёт расходов
            result = compare_dialogues(a, b, a["stage"])
        result["a_id"], result["b_id"] = a["id"], b["id"]
        save_comparison(a_id, b_id, result, answered_model(_model()), src_key(a, b))
    except (LLMConfigError, LLMCallError) as e:
        fail_comparison(a_id, b_id, str(e))
    except Exception:
        logger.exception("compare %s vs %s failed", a_id, b_id)
        fail_comparison(a_id, b_id, errors.AI_INTERNAL)


# ── Таблица «все данные рядом» (без ИИ) ──────────────────────────────────────

_CRITERIA = (("emotion", "Эмоциональность"), ("human", "Человечность"), ("reactions", "Реакции"),
             ("balance", "Баланс"), ("finale", "Финал"), ("sale", "Продажа"))
_PHASES = (("f2", "Ф2 · доверие и цели"), ("f3", "Ф3 · возражения"), ("f4", "Ф4 · желание купить"))
_PHASE_RU = {"achieved": "пройдена", "partial": "частично", "failed": "провал", "not_reached": "не дошли"}
_PHASE_RANK = {"achieved": 3, "partial": 2, "failed": 1, "not_reached": 0}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _reply_text(r: dict) -> Optional[str]:
    if r.get("all_late"):
        return "все ответы позже 2 часов"
    if r.get("median") is None:
        return None
    return fmt_dur(r["median"]) + (" · мало данных" if r.get("few") else "")



def pair_rows(a: dict, b: dict) -> List[dict]:
    """Строки таблицы: label, a, b (текст для показа), better — a / b / "" (там, где понятно, что лучше),
    group — заголовок раздела перед строкой."""
    rows: List[dict] = []

    def add(group: str, label: str, va, vb, fmt=lambda v: v, higher: Optional[bool] = None, title: str = ""):
        if va is None and vb is None:
            return
        ta, tb = (fmt(va) if va is not None else "—"), (fmt(vb) if vb is not None else "—")
        better = ""
        # Отметка «лучше» — только когда разница видна в показанных числах (7.04 и 7.01 — обе «7.0»)
        if higher is not None and _num(va) and _num(vb) and va != vb and ta != tb:
            better = "a" if (va > vb) == higher else "b"
        rows.append({"group": group, "label": label, "title": title, "better": better, "a": ta, "b": tb})

    da, db = a.get("data") or {}, b.get("data") or {}
    g = "Оценки ИИ"
    add(g, "Оценка ИИ", da.get("overall"), db.get("overall"), lambda v: f"{v:.1f} / 10" if _num(v) else "—", True)
    sa, sb = da.get("scores") or {}, db.get("scores") or {}
    for key, label in _CRITERIA:
        add(g, label, sa.get(key) if _num(sa.get(key)) else None, sb.get(key) if _num(sb.get(key)) else None,
            lambda v: str(v), True)
    chance = "Готовность клиента купить" if (da.get("phases") or db.get("phases")) else "Шанс продолжения"
    add(g, chance, da.get("continuation_chance"), db.get("continuation_chance"), lambda v: f"{v} / 10", True)
    add(g, "Тип собеседника", da.get("client_type"), db.get("client_type"))

    if a.get("stage") == 2:
        pa, pb = da.get("phases") or {}, db.get("phases") or {}
        for key, label in _PHASES:
            xa, xb = (pa.get(key) or {}).get("status"), (pb.get(key) or {}).get("status")
            if not xa and not xb:
                continue
            # «Не дошли» ни с чем не сравниваем: это не лучше и не хуже провала
            ra = _PHASE_RANK.get(xa) if xa != "not_reached" else None
            rb = _PHASE_RANK.get(xb) if xb != "not_reached" else None
            rows.append({"group": "Фазы продажника", "label": label, "title": "",
                         "a": _PHASE_RU.get(xa, "—"), "b": _PHASE_RU.get(xb, "—"),
                         "better": "" if ra is None or rb is None or ra == rb else ("a" if ra > rb else "b")})

    g = "Цифры переписки"
    ma, mb = a.get("metrics") or {}, b.get("metrics") or {}
    add(g, "Сообщений", a.get("messages"), b.get("messages"), lambda v: str(v))
    ra, rb = a.get("reply") or {}, b.get("reply") or {}
    if any(r.get("few") or r.get("all_late") for r in (ra, rb)):       # по 1–4 ответам «лучше» не говорим
        add(g, "Медиана времени ответа", _reply_text(ra), _reply_text(rb), title="Паузы дольше 2 часов не считаются")
    else:
        add(g, "Медиана времени ответа", ma.get("median_response_seconds"), mb.get("median_response_seconds"), fmt_dur, False,
            "Паузы дольше 2 часов не считаются")
    add(g, "Объём текста: оператор / собеседник",
        ma.get("ratio_operator_over_client") if ma.get("chars_client") else None,
        mb.get("ratio_operator_over_client") if mb.get("chars_client") else None, lambda v: f"{v:.2f}")
    ya, yb = a.get("daily") or {}, b.get("daily") or {}
    add(g, "Дней в переписке", ya.get("n_days"), yb.get("n_days"), lambda v: str(v))
    add(g, "Дней, когда оператор писал", ya.get("active"), yb.get("active"), lambda v: str(v))
    add(g, "Дней, когда собеседник писал, а оператор нет", ya.get("missed"), yb.get("missed"), lambda v: str(v), False)
    add(g, "Кругов оператора в среднем за день", ya.get("avg"), yb.get("avg"), lambda v: f"{v:.1f}",
        title="Круг — сообщения оператора подряд, пока не ответил собеседник")
    return rows


_ERA_RANK = {"old": 0, "new": 1, "strict": 2}


def scale_note(a: dict, b: dict) -> str:
    """Разборы по разным шкалам — баллы напрямую не сравнить; называем тот, что оценён мягче."""
    if not a.get("data") or not b.get("data"):
        return ""
    xa, xb = (_ERA_RANK[scale_era(x["data"])] for x in (a, b))
    if xa == xb:
        return ""
    old = a if xa < xb else b
    return (f"Разбор переписки с «{old['client']}» сделан по прежней, более мягкой шкале — баллы двух переписок "
            "напрямую не сравнить. Пересоздайте этот разбор в его отчёте.")


# ── История сравнений ────────────────────────────────────────────────────────

HISTORY_LIMIT = 200


def history(uploaded_by: Optional[int]) -> List[dict]:
    """Сохранённые сравнения, доступные пользователю, свежие первыми: кто с кем, когда и чем кончилось.
    Стороны стоят в том порядке, в каком пару сравнивал ИИ, — ссылка открывает результат без переадресации.
    uploaded_by=None — все (главный админ), иначе только пары из своих загрузок."""
    out = []
    for r in list_comparisons(uploaded_by, HISTORY_LIMIT):
        lo = {"id": r["lo_id"], "client": r.get("lo_client") or "Собеседник", "operator": r.get("lo_operator") or "—"}
        hi = {"id": r["hi_id"], "client": r.get("hi_client") or "Собеседник", "operator": r.get("hi_operator") or "—"}
        a, b = (hi, lo) if r.get("a_id") == hi["id"] else (lo, hi)
        has_result = bool(r.get("has_result"))
        status = r.get("status") or ""
        out.append({
            "a": a, "b": b, "stage": int(r.get("stage") or 2),
            "at": (r.get("created_at") if has_result else r.get("started_at")) or "",
            # done — готово; running — идёт сейчас; error — не получилось (прошлый результат, если был, цел)
            "state": "running" if status == "running" else ("done" if has_result else "error"),
            "stronger": r.get("stronger") if has_result and r.get("stronger") in ("a", "b", "equal") else None,
            "by": r.get("by_name") or "",
        })
    return out


# ── Выбор переписок ──────────────────────────────────────────────────────────

def picker_chats(uploaded_by: Optional[int]) -> List[dict]:
    """Переписки, доступные пользователю, для списков выбора: оператор → загрузка → переписка.
    uploaded_by=None — все (главный админ), иначе только свои загрузки."""
    rows = get_upload_rows(uploaded_by)
    titles = get_batch_titles([r.get("batch_id") for r in rows])
    out = []
    for r in rows:
        nice = _nice_day(r.get("created_at")) or "без даты"
        key = r.get("batch_id") or f"solo{r['id']}"
        title = titles.get(r.get("batch_id")) or ""
        if _is_date_title(title, r.get("created_at")):
            title = ""
        out.append({
            "id": r["id"], "stage": int(r.get("stage") or 2), "op": r.get("operator_name") or "—",
            "batch": key, "batch_label": f"{title} · {nice}" if title else f"Загрузка от {nice}",
            "client": r.get("client_name") or "Собеседник",
            "overall": r["ai_overall"] if _num(r.get("ai_overall")) else None,
        })
    return out
