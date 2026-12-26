"""Нарезка/разметка 1-го этапа: служебные куски скрипта помечаются, не удаляются.

Методичка: в оценке 1-го этапа не учитывать знакомство, вопрос про альтернативы
и вопрос про дополнительные заработки. Вместо «модель сама угадает» помечаем
типовые реплики якорями, чтобы оценка опиралась на личную часть.
"""
from __future__ import annotations

import re
from typing import List

from src.empty_mark import is_empty_mark

# Якоря служебных кусков скрипта (оператор задаёт вопрос / ведёт блок).
_SKIP_LINE = re.compile(
    r"("
    r"альтернатив"
    r"|доп(олнительн\w*)?\s+заработ"
    r"|чем\s+(ещё|еще)\s+(занимаешь|зарабатыва|подрабатыва)"
    r"|какие\s+(ещё|еще)\s+(источник|вариант|проект)"
    r"|кроме\s+(эт(ого|ого проекта)|нас)"
    r"|давай\s+познаком"
    r"|расскажи\s+(немного\s+)?о\s+себе"
    r"|как\s+тебя\s+зовут"
    r"|чем\s+занимаешь"
    r")",
    re.IGNORECASE,
)

# Финал скрипта: предложение обмениваться идеями/вариантами заработка. Формулировку
# и момент не оцениваем, но ответ собеседника на него — это финал, его учитываем.
_SCRIPT_OFFER = re.compile(
    r"предложени\w*\s+обмен|предлага\w*\s+обмен|обмен\w*\s+(идеями|вариантами)|обмена\s+стоящими",
    re.IGNORECASE,
)
_OPERATOR_LINE = re.compile(r"^\s*(\[[^\]]+\]\s*)?Оператор\b(?!\s*\(переслал)")

_GREETING = re.compile(
    r"^\s*(\[[^\]]+\]\s*)?(Оператор|Собеседник|Клиент).{0,40}"
    r"(привет|здравствуй|добр(ый|ое|ый)\s+(день|вечер|утро)|рад(а)?\s+знаком)",
    re.IGNORECASE,
)


def annotate_stage1(transcript: str) -> str:
    """Пометить служебные реплики маркером [[НЕ УЧИТЫВАТЬ В ОЦЕНКЕ]]."""
    if not transcript:
        return transcript
    lines = transcript.split("\n")
    out: List[str] = []
    skip_next_reply = False
    greeting_budget = 6  # первые реплики знакомства
    for line in lines:
        marked = False
        if is_empty_mark(line.split(": ", 1)[-1]):
            out.append(line)   # пометка «[вложение без текста]» не тратит служебные метки
            continue
        if _OPERATOR_LINE.match(line) and _SCRIPT_OFFER.search(line):
            out.append(line + "  [[СКРИПТ: ФИНАЛЬНОЕ ПРЕДЛОЖЕНИЕ, ФОРМУЛИРОВКУ И МОМЕНТ НЕ ОЦЕНИВАТЬ]]")
            skip_next_reply = False   # ответ на предложение — финал, его оцениваем
            continue
        if greeting_budget > 0 and _GREETING.search(line):
            marked = True
            greeting_budget -= 1
        elif _SKIP_LINE.search(line):
            marked = True
            skip_next_reply = True
        elif skip_next_reply and line.strip():
            # ответ собеседника на служебный вопрос тоже не в оценке
            marked = True
            skip_next_reply = False
        if marked and line.strip() and "НЕ УЧИТЫВАТЬ" not in line:
            out.append(line + "  [[НЕ УЧИТЫВАТЬ В ОЦЕНКЕ]]")
        else:
            out.append(line)
    header = (
        "Ниже служебные реплики скрипта (знакомство / альтернативы / доп. заработки) "
        "помечены [[НЕ УЧИТЫВАТЬ В ОЦЕНКЕ]]. Оценку строй ТОЛЬКО по остальному тексту.\n"
        "Предложение обмениваться идеями помечено [[СКРИПТ: ФИНАЛЬНОЕ ПРЕДЛОЖЕНИЕ…]]: это шаг "
        "скрипта, его текст и момент не критикуй; в финале оценивай, как оператор отреагировал на ответ собеседника.\n"
    )
    return header + "\n".join(out)
