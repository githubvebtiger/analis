"""Пометка сообщения без текста (голосовое, фото, стикер, файл) в транскрипте для ИИ.

Без неё модель видит ответы оператора «в пустоту» и принимает их за монолог.
Пометку не учитываем как текст: в поиске, сверке цитат, скриптах, служебных метках.
"""
import re

EMPTY_LABEL = "вложение без текста"
EMPTY_RE = re.compile(r"\[вложение без текста(?: ×\d+)?\]")


def empty_mark(n: int = 1) -> str:
    return f"[{EMPTY_LABEL}]" if n <= 1 else f"[{EMPTY_LABEL} ×{n}]"


def is_empty_mark(text: str) -> bool:
    """Текст сообщения — только пометка (без своих слов)."""
    return bool(EMPTY_RE.fullmatch((text or "").strip()))


def strip_marks(text: str) -> str:
    return EMPTY_RE.sub(" ", text or "")
