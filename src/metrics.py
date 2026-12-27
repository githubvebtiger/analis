from __future__ import annotations
import statistics
from typing import Optional

from .models import ParsedChat, ChatMetrics, ResponseTimeSample, ClientProfile
from .turns import compute_response_times

def compute_chat_metrics(chat: ParsedChat) -> ChatMetrics:
    """Считает метрики строго по одной переписке."""
    # Response times (operator replies to client)
    samples = compute_response_times(chat)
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

    return ChatMetrics(
        chat_id=chat.chat_id,
        client_name=chat.client_name,
        median_response_seconds=median,
        min_response_seconds=min_t,
        max_response_seconds=max_t,
        n_response=n,
        chars_operator=chars_op,
        chars_client=chars_cl,
        ratio_operator_over_client=ratio
    )

def format_seconds(sec: Optional[float]) -> str:
    if sec is None:
        return "—"
    if sec < 60:
        return f"{sec:.0f} сек"
    m = int(sec // 60)
    s = int(sec % 60)
    return f"{m} мин {s} сек" if s else f"{m} мин"
