"""Разметка переписки продажника по справочнику (seller_taxonomy) для базы продажника.

Два запроса к Opus на переписку: разметка и независимая проверка. Цитаты сверяет код.
У обоих запросов один и тот же префикс (system + блок переписки) и один output_config:
проверка читает переписку из кэша. Смена схемы между запросами кэш сбрасывает.
Итог по пункту — merge(); главнее ИИ — «повода не было» от кода (code_na) и ручные отметки
(они накладываются при показе, в seller_base).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from app import errors, jobs
from app.db import (INTERIM_CHANGED_SRC, claim_seller_tag, fail_seller_tag, interim_changed, get_analysis_by_id, get_chat_transcript, get_seller_tags,
                    pulse_seller_tag, release_seller_tag, save_seller_tag, text_stamp, touch_seller_tag)
from app.services import budget, seller_taxonomy as T
from app.services.ai_auto import auto_ai, auto_off_for
from app.services.llm_analysis import (LLMCallError, LLMConfigError, _TIMEOUT_LONG, _call_json_output, _norm_words,
                                       _strict_schema, has_messages)
from app.services.llm_usage import llm_context, llm_purpose
from app.services.qual_prompts import PHASE_GOALS
from src.empty_mark import strip_marks

logger = logging.getLogger("analis.seller_tags")

MAX_TOKENS = 32000                 # раздумья при effort high входят в лимит
EFFORT = "high"
MIN_QUOTE_WORDS = 3
_PHASE_RU = {"achieved": "пройдена", "partial": "частично", "failed": "провал", "not_reached": "не дошли"}


def tag_model() -> str:
    """Модель разметки (Opus): ANTHROPIC_SELLER_MODEL, по умолчанию claude-opus-5-5."""
    return (os.environ.get("ANTHROPIC_SELLER_MODEL") or "").strip() or "claude-opus-5-5"


def _methodology() -> str:
    try:
        return (Path(__file__).resolve().parents[2] / "docs" / "methodology" / "Методичка_этап2.md").read_text(encoding="utf-8").strip()
    except OSError:
        logger.exception("Методичка_этап2.md не прочитана — разметка без неё")
        return ""


SYSTEM = f"""\
Ты проверяешь переписку продажника («Оператор») с собеседником в VK/Telegram для базы продажника.
Оператор нативно подводит собеседника к желанию купить инсайд. По каждому пункту справочника реши:
yes — в переписке это есть, и ты можешь показать дословную цитату; no — этого нет;
na — повода не было (например, до этой фазы разговор не дошёл).
Одно место переписки — один пункт: не ставь одну и ту же реплику двум ошибкам.
Не противоречь фазам из разбора без цитаты: если Ф2 по разбору пройдена, «Ни разу не спросил о целях»
возможно только с цитатой, где видно, что вопроса не было.

=== МЕТОДИЧКА ЭТАПА 2 ===
{_methodology()}

=== ПРАВИЛА ФАЗ ===
{PHASE_GOALS.strip()}

=== СПРАВОЧНИК ===
{T.taxonomy_text()}

=== КАК ОТВЕЧАТЬ ===
Ответ — JSON по схеме: items — по одному элементу на каждый код справочника; added — пропущенные пункты.
quote — дословная реплика из переписки без метки времени и имени автора, не пересказ.
why — одна фраза обычным языком. Поля, которые в этом задании не нужны, оставляй пустыми строками.
"""

_ITEM = {"type": "object", "additionalProperties": False,
         "properties": {"code": {"type": "string", "enum": T.AI_CODES},
                        "state": {"type": "string", "enum": ["yes", "no", "na"]},
                        "quote": {"type": "string"}, "why": {"type": "string"},
                        "verdict": {"type": "string", "enum": ["confirm", "reject", ""]},
                        "verdict_why": {"type": "string"}},
         "required": ["code", "state", "quote", "why", "verdict", "verdict_why"]}
_ADDED = {"type": "object", "additionalProperties": False,
          "properties": {"code": {"type": "string", "enum": T.AI_CODES}, "quote": {"type": "string"},
                         "why": {"type": "string"}},
          "required": ["code", "quote", "why"]}
SCHEMA = _strict_schema({"type": "object", "additionalProperties": False,
                         "properties": {"items": {"type": "array", "items": _ITEM},
                                        "added": {"type": "array", "items": _ADDED}},
                         "required": ["items", "added"]})

TASK_TAG = ("Задание: разметка. Для КАЖДОГО кода справочника дай элемент items с state yes/no/na; "
            "для yes — quote и why. verdict и verdict_why — пустые строки, added — пустой список.")
TASK_CHECK = ("Задание: независимая проверка. Ниже — отметки yes, которые поставил другой проверяющий. "
              "Перечитай переписку сам. Для каждой отметки дай элемент items с тем же code, state yes, "
              "verdict confirm (есть, цитата подтверждает) или reject (нет) и verdict_why — почему. "
              "Если видишь пункт, который пропущен, добавь его в added с дословной цитатой. "
              "Остальные поля — пустые строки.\n\nОтметки:\n")


def _phases_line(phases: Optional[dict]) -> str:
    if not isinstance(phases, dict) or not phases.get("reached"):
        return "Фазы по разбору: не определены."
    parts = [f"Дошли до Ф{phases['reached']}"]
    for k in ("f2", "f3", "f4"):
        st = (phases.get(k) or {}).get("status") if isinstance(phases.get(k), dict) else None
        if st:
            parts.append(f"Ф{k[1]}: {_PHASE_RU.get(st, st)}")
    return "Фазы по разбору: " + "; ".join(parts) + "."


def transcript_block(transcript: str, phases: Optional[dict], interim: bool) -> dict:
    text = (_phases_line(phases) + "\n" + ("Переписка ещё идёт — финала пока не было.\n" if interim else "")
            + "\n=== ТЕКСТ ПЕРЕПИСКИ ===\n" + (transcript or ""))
    return {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}


def _payload(block: dict, task: str, model: str) -> dict:
    """Запрос в том же виде, что собирают _ask_* (для тестов): system, messages, output_config."""
    return {"model": model, "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [block, {"type": "text", "text": task}]}],
            "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": EFFORT}}


def yes_items(tag: dict, na: Set[str]) -> List[dict]:
    out = []
    for it in _items(tag):
        if it["state"] == "yes" and it["code"] not in na:
            out.append({"code": it["code"], "quote": it.get("quote") or "", "why": it.get("why") or ""})
    return sorted(out, key=lambda x: T.AI_CODES.index(x["code"]))


def _check_task(tag: dict, na: Set[str]) -> str:
    return TASK_CHECK + json.dumps(yes_items(tag, na), ensure_ascii=False, sort_keys=True)


def build_requests(transcript: str, phases: Optional[dict], interim: bool, tag_answer: dict,
                   model: str = None) -> Tuple[dict, dict]:
    """(запрос разметки, запрос проверки) — только для тестов; _ask_* собирают запрос сами
    (_call_json_output). Префикс у них один."""
    m = model or tag_model()
    block = transcript_block(transcript, phases, interim)
    na = T.code_na(phases, interim)
    return _payload(block, TASK_TAG, m), _payload(block, _check_task(tag_answer, na), m)


# ── Цитаты и сведение ─────────────────────────────────────────────────────────

def _strip_author(q: str, client_name: str) -> str:
    q = re.sub(r"^\s*\[[^\]\n]*\]\s*", "", q or "")
    names = ["Оператор(?: \\([^)]*\\))?", "Собеседник"] + ([re.escape(client_name)] if client_name else [])
    q = re.sub(rf"^\s*(?:{'|'.join(names)})\s*:\s*", "", q, flags=re.I)
    return q.strip().strip("«»\"'“”„ ")


def quote_found(quote: str, transcript: str, client_name: str = "") -> bool:
    """Цитата есть в переписке: после снятия подписи автора и кавычек, по кускам между многоточиями —
    по порядку, с границами слов (как expand_signal_quotes). Меньше MIN_QUOTE_WORDS слов всего или
    ни одного куска в MIN_QUOTE_WORDS слов — не доказательство (слова, надёрганные отовсюду)."""
    q = _strip_author(str(quote or ""), client_name)
    parts = [_norm_words(p) for p in re.split(r"\.{3}|…", q)]
    parts = [p for p in parts if p]
    if not parts or sum(len(p.split()) for p in parts) < MIN_QUOTE_WORDS \
            or max(len(p.split()) for p in parts) < MIN_QUOTE_WORDS:
        return False
    hay = f" {_norm_words(strip_marks(transcript or ''))} "
    pos = 0
    for p in parts:
        i = hay.find(f" {p} ", pos)
        if i < 0:
            return False
        pos = i + len(p) + 1                    # пробел после куска — левая граница следующего
    return True


_MSG_RE = re.compile(r"^\s*\[[^\]\n]*\]\s*([^:\n]{1,80}?)\s*:\s?(.*)$")


def quote_author(quote: str, transcript: str, client_name: str = "") -> Optional[str]:
    """Чья реплика в цитате: seller (продажник — «Оператор» в переписке) | client | None (не нашли, кусок есть
    у обеих сторон или куски цитаты — из реплик разных сторон). Каждый кусок (между многоточиями) ищем в одном сообщении."""
    q = _strip_author(str(quote or ""), client_name)
    parts = [p for p in (_norm_words(x) for x in re.split(r"\.{3}|…", q)) if p]
    if not parts:
        return None
    msgs: List[List[str]] = []                      # [автор, текст] — продолжение сообщения без метки — к нему же
    for line in strip_marks(transcript or "").splitlines():
        m = _MSG_RE.match(line)
        if m:
            msgs.append([m.group(1), m.group(2)])
        elif msgs:
            msgs[-1][1] += " " + line
    norm = [("seller" if re.match(r"оператор\b", who.strip(), re.I) else "client", f" {_norm_words(text)} ")
            for who, text in msgs]
    who_all = set()
    for p in parts:
        found = {who for who, text in norm if f" {p} " in text}
        if len(found) != 1:
            return None
        who_all |= found
    return who_all.pop() if len(who_all) == 1 else None


_INLINE_QUOTE_RE = re.compile(r"«([^«»\n]{1,300})»")


def quote_sides(transcripts: List[str]) -> List[Tuple[str, str]]:
    """Сообщения переписок для quote_marks: [(seller | client, нормализованный текст)] — разбор один раз на страницу."""
    msgs: List[Tuple[str, str]] = []
    for tr in transcripts:
        cur: List[List[str]] = []
        for line in strip_marks(tr or "").splitlines():
            m = _MSG_RE.match(line)
            if m:
                cur.append([m.group(1), m.group(2)])
            elif cur:
                cur[-1][1] += " " + line
        msgs += [("seller" if re.match(r"оператор\b", who.strip(), re.I) else "client", f" {_norm_words(t)} ")
                 for who, t in cur]
    return msgs


def quote_marks(text: str, msgs: List[Tuple[str, str]]) -> List[Tuple[str, Optional[str]]]:
    """Текст ИИ с цитатами «…» → части [(кусок, кто)], чтобы подписать, чьи это слова; msgs — из quote_sides.
    кто: None — обычный текст; у цитаты seller | client — дословно нашлись у одной стороны;
    "nf_seller" | "nf_client" — дословно нет, но все слова есть в одном сообщении этой стороны (пересказ);
    "nf" — ни дословно, ни всеми словами в одном сообщении нет (пример или пересказ ИИ);
    "" — без подписи: меньше 2 слов, название пункта справочника, слова есть у обеих сторон или сверять не с чем."""
    text = str(text or "")
    titles = {_norm_words(it.get("title") or "") for it in T.ITEMS}
    out: List[Tuple[str, Optional[str]]] = []
    pos = 0
    for m in _INLINE_QUOTE_RE.finditer(text):
        if m.start() > pos:
            out.append((text[pos:m.start()], None))
        q = m.group(1)
        parts = [p for p in (_norm_words(x) for x in re.split(r"\.{3}|…", q)) if p]
        who = ""
        if msgs and parts and sum(len(p.split()) for p in parts) >= 2 and " ".join(parts) not in titles:
            sides = [{s for s, t in msgs if f" {p} " in t} for p in parts]
            if any(not s for s in sides):
                # дословно нет; все слова цитаты — в одном сообщении одной стороны: пересказ её слов
                words = {w for p in parts for w in p.split()}
                near = {s for s, t in msgs if all(f" {w} " in t for w in words)}
                who = "nf_" + next(iter(near)) if len(near) == 1 else ("nf" if not near else "")
            elif all(len(s) == 1 for s in sides) and len(set.union(*sides)) == 1:
                who = next(iter(sides[0]))
        out.append((q, who))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], None))
    return out


def _list(raw, key: str) -> list:
    """raw[key], если это список; иначе (кривой ответ ИИ) — пусто."""
    v = raw.get(key) if isinstance(raw, dict) else None
    return v if isinstance(v, list) else []


def _items(raw) -> List[dict]:
    """Элементы ответа с известными кодами, по первому вхождению кода."""
    out, seen = [], set()
    for it in _list(raw, "items"):
        if isinstance(it, dict) and it.get("code") in T.AI_CODES and it["code"] not in seen \
                and it.get("state") in ("yes", "no", "na"):
            seen.add(it["code"])
            out.append(it)
    return out


def merge(tag: dict, check: dict, transcript: str, client_name: str, na: Set[str]) -> Dict[str, dict]:
    """Итог разметки по пунктам: yes | no | na | disputed («под вопросом»). Пункта, который ИИ пропустил,
    в итоге нет — на странице он «не размечен». См. таблицу «Итог по пункту» в описании."""
    res: Dict[str, dict] = {}
    checks = {it["code"]: it for it in _list(check, "items")
              if isinstance(it, dict) and it.get("code") in T.AI_CODES}   # у проверки state не обязателен — важен verdict
    for it in _items(tag):
        code, v = it["code"], T.BY_CODE[it["code"]]["v"]
        if code in na:
            res[code] = {"state": "na", "v": v, "by": "code"}
            continue
        if it["state"] != "yes":
            res[code] = {"state": it["state"], "v": v}
            continue
        q, why = str(it.get("quote") or "")[:400], str(it.get("why") or "")[:300]
        c = checks.get(code) or {}
        if not quote_found(q, transcript, client_name):
            state, note = "disputed", "цитата не найдена в переписке"
        elif c.get("verdict") == "confirm":
            state, note = "yes", ""
        elif c.get("verdict") == "reject":
            state, note = "disputed", "проверка не подтвердила: " + str(c.get("verdict_why") or "без причины")[:200]
        else:
            state, note = "disputed", "проверка не ответила по этому пункту"
        res[code] = {"state": state, "v": v, "quote": q, "why": why, "check_note": note}
    for code in na:                      # пункты, которые ИИ пропустил, но у которых повода не было
        if code in T.AI_CODES and code not in res:
            res[code] = {"state": "na", "v": T.BY_CODE[code]["v"], "by": "code"}
    for a in _list(check, "added"):
        code = a.get("code") if isinstance(a, dict) else None
        if code in T.AI_CODES and code not in na and res.get(code, {}).get("state") in (None, "no") \
                and quote_found(str(a.get("quote") or ""), transcript, client_name):
            res[code] = {"state": "disputed", "v": T.BY_CODE[code]["v"], "quote": str(a.get("quote"))[:400],
                         "why": str(a.get("why") or "")[:300], "check_note": "добавлено при проверке"}
    _one_event_one_item(res)
    return res


def _one_event_one_item(res: Dict[str, dict]) -> None:
    """Одна цитата у двух ошибок — остаётся подтверждённая критичная, потом другая подтверждённая, потом «под
    вопросом»; при равенстве — та, что раньше в справочнике (пункты фаз раньше «Общения»). «Ломает легенду» не участвует: противоречие своим словам — отдельная ошибка, даже если
    в той же реплике продажник ещё и дожимал или ушёл от довода.
    Цитата короче MIN_QUOTE_WORDS слов (пустая у ошибок «нет чего-то») — не место в переписке: не занимает
    и не сверяется. Сверка по границам слов."""
    taken: List[Tuple[str, str]] = []           # (нормализованная цитата, код)
    codes = [i["code"] for i in T.ERRORS if i["code"] in res and i["code"] != "e_legend"]
    # подтверждённая критичная, другие подтверждённые, «под вопросом»; внутри — порядок справочника
    codes.sort(key=lambda c: 2 if res[c]["state"] != "yes" else 0 if c in T.CRITICAL else 1)
    for code in codes:
        r = res[code]
        if r["state"] not in ("yes", "disputed"):
            continue
        q = _norm_words(_strip_author(r.get("quote") or "", ""))
        if len(q.split()) < MIN_QUOTE_WORDS:
            continue
        hit = next((c for tq, c in taken if f" {q} " in f" {tq} " or f" {tq} " in f" {q} "), None)
        if hit:
            r.update(state="no", check_note=f"то же место уже засчитано как «{T.BY_CODE[hit]['title']}»")
        else:
            taken.append((q, code))


# ── Вызовы ИИ ────────────────────────────────────────────────────────────────

@llm_purpose("seller_tag")
def _ask_tag(block: dict, model: str) -> dict:
    return _call_json_output(SYSTEM, [block, {"type": "text", "text": TASK_TAG}], SCHEMA, MAX_TOKENS,
                             model=model, timeout=_TIMEOUT_LONG, effort=EFFORT, retry_unsent_only=True)


@llm_purpose("seller_check")
def _ask_check(block: dict, task: str, model: str) -> dict:
    return _call_json_output(SYSTEM, [block, {"type": "text", "text": task}], SCHEMA, MAX_TOKENS,
                             model=model, timeout=_TIMEOUT_LONG, effort=EFFORT, retry_unsent_only=True)


# ── Исполнитель ──────────────────────────────────────────────────────────────

SELLER_CONCURRENCY = 4
WARM_SECONDS = 240          # кэш живёт 5 минут: после паузы первый запрос идёт один
_sem = threading.BoundedSemaphore(SELLER_CONCURRENCY)
_warm_lock = threading.Lock()
_warm_until = 0.0


def _phases_of(a: dict) -> Optional[dict]:
    try:
        q = json.loads(a.get("llm_qualitative_json") or "null")
    except (TypeError, ValueError):
        return None
    ph = ((q or {}).get("data") or {}).get("phases") if isinstance(q, dict) else None
    return ph if isinstance(ph, dict) else None


def _analysis_ready(a: dict) -> bool:
    try:
        q = json.loads(a.get("llm_qualitative_json") or "null")
    except (TypeError, ValueError):
        return False
    return isinstance(q, dict) and bool(q.get("md")) and isinstance(q.get("data"), dict)


def run_tag(aid: int, token: str) -> None:
    """Разметить одну переписку, занятую claim_seller_tag(token). Ошибка — в строку seller_tags."""
    rerun = False
    try:
        src = touch_seller_tag(aid, token)
        if src is None:
            return
        a = get_analysis_by_id(aid)
        if not a:
            fail_seller_tag(aid, errors.NOT_FOUND, token)
            return
        transcript = get_chat_transcript(aid) or ""
        if not has_messages(transcript):
            fail_seller_tag(aid, errors.SELLER_NO_MESSAGES, token)
            return
        phases, interim = _phases_of(a), bool(a.get("interim"))
        na = T.code_na(phases, interim)
        block, model = transcript_block(transcript, phases, interim), tag_model()
        with llm_context(analysis_id=aid, operator_id=a.get("operator_id"), stage=2):
            tag = _ask_tag(block, model)
            if not _items(tag):                   # пункты na от кода есть всегда — проверяем сам ответ ИИ
                raise LLMCallError(errors.AI_BAD_ANSWER)   # до платной проверки
            pulse_seller_tag(aid, token)
            check = _ask_check(block, _check_task(tag, na), model)
        result = merge(tag, check, transcript, a.get("client_name") or "", na)
        for c in T.AI_CODES:             # пропущенный ИИ пункт — не то же, что новый в справочнике (B.rules_changed)
            result.setdefault(c, {"state": "skipped", "v": T.BY_CODE[c]["v"]})
        if interim_changed(aid, interim):
            src, rerun = INTERIM_CHANGED_SRC, True     # отметку сменили, пока ИИ размечал — разметить заново
        save_seller_tag(aid, token, {"src": src, "result": result, "raw": {"tag": tag, "check": check},
                                     "phases": phases, "model": model})
    except (LLMConfigError, LLMCallError) as e:
        fail_seller_tag(aid, str(e), token)
    except Exception:
        logger.exception("seller tag %s failed", aid)
        fail_seller_tag(aid, errors.AI_INTERNAL, token)
    finally:
        _after_tag(aid)
    if rerun:
        try:
            after_analysis(aid)
        except Exception:
            logger.exception("seller tag %s: rerun after interim change failed", aid)


def _after_tag(aid: int) -> None:
    """Конец разметки переписки (успех или ошибка) — будим вывод по её загрузке и по следующей (seller_notes.wake)."""
    try:
        from app.services import seller_notes      # поздний импорт: seller_notes импортирует seller_tags
        seller_notes.wake(aid)
    except Exception:                              # и сломанный модуль, и сбой вывода — видны в журнале
        logger.exception("seller note after tag %s failed", aid)


def _run_one(aid: int, token: str) -> None:
    global _warm_until
    with _sem:
        if time.monotonic() > _warm_until:
            with _warm_lock:
                if time.monotonic() > _warm_until:       # первый после паузы — один, остальные ждут его конца
                    run_tag(aid, token)
                    _warm_until = time.monotonic() + WARM_SECONDS
                    return
        run_tag(aid, token)
        _warm_until = max(_warm_until, time.monotonic() + WARM_SECONDS)


def _run_claimed(pairs: List[Tuple[int, str]]) -> None:
    """Очередь занятых переписок; хвост очереди получает пульс, чтобы не выглядеть зависшим.
    Потоков столько, сколько переписок; одновременно идут не больше SELLER_CONCURRENCY (_sem)."""
    threads = []
    for aid, token in pairs:
        t = threading.Thread(target=_run_one, args=(aid, token), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        while t.is_alive():
            t.join(timeout=60)
            for aid, token in pairs:
                try:
                    pulse_seller_tag(aid, token)  # чужие (уже готовые) метки не совпадут — UPDATE ничего не сделает
                except Exception:                 # БД занята — пульс в следующий раз, очередь не бросаем
                    logger.exception("seller tag pulse %s failed", aid)


def start_tags(ids: List[int]) -> int:
    """Занять и разметить переписки в фоне. → сколько поставлено в очередь (0 — все уже размечаются)."""
    pairs: List[Tuple[int, str]] = []
    try:
        for aid in ids:
            token = claim_seller_tag(int(aid))
            if token is not None:
                pairs.append((int(aid), token))
        if pairs and not jobs.start(f"seller-tag-{uuid.uuid4().hex[:8]}", _run_claimed, pairs):
            raise RuntimeError("seller tag job not started")
    except Exception:
        for aid, token in pairs:
            release_seller_tag(aid, token)
        logger.exception("seller tags not started")
        return 0
    return len(pairs)


def after_analysis(aid: int) -> None:
    """Готов новый разбор переписки — поставить её разметку, если нужно (см. «Когда запускается» в описании)."""
    if not auto_ai() or auto_off_for(aid):
        return
    a = get_analysis_by_id(aid)
    if not a or int(a.get("stage") or 2) != 2 or not _analysis_ready(a):
        return
    tag = get_seller_tags([aid]).get(aid)
    if tag and tag.get("result_json") and tag.get("src") == text_stamp(a):
        return
    st = budget.status()
    if st and st.get("level") == "over":
        return
    start_tags([aid])
