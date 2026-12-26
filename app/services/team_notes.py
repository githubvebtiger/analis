"""Вывод ИИ «что тренировать команде» на вкладке «Команда» (/sellers/team).

Вход — только цифры таблицы «пункт × продажник» (seller_base.team_matrix) и описания пунктов справочника:
без переписок, цитат и имён. Пишется только кнопкой (платно); вывод помнит отметку цифр (src) — если цифры
с тех пор изменились, страница показывает, что он устарел."""
from __future__ import annotations

import logging
import uuid

from app import errors, jobs
from app.db import claim_team_note, fail_team_note, get_team_note, save_team_note
from app.services import seller_base as B
from app.services import seller_taxonomy as T
from app.services.llm_analysis import LLMCallError, LLMConfigError, _TIMEOUT_LONG, _call_json_output
from app.services.llm_usage import llm_context, llm_purpose
from app.services.seller_notes import _cut
from app.services.seller_tags import tag_model

logger = logging.getLogger("analis.team_notes")

COST = 0.1          # оценка для подтверждения, $
MIN_OPS = 2         # «команда» — хотя бы двое продажников

_POINT = {"type": "object", "additionalProperties": False,
          "properties": {"code": {"type": "string"}, "text": {"type": "string"}}, "required": ["code", "text"]}
_TRAIN = {"type": "object", "additionalProperties": False,
          "properties": {"code": {"type": "string"}, "problem": {"type": "string"}, "practice": {"type": "string"}},
          "required": ["code", "problem", "practice"]}
TEAM_SCHEMA = {"type": "object", "additionalProperties": False,
               "properties": {"summary": {"type": "string"},
                              "train": {"type": "array", "items": _TRAIN},
                              "keep": {"type": "array", "items": _POINT}},
               "required": ["summary", "train", "keep"]}
TEAM_SYSTEM = """\
Ты тренер отдела продаж. Тебе дают посчитанные цифры по всей команде продажников: по каждому пункту справочника
(ошибки и сильные стороны) — у скольких продажников он встречался в их последних загрузках и в скольких переписках
команды из тех, где был повод. Переписок и цитат нет — опирайся на цифры и описания пунктов, цифры не пересчитывай
и не придумывай.
Задача — отделить общее от личного. Ошибка, которая есть у половины команды и больше, — повод для общей тренировки
или правки сценария, а не для разговора с одним человеком.
summary — 2–3 коротких предложения: какие проблемы общие для команды и что у неё уже получается.
train — 1–3 темы для общей тренировки, по важности: критичные ошибки (там важен каждый случай), потом самые
частые общие ошибки. code — код пункта из входа (только ошибки). problem — одно короткое предложение (до 200 знаков):
что именно команда делает не так, по описанию пункта. practice — 1–2 коротких предложения (до 300 знаков): как это
отработать на общей тренировке — упражнение, разбор, правило в сценарии. Пример фразы, если нужен, пиши без кавычек.
keep — 0–2 сильные стороны, которые есть почти у всех: что закрепить. code — код сильной стороны, text — одно
предложение.
Пункты с пометкой «мало данных» в train не бери. Цифры страница показывает рядом — в text их не повторяй,
в summary называй словами: «у 4 из 6 продажников». Фазы продажи называй словами, без кодов Ф2–Ф4.
Пиши просто, по-русски, без канцелярита и без тире-перечислений.
"""


def payload(m: dict) -> dict:
    lines = [f"Продажников в команде: {m['n_ops']}, переписок в их последних загрузках: {m['n_chats']}.", ""]
    for kind, head in (("error", "Ошибки"), ("strength", "Сильные стороны")):
        lines.append(head + ":")
        for r in m["rows"][kind]:
            it = T.BY_CODE[r["code"]]
            t = r["team"]
            share = f"в {t['yes']} из {t['applicable']} переписок" if t["applicable"] else "повода не было"
            marks = (" [критичная]" if r["critical"] else "") + (" [мало данных]" if r["few"] else "")
            lines.append(f"- {r['code']} «{it['title']}» ({T.SECTION_LABELS[r['section']]}){marks}: у {r['n_with']} из "
                         f"{r['n_app']} продажников, у которых был повод, {share}. Описание: {it.get('desc') or it['title']}")
        lines.append("")
    return {"system": TEAM_SYSTEM, "messages": [{"role": "user", "content": "\n".join(lines)}]}


@llm_purpose("team_note")
def _ask(p: dict) -> dict:
    return _call_json_output(p["system"], p["messages"][0]["content"], TEAM_SCHEMA, 6000,
                             model=tag_model(), timeout=_TIMEOUT_LONG, effort="medium", retry_unsent_only=True)


def clean(raw: dict, m: dict) -> dict:
    """Коды сверяем со справочником и с цифрами: в train — только ошибки, которые у кого-то были и не «мало данных»,
    в keep — только сильные стороны, которые кто-то показывал; повтор — первый."""
    by = {r["code"]: r for k in ("error", "strength") for r in m["rows"][k]}

    def fits(code, kind):
        r = by.get(code)
        return bool(r) and r["kind"] == kind and r["n_with"] > 0 and not (kind == "error" and r["few"])

    def pts(key, kind, lim, fields):
        out, seen = [], set()
        for p in raw.get(key) or []:
            code = p.get("code") if isinstance(p, dict) else None
            if code in T.BY_CODE and fits(code, kind) and code not in seen:
                item = {"code": code, **{f: _cut(str(p.get(f) or ""), cut) for f, cut in fields}}
                if any(item[f] for f, _ in fields):
                    seen.add(code)
                    out.append(item)
        return out[:lim]
    out = {"summary": _cut(str(raw.get("summary") or ""), 900),
           "train": pts("train", "error", 3, (("problem", 260), ("practice", 400))),
           "keep": pts("keep", "strength", 2, (("text", 300),))}
    if not out["summary"]:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return out


def _run(token: str, m: dict) -> None:
    """m — цифры, посчитанные при нажатии: src берём их же — если цифры поменяются за время запроса, вывод «устарел»."""
    try:
        with llm_context(stage=2):
            raw = _ask(payload(m))
        save_team_note(token, m["src"], clean(raw, m), tag_model())
    except (LLMConfigError, LLMCallError) as e:
        fail_team_note(token, str(e))
    except Exception:
        logger.exception("team note failed")
        fail_team_note(token, errors.AI_INTERNAL)


def start() -> str:
    """Кнопка «Написать вывод» → started | busy | nothing. Лимит расходов — в подтверждении, как у вывода продажника."""
    m = B.team_matrix()
    if m["n_ops"] < MIN_OPS or not any(r["n_with"] for r in m["rows"]["error"] + m["rows"]["strength"]):
        return "nothing"
    token = claim_team_note()
    if token is None:
        return "busy"
    try:
        ok = jobs.start(f"team-note-{uuid.uuid4().hex[:6]}", _run, token, m)
    except Exception:
        logger.exception("team note: start failed")
        ok = False
    if not ok:
        fail_team_note(token, errors.AI_INTERNAL)
        return "busy"
    return "started"


def state(src: str) -> dict:
    """Для страницы: вывод (если был), идёт ли запись, ошибка, устарел ли."""
    n = get_team_note()
    if not n:
        return {"result": None, "running": False, "error": "", "stale": False, "at": ""}
    result = B._j(n.get("result_json")) or None
    error = ((n.get("error") or errors.AI_INTERNAL) if n["status"] == "error" else
             errors.TEAM_NOTE_INTERRUPTED if n["dead"] else "")
    return {"result": result, "running": n["status"] == "running" and not n["dead"], "error": error,
            "stale": bool(result) and n.get("src") != src, "at": n.get("created_at") or ""}
