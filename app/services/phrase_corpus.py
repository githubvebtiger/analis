"""Корпус фраз из реальных диалогов: реплики операторов с привязкой к ситуации, на которую они отвечали.

Используется как образцы хода и стиля для живого разбора (live_assist.analyze_dialog): продажник
видит готовые примеры того, что писали операторы, доведшие разговор до покупки, — отработка сомнений
и подведение к покупке во второй половине диалога, — и адаптирует их под тон текущего разговора.

Фраза привязана к ситуации своего диалога: рядом с ней стоит реплика клиента, на которую она была
ответом. В промпте и панели это помечено — фразу берут только при похожей ситуации текущего диалога
(тот же тип возражения или интереса); при другой ситуации пишут своё, а не натягивают пример.

Двухслойный корпус: основной слой — фразы из купивших сделок; запасной — фразы из nezakrytyh
(«отказался»/«пропал»), подключается ТОЛЬКО когда основных меньше MIN_ITEMS: тогда у разбора
есть с чего генерировать даже при малом числе успешных сделок. Запасной слой в промпте помечен:
брать из него стиль и краткость, но не сами ходы — куда они привели, неизвестно.

Корпус строится из переписок с исходами, хранится в app_settings (ключ "phrase_corpus") и
пересобирается, когда устарел или пуст. Если подходящих переписок нет — корпус пуст и в промт
ничего не добавляется. Сборка и чтение отказоустойчивы: ошибка не ломает живой анализ.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import List

from app.db.chats import get_chat_transcript
from app.db.outcomes import get_outcome_rows, outcome_has_text
from app.db.settings import get_setting, set_setting
from app.services.outcomes import effective, is_fail, is_success

logger = logging.getLogger("analis.live")

CORPUS_KEY = "phrase_corpus"
MAX_ITEMS = 40             # предел фраз в корпусе (размер промта)
PER_CHAT = 3               # предел фраз от одной сделки
MIN_LEN, MAX_LEN = 14, 150  # длина фразы в символах
STALE_DAYS = 7             # корпус действителен столько дней, затем пересборка
ZONE_FRAC = 0.5            # берём реплики операторов из второй половины сделки (отработка и финал)
MIN_ITEMS = 6              # основных фраз меньше стольких — подключаем запасной слой
FALLBACK_MAX = 12          # предел запасного слоя (фраз из nezakrytyh сделок)
CTX_MAX = 140              # длина ситуации-контекста (реплики клиента, на которую отвечает фраза)

# Реплика любой стороны: «[дата время] Оператор: текст» / «Клиент: текст»
# (метка времени и «(имя)» необязательны)
_LINE_RE = re.compile(r"^(?:\[[^\]\n]+\]\s*)?(Оператор|Клиент)(?:\s*\([^)\n]*\))?\s*:\s*(.+)$", re.M)


def _clean(s: str) -> str:
    """Свернуть пробелы, снять кавычки и краевые пробелы."""
    return re.sub(r"\s+", " ", (s or "").strip()).strip("«»\"'“”„ ")


def _msgs_with_context(transcript: str):
    """Пары (реплика операторов, предшествующая реплика клиента): каждая фраза привязана к ситуации,
    на которую она была ответом. У реплик без предшествующего клиента контекст пуст."""
    out = []
    last_cl = ""
    for m in _LINE_RE.finditer(transcript or ""):
        side, text = m.group(1), _clean(m.group(2))
        if side == "Клиент":
            last_cl = text
        else:
            out.append((text, last_cl))
    return out


def _zone_msgs(transcript: str):
    """Реплики операторов из второй половины сделки (отработка и финал) — зона хода к покупке."""
    msgs = _msgs_with_context(transcript or "")
    return msgs[int(len(msgs) * ZONE_FRAC):] or msgs


def _item(text: str, ctx: str) -> dict:
    """Элемент корпуса: фраза + ситуация, на которую она была ответом."""
    return {"text": text, "ctx": ctx[:CTX_MAX]}


def build():
    """Два слоя: (основной, запасной) — списки элементов {"text", "ctx"}: фраза + ситуация,
    на которую она была ответом (предшествующая реплика клиента).
    Основной — фразы из купивших сделок (исход «bought» с текстом): из второй половины каждой
    сделки, не больше PER_CHAT с сделки, без дублей.
    Запасной — фразы из nezakrytyh сделок («отказался»/«пропал») тем же конвейером; отдаётся
    только когда основных меньше MIN_ITEMS — тогда у разбора есть с чего генерировать даже
    при малом числе успешных сделок. Иначе запасной пуст."""
    good: List[dict] = []
    fallback: List[dict] = []
    seen_g, seen_f = set(), set()
    try:
        rows = get_outcome_rows()
    except Exception:
        logger.exception("Корпус: не удалось получить переписки с исходами")
        return [], []
    for row in rows:
        if len(good) >= MAX_ITEMS and len(fallback) >= FALLBACK_MAX:
            break
        if not outcome_has_text(row):
            continue
        e = effective(row)
        if is_success(e):
            out, seen, limit = good, seen_g, MAX_ITEMS
        elif is_fail(e):
            out, seen, limit = fallback, seen_f, FALLBACK_MAX
        else:
            continue
        if len(out) >= limit:
            continue
        try:
            transcript = get_chat_transcript(row.get("id"))
        except Exception:
            continue
        zone = _zone_msgs(transcript)
        taken = 0
        for raw, ctx in zone:
            if taken >= PER_CHAT or len(out) >= limit:
                break
            t = _clean(raw)
            if not (MIN_LEN <= len(t) <= MAX_LEN):
                continue
            key = t.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(_item(t, ctx))
            taken += 1
    if len(good) >= MIN_ITEMS:
        return good, []
    need = min(len(fallback), max(0, MIN_ITEMS - len(good)))
    return good, fallback[:need]


def _norm_items(raw_list) -> List[dict]:
    """Элементы корпуса к текущему виду: старые записи — просто строки → {"text", "ctx": ""}."""
    out = []
    for x in raw_list or []:
        if isinstance(x, dict):
            t = _clean(str(x.get("text") or ""))
            if t:
                out.append(_item(t, _clean(str(x.get("ctx") or ""))))
        else:
            t = _clean(str(x or ""))
            if t:
                out.append(_item(t, ""))
    return out


def get(force: bool = False):
    """(основной, запасной) слои корпуса: из настроек, если свежие; иначе пересборка. Пустая
    сборка не сохраняется — при следующем вызове попробуем снова (например, когда появится
    первая успешная сделка). Старый формат настроек (строки без ситуации) читается с пустым ctx."""
    raw = get_setting(CORPUS_KEY)
    if raw and not force:
        try:
            data = json.loads(raw)
            built = datetime.fromisoformat(data.get("built_at") or "")
            items = _norm_items(data.get("items"))
            extra = _norm_items(data.get("extra"))
            if (items or extra) and datetime.now() - built < timedelta(days=STALE_DAYS):
                return items, extra
        except (TypeError, ValueError):
            pass
    good, extra = build()
    if good or extra:
        try:
            set_setting(CORPUS_KEY, json.dumps(
                {"built_at": datetime.now().isoformat(), "items": good, "extra": extra},
                ensure_ascii=False))
        except Exception:
            logger.exception("Корпус: не удалось сохранить в настройки")
    return good, extra


def _phrase_line(item) -> str:
    """Строка примера: фраза + ситуация, на которую она была ответом (если она известна)."""
    if isinstance(item, dict):
        t = _clean(str(item.get("text") or ""))
        ctx = _clean(str(item.get("ctx") or ""))
    else:
        t, ctx = _clean(str(item or "")), ""
    return "- «" + t + "»" + (" — была ответом на ситуацию: «" + ctx + "»" if ctx else "")


def prompt_block() -> str:
    """Блок для промта живого разбора: слои корпуса как образцы хода и стиля, каждый с ситуацией,
    на которую фраза была ответом. Пустая строка, если корпус пуст или чтение упало — анализ
    тогда идёт без примеров. Запасной слой помечен: из него берут стиль, а не ходы."""
    try:
        items, extra = get()
    except Exception:
        logger.exception("Корпус: не удалось получить фразы — живой разбор без примеров")
        return ""
    if not items and not extra:
        return ""
    head = ("Это слова операторов из реальных диалогов. Каждая фраза привязана к ситуации своего "
            "диалога: рядом с ней написано, на какую реплику клиента она была ответом. Бери фразу "
            "ТОЛЬКО когда в текущем диалоге похожая ситуация — тот же тип возражения или интереса. "
            "Если ситуация другая — НЕ натягивай пример, а напиши свой ответ из текста этого диалога. "
            "НЕ копируй дословно и НЕ переноси из примеров имена, факты или обещания — они из других "
            "разговоров; в текущем диалоге верен только тот текст, который в нём написан.")
    blocks = []
    if items:
        blocks.append(
            "\n\n=== УДАЧНЫЕ ФРАЗЫ ИЗ ЗАКРЫВШИХСЯ ДИАЛОГОВ (основной слой) ===\n"
            "Это слова операторов из диалогов, которые довели клиента до покупки инсайда (вторые "
            "половины: отработка сомнений и подведение к покупке).\n" + head + "\n" +
            "\n".join(_phrase_line(t) for t in items))
    if extra:
        blocks.append(
            "\n\n=== ФРАЗЫ ИЗ ДИАЛОГОВ, КОТОРЫЕ НЕ ЗАКРЫЛИСЯ ПОКУПКОЙ (запасной слой) ===\n"
            "Основной слой был тонким, поэтому здесь слова операторов из диалогов, которые покупки "
            "не довели (клиент отказался или пропал). Бери из них стиль и краткость, но НЕ сами ходы: "
            "куда они привели, неизвестно.\n" + "\n".join(_phrase_line(t) for t in extra))
    return "".join(blocks)