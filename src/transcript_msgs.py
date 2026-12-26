"""Транскрипт «[время] Автор: текст» → сообщения (многострочные склеиваются)."""
from __future__ import annotations

import re
from typing import List, Tuple

# Заголовок сообщения — только с меткой времени: строка «Цена: 50к» внутри сообщения — не автор
_HEADER = re.compile(r"^\[([^\]]+)\] ([^:\n]{1,80}): ?(.*)$")


def parse_messages(transcript: str) -> List[Tuple[str, str, str]]:
    """[(время, автор, текст)]; строки без заголовка — продолжение предыдущего сообщения."""
    out: List[list] = []
    lines = (transcript or "").split("\n")
    if lines and not _HEADER.match(lines[0]):
        lines = lines[1:]  # шапка «Переписка: …»
    for line in lines:
        m = _HEADER.match(line)
        if m:
            out.append([m.group(1), m.group(2).strip(), m.group(3)])
        elif out:
            out[-1][2] += "\n" + line
    return [tuple(x) for x in out]
