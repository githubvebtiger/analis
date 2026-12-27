from __future__ import annotations
import statistics
from typing import Optional

from .models import ParsedChat, ChatMetrics, ResponseTimeSample, ClientProfile
from .turns import compute_response_times

def _count_attachments(chat: ParsedChat) -> tuple:
    """Сколько вложений без текста и голосовых — по признакам всех парсеров:
    VK web — список строк-вложений; VK — флаг attachment_only; Telegram PDF — строка
    «Вложение: аудио, файл, стикер»; Telegram JSON — сообщение с пустым текстом.
    → (n_attachments, n_voice)."""
    n_att = n_voice = 0
    for m in chat.messages:
        raw = getattr(m, "raw", None)
        if not isinstance(raw, dict):
            continue
        atts = raw.get("attachments") or []
        kind = str(raw.get("attachment") or "").lower()
        if atts:
            n_att += len(atts)
        elif kind:
            n_att += 1
            if "аудио" in kind or "voice" in kind or "голосов" in kind:
                n_voice += 1
        elif raw.get("attachment_only"):
            n_att += 1
        elif isinstance(raw.get("text"), str) and not raw.get("text").strip() and not m.is_forward:
            n_att += 1   # Telegram JSON: пустой текст — вложение (фото, стикер, голосовое)
    return n_att, n_voice


def compute_chat_metrics(chat: ParsedChat) -> ChatMetrics:
    """Считает метрики строго по одной переписке."""
    # Response times (operator replies to client); отброшенное считаем, а не теряем молча
    dropped: dict = {}
    samples = compute_response_times(chat, dropped=dropped)
    resp_times = [s[2] for s in samples]

    n = len(resp_times)
    if n > 0:
        median = statistics.median(resp_times)
        min_t = min(resp_times)
        max_t = max(resp_times)
    else:
        median = None
        min_t = None
        max_t = None

    chars_op = chat.total_chars_operator
    chars_cl = chat.total_chars_client
    ratio = (chars_op / chars_cl) if chars_cl > 0 else None   # собеседник без текста: делить не на что
    n_att, n_voice = _count_attachments(chat)

    return ChatMetrics(
        chat_id=chat.chat_id,
        client_name=chat.client_name,
        median_response_seconds=median,
        min_response_seconds=min_t,
        max_response_seconds=max_t,
        n_response=n,
        chars_operator=chars_op,
        chars_client=chars_cl,
        ratio_operator_over_client=ratio,
        n_dropped_negative=dropped.get("dropped_negative", 0),
        n_dropped_gap=dropped.get("dropped_gap", 0),
        n_attachments=n_att,
        n_voice=n_voice,
    )

def format_seconds(sec: Optional[float]) -> str:
    if sec is None:
        return "—"
    if sec < 60:
        return f"{sec:.0f} сек"
    m = int(sec // 60)
    s = int(sec % 60)
    return f"{m} мин {s} сек" if s else f"{m} мин"
