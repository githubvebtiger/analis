"""Вывод ИИ «что изменилось и над чем работать» по загрузке продажника.

maybe_start зовут в конце каждого исполнителя (разметка, разбор, исход) — через wake. Пишем, когда ждать нечего
(таблица готовности в описании) и вывода ещё нет. Повторно — только кнопкой «Обновить вывод» (force)."""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from app import errors, jobs
from app.db import claim_seller_note, fail_seller_note, get_seller_notes, llm_running_stale, outcome_dead, save_seller_note
from app.services import budget
from app.services import outcomes as O
from app.services import seller_base as B
from app.services.analyses_filter import upload_key
from app.services import seller_taxonomy as T
from app.services.llm_analysis import LLMCallError, LLMConfigError, _TIMEOUT_LONG, _call_json_output
from app.services.llm_usage import llm_context, llm_purpose
from app.services.seller_tags import tag_model     # seller_tags импортирует seller_notes поздно (в _after_tag) — цикла нет

logger = logging.getLogger("analis.seller_notes")

_POINT = {"type": "object", "additionalProperties": False,
          "properties": {"code": {"type": "string"}, "text": {"type": "string"}}, "required": ["code", "text"]}
NOTE_SCHEMA = {"type": "object", "additionalProperties": False,
               "properties": {"summary": {"type": "string"},
                              "work_on": {"type": "array", "items": _POINT},
                              "praise": {"type": "array", "items": _POINT}},
               "required": ["summary", "work_on", "praise"]}
NOTE_SYSTEM = """\
Ты наставник продажника. Тебе дают уже посчитанные цифры по всем загрузкам переписок одного продажника — от первой
до новой — и цитаты из новой. По каждому пункту: доля по загрузкам, «было» (первые загрузки вместе), «стало»
(последние загрузки вместе), «в новой загрузке» и готовый статус. Статусы посчитаны кодом с учётом того,
как мало переписок: им верь, сам тренды не выводи, цифры не пересчитывай и не придумывай новых — объясни их.
Не называй «держится», «исправлено» или «откат» пункт, у которого во входе другой статус; «похоже…» — это
ещё не точный вывод, так и подавай.
summary — 2–3 коротких предложения: где продажник сейчас по сравнению с первыми загрузками и что изменилось в последних.
work_on — 1–3 пункта «над чем работать», у каждого code — код пункта справочника из входа. Порядок важности:
критичная ошибка (статус «N случаев недавно» — важен каждый случай, даже один), откат, повторяется с самого
начала или почти всегда, новая ошибка или стало хуже. Если в прошлый раз советовали
пункт и он ещё не исправился, оставь его — не меняй фокус каждую неделю.
praise — 0–2 пункта: что исправлено и держится, что появилось или стало лучше, тоже с code. Хвали за то,
что продажник стал делать, а не за разовый скачок.
text у пункта — 1–2 коротких предложения (до 250 знаков): что именно продажник делает или стал делать и что делать дальше;
не больше одной короткой цитаты. В «» — только дословные слова из цитат входа; свой пример, как сказать
лучше или как не надо, пиши без кавычек — иначе читатель примет его за слова из переписки. Цифры и статус пункта страница показывает рядом — в text их не повторяй.
В summary цифры называй так же, как их видит читатель на странице: «было 4 из 5 (загрузка 1), стало 2 из 3
(загрузка 2)» — с номерами загрузок, без слов «окно» и «доля». У средних оценок и доли «дошли до желания купить»
во входе уже есть вывод («лучше», «хуже», «похоже…», «без заметных изменений», «шкалы оценок разные») — говори
об изменении только так, как там сказано: «без заметных изменений» — не рост и не падение.
Фазы продажи называй словами («дошли до желания купить»), без кодов вида Ф2–Ф4.
Пиши просто, по-русски, без канцелярита и без тире-перечислений.
"""


def _analysis_running(ch: dict) -> bool:
    q = B._j(ch["row"].get("llm_qualitative_json"))
    return isinstance(q, dict) and q.get("status") == "running" and not llm_running_stale(q)


def _waiting(chats) -> bool:
    """Есть ли в загрузке живой исполнитель (разбор, разметка, исход) — тогда вывод ещё не пишем."""
    for ch in chats:
        if _analysis_running(ch) or ch["tag_state"]["code"] == "running":
            return True
        r = ch["row"]
        if r.get("outcome_status") == "running" and not outcome_dead(r):
            return True
    return False


def _untagged_text(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} переписка не размечена"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} переписки не размечены"
    return f"{n} переписок не размечено"


# «Мало данных» и «Размечено по разным описаниям» — не изменение пункта, цитаты к ним не нужны
_NO_QUOTE_STATUS = ("few", "old")
# Проверка ответа: не советуем «поработать» над исправленным и не хвалим за то, что ухудшилось
_NOT_WORK_ON = ("fixed", "holds", "appeared", "better")
_NOT_PRAISE_TONE = "lose"


def _tagged_enough(chats) -> bool:
    """Размечена хотя бы половина переписок загрузки, которые вообще можно разметить (без текста
    и без сообщений продажника — не в счёт). Иначе вывод по первым готовым был бы о неполной загрузке."""
    can = [ch for ch in chats if ch["tag_state"]["code"] not in ("no_text", "no_messages")]
    done = sum(1 for ch in can if ch["tag_state"]["code"] in ("done", "analysis_newer"))
    return done * 2 >= len(can)


def statuses_at(ups: list, j: int) -> dict:
    """code → итог seller_progress.item_progress на момент загрузки j (статус, было, стало, сейчас)."""
    from app.services import seller_progress as P
    return {it["code"]: P.item_progress(it["kind"], [u["stats"]["items"][it["code"]] for u in ups], j,
                                        critical=it["code"] in T.CRITICAL, sizes=B.upload_sizes(ups))
            for it in T.ITEMS}


def _payload(ups: list, j: int, prev_work_on: Optional[list] = None) -> dict:
    """Вход запроса: уже посчитанные цифры всех загрузок до новой (j) и готовые статусы пунктов по всей истории.
    Прошлый текст вывода не подаём (ошибки пересказа копились бы) — только коды прошлых советов."""
    b, a = ups[j], (ups[j - 1] if j > 0 else None)
    prog = statuses_at(ups, j)

    def frac(yes, app):
        return f"{yes} из {app}" if app else "повода не было"

    def win(w, name):
        if not w:
            return ""
        span = f"загрузка {w['first']}" if w["first"] == w["last"] else f"загрузки {w['first']}–{w['last']}"
        return f"{name} ({span}) {frac(w['yes'], w['applicable'])}"
    rows = []
    for it in T.ITEMS:
        c = it["code"]
        pr = prog[c]
        st = pr["status"]
        hist = ", ".join((f"{u['stats']['items'][c]['yes']}/{u['stats']['items'][c]['applicable']}"
                          if u["stats"]["items"][c]["applicable"] else "—") for u in ups[:j + 1])
        quotes = [ch["items"][c].get("quote") for ch in b["chats"] if ch["items"][c]["state"] == "yes"
                  and ch["items"][c].get("quote")][:2] if st and st["code"] not in _NO_QUOTE_STATUS else []
        parts = [f"по загрузкам {hist}"] if j > 0 else []
        parts += [x for x in (win(pr["start"], "было"), win(pr["recent"], "стало")) if x]
        now = b["stats"]["items"][c]
        parts.append(f"в новой загрузке {frac(now['yes'], now['applicable'])}")
        if st:
            parts.append(f"статус: {st['label']}" + (f" ({st['hint']})" if st.get("hint") and st["code"] in
                                                       ("holds", "rollback") else ""))
        rows.append(f"- {c} «{it['title']}»: " + "; ".join(parts) + (f"; цитаты: {' | '.join(quotes)}" if quotes else ""))
    untagged = sum(1 for ch in b["chats"] if ch["tag_state"]["code"] != "done")
    sb, sa, s0 = b["stats"], (a["stats"] if a else {}), ups[0]["stats"]

    def v(x):
        return "—" if x is None else x

    # Те же точки отсчёта, что на странице: «до этого» и «недавно» (P.near_windows) и готовый вывод проверки
    # на случайность — иначе ИИ написал бы «выросла» там, где карточка рядом говорит «как до этого»
    nb = B.near_block(ups, j)
    sr, sp = nb["stats_r"], nb["stats_b"] or {}
    nr, npv = nb["recent"]["span"], (nb["before"] or {}).get("span")

    def verdict(key):
        vd = nb["cmp"][key]["verdict"]
        return f" — {vd['label']}" if vd else ""

    def trio(key, cmp_key, unit=""):
        start = f"в первой загрузке {v(s0.get(key))}{unit}, " if j >= 2 else ""
        if not npv:
            return f"сейчас {v(sb.get(key))}{unit}"
        return (f"{start}до этого ({npv}) {v(sp.get(key))}{unit}, недавно ({nr}) {v(sr.get(key))}{unit}"
                f"{verdict(cmp_key)}; в новой загрузке {v(sb.get(key))}{unit}")
    head = [f"Новая загрузка: {b['label']}, переписок {sb['n']}" + (f", ещё идут {sb['interim']}" if sb["interim"] else ""),
            f"Всего загрузок: {j + 1}" if a else "Прошлых загрузок нет — это первая.",
            f"Средняя оценка ИИ: {trio('overall', 'overall')}",
            f"Готовность клиента купить (0–10, насколько клиент близок к собственному желанию купить): {trio('chance', 'chance')}",
            f"Дошли до желания купить (доля переписок): {trio('reach_f4_pct', 'f4', '%')}"]
    if npv:
        head += ["Критерии (среднее 0–10, до этого → недавно): " + "; ".join(
                     f"{B.SCORE_RU[k]} {v((sp.get('scores') or {}).get(k))} → {v(sr['scores'].get(k))}"
                     f"{verdict('score:' + k)}" for k in B.SCORE_KEYS),
                 "Исходы (до этого → недавно): " + "; ".join(
                     f"{lbl} {v((sp.get('outcomes') or {}).get(k))} → {sr['outcomes'].get(k, 0)}"
                     for k, lbl in O.OUTCOMES.items())]
    else:
        head += ["Критерии (среднее 0–10): " + "; ".join(f"{B.SCORE_RU[k]} {v(sb['scores'].get(k))}" for k in B.SCORE_KEYS),
                 "Исходы: " + "; ".join(f"{lbl} {sb['outcomes'].get(k, 0)}" for k, lbl in O.OUTCOMES.items())]
    if untagged:
        head.append(f"{_untagged_text(untagged)} — вывод без них.")
    prev = [c for c in (prev_work_on or []) if c in T.BY_CODE]
    if prev:
        head.append("В прошлом выводе советовали поработать над: "
                    + ", ".join(f"{c} «{T.BY_CODE[c]['title']}» (сейчас: {(prog[c]['status'] or {}).get('label', 'без заметных изменений')})"
                                for c in prev))
    content = "\n".join(head) + "\n\nПункты (доли — переписки с ошибкой или с сильной стороной из тех, где был повод):\n" + "\n".join(rows)
    return {"system": NOTE_SYSTEM, "messages": [{"role": "user", "content": content}]}


@llm_purpose("seller_note")
def _ask_note(payload: dict) -> dict:
    return _call_json_output(payload["system"], payload["messages"][0]["content"], NOTE_SCHEMA, 6000,
                             model=tag_model(), timeout=_TIMEOUT_LONG, effort="medium", retry_unsent_only=True)


def _cut(text: str, limit: int) -> str:
    """Не длиннее limit: режем по концу предложения, иначе по слову с «…» (не посреди слова)."""
    t = " ".join(text.split())
    if len(t) <= limit:
        return t
    head = t[:limit + 1]  # +1: видно, кончается ли слово или фраза ровно на limit
    end = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if end >= limit // 2:
        return head[:end + 1]
    sp = head.rfind(" ")
    cut = head[:sp].rstrip(" ,;:—-") if sp > 0 else ""
    return (cut or t[:limit]) + "…"


def _clean(raw: dict, statuses: Optional[dict] = None) -> dict:
    """Коды из ответа сверяем со справочником, чужие отбрасываем, повтор кода — оставляем первый;
    пустая сводка — ответ непонятный. statuses (code → статус кода) — сверка со статусами, которые посчитал код:
    «поработать» над исправленным и похвала за ухудшение — отбрасываем."""
    st = statuses or {}

    def ok(key, code):
        s = st.get(code) or {}
        if key == "work_on":
            return s.get("code") not in _NOT_WORK_ON
        return s.get("tone") != _NOT_PRAISE_TONE

    def pts(key, lim):
        out, seen = [], set()
        for p in raw.get(key) or []:
            if isinstance(p, dict) and p.get("code") in T.BY_CODE and p.get("text") and p["code"] not in seen \
                    and ok(key, p["code"]):
                seen.add(p["code"])
                out.append({"code": p["code"], "text": _cut(str(p.get("text") or ""), 420)})
        return out[:lim]
    out = {"summary": _cut(str(raw.get("summary") or ""), 1200), "work_on": pts("work_on", 3), "praise": pts("praise", 2)}
    if not out["summary"]:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return out


def _run(operator_id: int, batch_id: str, token: str) -> None:
    try:
        ups = B._uploads(B._load(operator_id))
        idx = {u["batch_id"]: k for k, u in enumerate(ups)}
        if batch_id not in idx:
            fail_seller_note(operator_id, batch_id, token, errors.NOT_FOUND)
            return
        j = idx[batch_id]
        a = ups[j - 1] if j > 0 else None
        prev = get_seller_notes(operator_id).get(a["batch_id"]) if a else None
        prev_codes = [w.get("code") for w in (B._j(prev.get("result_json")) or {}).get("work_on") or []
                      if isinstance(w, dict)] if prev and prev.get("status") == "done" else []
        src = B.note_src(ups, j)               # отметка входа — до запроса: правки во время запроса сделают вывод «устаревшим»
        with llm_context(operator_id=operator_id, stage=2):
            raw = _ask_note(_payload(ups, j, prev_codes))
        statuses = {c: pr["status"] for c, pr in statuses_at(ups, j).items()}
        save_seller_note(operator_id, batch_id, token, src, a["batch_id"] if a else None, _clean(raw, statuses), tag_model())
    except (LLMConfigError, LLMCallError) as e:
        fail_seller_note(operator_id, batch_id, token, str(e))
    except Exception:
        logger.exception("seller note %s/%s failed", operator_id, batch_id)
        fail_seller_note(operator_id, batch_id, token, errors.AI_INTERNAL)


def maybe_start(operator_id: int, batch_id: str, force: bool = False) -> str:
    """→ started | waiting | exists | nothing | budget | busy. force — «Обновить вывод» (кнопка).
    Быстрая проверка «уже есть» — до тяжёлой загрузки данных; окончательная — в claim_seller_note (only_if_absent).
    Вывод с ошибкой (status = error) автоматом не переписывается — повтор только кнопкой."""
    n = get_seller_notes(operator_id).get(batch_id)
    if not force and n and not n["dead"]:
        return "exists" if n["status"] in ("done", "error") else "busy"
    ups = B._uploads(B._load(operator_id))
    idx = {u["batch_id"]: k for k, u in enumerate(ups)}
    if batch_id not in idx:
        return "nothing"
    j = idx[batch_id]
    if any(_waiting(u["chats"]) for u in ups[:j + 1]):     # вывод — по всей истории: ждём и прошлые загрузки
        return "waiting"
    if not any(ch["tag_state"]["code"] == "done" for ch in ups[j]["chats"]):
        return "nothing"
    if not force and not _tagged_enough(ups[j]["chats"]):
        return "nothing"
    # лимит расходов: сам (wake) не пишем; кнопка (force) — после подтверждения с пометкой о бюджете, как «Всё равно разметить»
    st = None if force else budget.status()
    if st and st.get("level") == "over":
        return "budget"
    token = claim_seller_note(operator_id, batch_id, only_if_absent=not force)
    if token is None:
        n = get_seller_notes(operator_id).get(batch_id)
        return "exists" if (not force and n and n["status"] in ("done", "error")) else "busy"
    try:
        ok = jobs.start(f"seller-note-{operator_id}-{uuid.uuid4().hex[:6]}", _run, operator_id, batch_id, token)
    except Exception:
        logger.exception("seller note %s/%s: start failed", operator_id, batch_id)
        ok = False
    if not ok:
        fail_seller_note(operator_id, batch_id, token, errors.AI_INTERNAL)
        return "busy"
    return "started"


def wake(aid: int) -> None:
    """Конец любого исполнителя по переписке (разметка, разбор, исход — успех или ошибка).
    Будим вывод по её загрузке и по всем следующим: вывод ждёт всю историю до своей загрузки
    (_waiting в maybe_start), поэтому иначе его никто не разбудит — например, при разовой сборке.
    У загрузок, где вывод уже есть, maybe_start выходит сразу, до загрузки данных.
    Автоматический ИИ выключен (AI_AUTO_BLOCKS=0 или нет ключа) — сам не пишем: только кнопкой «Написать вывод»."""
    from app.services.ai_auto import auto_ai, auto_off_for
    if not auto_ai() or auto_off_for(aid):
        return
    try:
        from app.db import get_analysis_by_id
        a = get_analysis_by_id(aid)
        if not a or int(a.get("stage") or 2) != 2:
            return
        op = a["operator_id"]
        ups = B._uploads(B._load(op))
        idx = {u["batch_id"]: k for k, u in enumerate(ups)}
        j = idx.get(upload_key(a))        # переписка без batch_id — своя загрузка solo<id>, как на странице
        if j is None:
            return
        for u in ups[j:]:
            maybe_start(op, u["batch_id"])
    except Exception:
        logger.exception("seller note wake %s failed", aid)
