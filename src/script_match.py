"""Насколько оператор шлёт скрипт дословно, а не пишет от себя.

Сравнение по цепочкам из N слов подряд (шинглам): мелкая правка слова ломает
лишь несколько цепочек, поэтому «почти дословно» ловится, а пересказ своими
словами — нет.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Dict, Iterable, List

from src.empty_mark import strip_marks
from src.transcript_msgs import parse_messages

N = 4
# С этой доли уже плохо: скрипт перенесён почти дословно / текст оператора — почти весь скрипт
COPY_THRESHOLD = 0.6
# Меньше — слишком мало текста, чтобы судить о доле «своего»
MIN_OPERATOR_SHINGLES = 40
# Короткий скрипт (приветствие) целиком совпадёт с одной фразой — для доли скрипта не считаем
MIN_SCRIPT_SHINGLES = 40

def _words(text: str) -> List[str]:
    return re.findall(r"\w+", (text or "").lower().replace("ё", "е"))


def _shingles(words: List[str]) -> frozenset:
    return frozenset(tuple(words[i:i + N]) for i in range(len(words) - N + 1))


@lru_cache(maxsize=64)
def _script_shingles(text: str) -> frozenset:
    return _shingles(_words(text))


def operator_messages(transcript: str) -> List[str]:
    """Сообщения оператора целиком (многострочные склеены). Пересылки — не его текст, в счёт не идут."""
    return [t for t in (strip_marks(text).strip() for _ts, author, text in parse_messages(transcript)
                        if author == "Оператор") if t]


def script_usage(transcript: str, scripts: Iterable[str]) -> Dict:
    """copied — доля лучшего из скриптов, найденная у оператора почти дословно;
    own — доля текста оператора, которой нет в скриптах (своё).
    Сообщения сравниваются по отдельности: цепочки на стыке двух сообщений не в счёт."""
    op = frozenset().union(*(_shingles(_words(m)) for m in operator_messages(transcript)))
    if not op:
        return {"copied": 0.0, "own": 1.0, "flag": False}
    best, script_all = 0.0, set()
    for text in scripts:
        sh = _script_shingles(text)
        script_all |= sh
        if len(sh) >= MIN_SCRIPT_SHINGLES:
            best = max(best, len(sh & op) / len(sh))
    own = 1 - len(op & script_all) / len(op)
    mostly_script = len(op) >= MIN_OPERATOR_SHINGLES and 1 - own >= COPY_THRESHOLD
    return {"copied": round(best, 2), "own": round(own, 2), "flag": best >= COPY_THRESHOLD or mostly_script}
