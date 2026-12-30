from __future__ import annotations
from typing import List, Dict, Any, Optional
import re

from .models import ParsedChat, Turn

# Методика (раздел 5, блок 3): 
# - Уместность реакций (1-2 примера + что показательно)
# - Развёрнутость (пример длинного тёрна)
# - Вовлечение (каждый приём = цитата + номер тёрна: личные истории, инсайды, выигрыши, эмоции, провокационные вопросы)
# - Промахи легенды (номер + цитата)

# Определение вопроса/просьбы клиента (для блока «Уместность реакций»).
# Знак «?» — самый надёжный сигнал. Вопросительные слова делятся на два разряда:
#   strong — почти всегда вопрос («сколько», «почему», «откуда»...);
#   weak   — «что», «как», «когда» одновременно союзы («поняли ЧТО», «так КАК»,
#            «КОГДА студентом был»), поэтому их считаем вопросом только при «?».
# Внутри тёрна перенос строки — это граница сообщения, а не предложения, поэтому
# по каждой строке проверяем, начинается ли она с strong-слова.
# (?!-\w) — однокорневые слова с дефисом («Кто-то», «Где-то») не являются вопросами.
_Q_STRONG = r"(сколько|почему|зачем|откуда|куда|где|кто|какой|какая|какое|какие|чей|чьи|чё|разве|неужели)"
_Q_IMPERATIVE = r"(расскажи|расскажите|объясни|подскажи|скажи|покажи|поясни|посоветуй|скинь|напиши|поделись)"
_RE_Q_STRONG = re.compile(r"^" + _Q_STRONG + r"(?!-\w)\b", re.IGNORECASE)
_RE_Q_IMPERATIVE = re.compile(r"\b" + _Q_IMPERATIVE + r"\b", re.IGNORECASE)


def is_client_question(text: str) -> bool:
    """Настоящий вопрос или просьба клиента.

    Раньше здесь стоял «[?]|(как|что|...|держать)» без границ слов: он ловил
    «что»/«как»/«когда» внутри союзов и слов («чтоБЫ», «поДЕРЖАТЬ»), из-за чего
    больше половины «вопросов» были обычными утверждениями клиента, а оператор
    «отвечал» на несуществующий вопрос.
    """
    if not text:
        return False
    if "?" in text:
        return True
    for line in re.split(r"[.!\n]", text):
        s = line.strip()
        if not s:
            continue
        if _RE_Q_STRONG.match(s) or _RE_Q_IMPERATIVE.search(s):
            return True
    return False


# Паттерны вовлечения (расширены по примерам из Методички и семплов)
ENGAGEMENT_PATTERNS = [
    (r"\b(инсайд|инсайды)\b", "инсайд от источника"),
    (r"\b(вчера|сегодня)\s+(я|сам|зашёл)\b", "личная история / результат"),
    (r"\b(выиграл|заработал|профит|\+[0-9]+|x[0-9.]+)\b", "доказательство результата"),
    (r"\b(брат|друг)\b", "обращение / доверие"),
    (r"(как думаешь|что скажешь|хочешь|ты (готов|вошёл|зашёл))", "вопрос/провокация к клиенту"),
    (r"\b(скину|скрины|портфель|мой)\b", "доказательство / прозрачность"),
    (r"(из проекта|человек из|источник)", "авторитет / закрытая информация"),
    (r"\b(реально|гарант|листинг)\b", "эмоции / FOMO"),
]

# Обобщённые паттерны промахов легенды (Методичка п.122)
# 
# "Легенда" — это история/персона/скрипт продаж, которую оператор должен строго придерживаться.
# По Методичке оператор продаёт "большие возможности без серьёзных ограничений".
# 
# Промах легенды = когда оператор в чате эту легенду нарушает:
#   - путает имя / раскрывает реальную личность
#   - выражает сомнения в продукте ("хрен там, не даст")
#   - подчёркивает лимиты и риски ("лимит по объёму, крупно не зайти, заработать ограниченно")
#   - противоречит тому, что должен говорить по скрипту
LEGEND_SLIP_PATTERNS = [
    # Высокоточные фразы — только явные сломы легенды (без общих слов вроде
    # «думаю что», «возможно», «риск», «схема», которые есть в обычной речи).

    # Грубое отрицание продукта / механики
    (r"хрен там|блокчейн не даст|не даст этого никогда|полный бред|это не работает|это невозможно|это лохотрон",
     "грубое отрицание продукта или его механики"),

    # Подчёркивание лимитов заработка
    (r"крупно не зайти|заработать ограниченно|лимит по объёму|нельзя крупно|много не заработать|потолок по заработку",
     "подчёркивание лимитов объёма и заработка"),

    # Раскрытие серьёзного риска потери
    (r"можно всё слить|можно потерять всё|можешь потерять всё|не вернуть деньги|потеряешь деньги|очень рискованно",
     "раскрытие риска потери всех денег"),

    # Явная личная неуверенность в самой возможности
    (r"честно, не уверен|не знаю, сработает ли|может и не выгореть",
     "личная неуверенность оператора в возможности"),

    # Ссылка на другие чаты — ломает уникальность
    (r"в одном чате|в другом чате|в прошлом чате|другим клиентам так же|всем так пишу",
     "ссылка на другие чаты — ломает легенду уникальности"),

    # Убийство срочности / эксклюзивности
    (r"не горит|не срочно|можно и потом|не обязательно сейчас|время терпит",
     "убийство срочности и эксклюзивности предложения"),
]

def _op_display(t: Turn) -> tuple[str, Optional[str]]:
    """Что показывать в блоке 3 для тёрна оператора.

    Показываем СВОЮ речь оператора (own_text), а не влитую пересылку — иначе в
    цитату попадал форвард на тысячи символов (пересланный «инсайд»), выдаваемый
    за развёрнутость оператора. Пересылку отмечаем компактно, без дампа текста.
    """
    fwd_note = None
    if t.forwarded_char_count > 0:
        fwd_note = f"переслал материал третьего лица ({t.forwarded_char_count} симв., дословно не приводим)"
    text = t.own_text
    if not text and fwd_note:
        text = "(своего текста нет — только пересылка)"
    return text, fwd_note


def _get_preceding_client(turns: list, op_idx: int) -> Optional[Dict[str, Any]]:
    """Предыдущий клиентский тёрн (реальная цитата чатера) для привязки оценки."""
    for j in range(op_idx - 1, -1, -1):
        if turns[j].author == "client":
            t = turns[j]
            text = t.own_text or t.text
            return {"turn_index": t.turn_index, "text": text, "full_text": text}
    return None


def _is_meaningful_context(text: Optional[str]) -> bool:
    """Стоит ли показывать предыдущую реплику клиента как контекст.

    Короткая заглушка («Пора, пора.») контекстом не является — приём/ответ
    оператора не относится к ней, и пара выглядит как несвязанный диалог.
    Содержательной считаем реплику от 25 символов ИЛИ реальный вопрос/просьбу.
    """
    t = (text or "").strip()
    if not t:
        return False
    return len(t) >= 25 or is_client_question(t)


def find_longest_operator_turn(chat: ParsedChat, exclude: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Развёрнутость: самый длинный СВОЙ ответ оператора (без пересылок).
    Привязываем к реальной цитате клиента (предыдущий тёрн).
    """
    exclude = exclude or set()
    turns = chat.turns
    # Меряем по собственному тексту: развёрнутость — это своя речь, не форвард
    op_turns = [t for t in chat.operator_turns
                if t.own_char_count > 0 and t.turn_index not in exclude]
    if not op_turns:
        return None

    best = max(op_turns, key=lambda t: t.own_char_count)

    # Предпочитаем ответ на просьбу «расскажи подробнее»
    for i, t in enumerate(turns):
        if t.author == "operator" and i > 0 and t.turn_index not in exclude:
            prev = turns[i-1]
            if (prev.author == "client"
                    and re.search(r"\b(расскажи|подробнее|поподробнее|объясни|поясни)\b", prev.text, re.IGNORECASE)
                    and t.own_char_count > 70):
                best = t
                break

    op_text, fwd_note = _op_display(best)
    client_ctx = _get_preceding_client(turns, best.turn_index)
    return {
        "op_turn_index": best.turn_index,
        "op_text": op_text,
        "forward_note": fwd_note,
        "client_turn_index": client_ctx["turn_index"] if (client_ctx and _is_meaningful_context(client_ctx["text"])) else None,
        "client_text": client_ctx["text"] if (client_ctx and _is_meaningful_context(client_ctx["text"])) else None,
        "char_count": best.own_char_count,
        "type": "elaboration",
    }


def find_engagement_examples(chat: ParsedChat, max_examples: int = 4, exclude: Optional[set] = None) -> List[Dict[str, Any]]:
    """Вовлечение: приёмы оператора (инсайд, личная история и т.д.) с цитатой клиента.
    Приёмы ищем в СВОЕЙ речи оператора; пересылку «инсайда» отмечаем как приём,
    но не дампим её текст.
    """
    exclude = exclude or set()
    turns = chat.turns
    candidates = []
    for i, t in enumerate(turns):
        if t.author != "operator" or t.turn_index in exclude:
            continue
        own_lower = t.own_text.lower()
        techniques = []
        for pattern, label in ENGAGEMENT_PATTERNS:
            if re.search(pattern, own_lower):
                techniques.append(label)
        # Пересылка материала третьего лица — сама по себе приём вовлечения (методичка: инсайды)
        if t.forwarded_char_count > 0:
            techniques.append("переслал инсайд/материал")
        if not techniques or len(t.own_text) < 25 and t.forwarded_char_count == 0:
            continue
        op_text, fwd_note = _op_display(t)
        client_ctx = _get_preceding_client(turns, t.turn_index)
        # Вовлечение — это приём ОПЕРАТОРА (методичка). Предыдущую реплику клиента
        # показываем только если она содержательна: короткую заглушку («Пора, пора.»)
        # прятать, иначе приём выглядит как ответ на несвязанную фразу.
        if client_ctx and _is_meaningful_context(client_ctx["text"]):
            cl_idx, cl_text = client_ctx["turn_index"], client_ctx["text"]
        else:
            cl_idx, cl_text = None, None
        candidates.append({
            "op_turn_index": t.turn_index,
            "op_text": op_text,
            "forward_note": fwd_note,
            "client_turn_index": cl_idx,
            "client_text": cl_text,
            "keywords": list(dict.fromkeys(techniques)),
            "type": "engagement"
        })

    candidates.sort(key=lambda c: (len(c["keywords"]), len(c.get("op_text", ""))), reverse=True)

    selected = []
    seen = set()
    for c in candidates:
        key = tuple(sorted(c["keywords"]))
        if key not in seen:
            seen.add(key)
            selected.append(c)
            if len(selected) >= max_examples:
                break
    return selected[:max_examples]


def find_relevance_examples(chat: ParsedChat, max_examples: int = 3, exclude: Optional[set] = None) -> List[Dict[str, Any]]:
    """Уместность: оператор отвечает прямо на вопрос/просьбу чатера.
    Пример = реальная цитата клиента + СВОЙ ответ оператора.
    """
    exclude = exclude or set()
    examples = []
    turns = chat.turns
    for i, t in enumerate(turns):
        if t.author != "operator" or t.turn_index in exclude:
            continue
        prev = turns[i-1] if i > 0 else None
        if prev and prev.author == "client" and is_client_question(prev.text):
            op_text, fwd_note = _op_display(t)
            examples.append({
                "client_turn_index": prev.turn_index,
                "client_text": prev.own_text or prev.text,
                "op_turn_index": t.turn_index,
                "op_text": op_text,
                "forward_note": fwd_note,
                "note": "Ответил на вопрос/просьбу клиента",
                "type": "relevance"
            })
            if len(examples) >= max_examples:
                break

    if not examples:
        for i, t in enumerate(turns):
            if t.author == "operator" and i > 0 and t.turn_index not in exclude:
                prev = turns[i-1]
                if prev.author == "client":
                    op_text, fwd_note = _op_display(t)
                    examples.append({
                        "client_turn_index": prev.turn_index,
                        "client_text": prev.own_text or prev.text,
                        "op_turn_index": t.turn_index,
                        "op_text": op_text,
                        "forward_note": fwd_note,
                        "note": "Ответ оператора",
                        "type": "relevance"
                    })
                    if len(examples) >= max_examples:
                        break
    return examples


# Группы вариантов одного имени — чтобы «Влад/Владимир/Вова» не считались разными
_NAME_GROUPS = [
    {"влад", "владимир", "вова", "вовчик"},
    {"дмитрий", "дима", "димон"},
    {"сергей", "серёга", "серега"},
]


def find_legend_slips(chat: ParsedChat, max_examples: int = 3, exclude=None):
    """Промахи легенды (методичка, разд. 5, стр 122).

    Где оператор ломает «легенду» — образ привлекательных неограниченных
    возможностей: сомнения в продукте, лимиты/риски, убийство срочности,
    личная неуверенность, разные имена для себя. Ищем в СВОЕЙ речи оператора
    (не в пересылках), показываем дословную цитату + номер тёрна.
    """
    exclude = exclude or set()
    slips = []
    seen_turns = set()
    for t in chat.operator_turns:
        if t.turn_index in exclude or t.turn_index in seen_turns or not t.own_text:
            continue
        for pat, note in LEGEND_SLIP_PATTERNS:
            if re.search(pat, t.own_text, re.IGNORECASE):
                slips.append({
                    "turn_index": t.turn_index,
                    "op_text": t.own_text,
                    "note": note,
                    "type": "legend_slip",
                })
                seen_turns.add(t.turn_index)
                break
        if len(slips) >= max_examples:
            break

    # Разные имена для СЕБЯ: только явное самоназвание («меня зовут X» / «я — X» /
    # «я X»), иначе упоминание имени клиента («Согласен, Димон») даёт ложняк.
    self_groups = []
    for i, grp in enumerate(_NAME_GROUPS):
        for t in chat.operator_turns:
            if any(re.search(r"(меня зовут|я\s*[—-]|\bя)\s+" + n + r"\b", t.own_text, re.IGNORECASE) for n in grp):
                self_groups.append(i); break
    if len(self_groups) > 1 and len(slips) < max_examples:
        names = [sorted(_NAME_GROUPS[i])[0].capitalize() for i in self_groups]
        slips.append({
            "turn_index": None,
            "op_text": None,
            "note": "Оператор называет себя разными именами (" + ", ".join(names) + ") — это ломает легенду личности.",
            "type": "legend_slip",
        })

    return slips[:max_examples]

def extract_feedback_quality(chat: ParsedChat) -> Dict[str, Any]:
    """Материал для оценки качества фидбека.
    Всё привязано к реальным цитатам чатеров (клиентские тёрны) + ответам оператора.
    Фокус: уместность, развёрнутость, вовлечённость.
    """
    # Дедуп: один тёрн оператора не должен появляться в нескольких подпунктах
    # (раньше самый длинный тёрн попадал и в развёрнутость, и в вовлечение).
    relevance = find_relevance_examples(chat)
    used = {e["op_turn_index"] for e in relevance if e.get("op_turn_index") is not None}

    elaboration = find_longest_operator_turn(chat, exclude=used)
    if elaboration and elaboration.get("op_turn_index") is not None:
        used.add(elaboration["op_turn_index"])

    engagement = find_engagement_examples(chat, exclude=used)
    for e in engagement:
        if e.get("op_turn_index") is not None:
            used.add(e["op_turn_index"])

    # Промахи легенды (методичка, разд. 5, 4-й подпункт) — где оператор ломает легенду
    legend_slips = find_legend_slips(chat, exclude=used)

    return {
        "chat_id": chat.chat_id,
        "client_name": chat.client_name,
        "relevance": relevance,
        "elaboration": elaboration,
        "engagement": engagement,
        "legend_slips": legend_slips,
    }
