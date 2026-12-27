from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Dict, Any

@dataclass
class RawMessage:
    """Одно сообщение из экспорта."""
    msg_id: int
    dt: datetime
    author: str  # 'operator' | 'client' (нормализовано)
    text: str
    is_forward: bool = False
    forwarded_from: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict)

@dataclass
class Turn:
    """Тёрн = серия подряд сообщений одного автора."""
    turn_index: int
    author: str  # 'operator' or 'client'
    start_dt: datetime
    end_dt: datetime
    text: str
    char_count: int
    msg_count: int
    message_indices: List[int] = field(default_factory=list)  # indices in original messages list

    # Только собственный текст автора без влитых пересылок 3-х лиц.
    # Объём/коэффициент считают по text/char_count (методичка), но блок 3
    # показывает именно own_text — свою речь, а не форвард.
    own_text: str = ""
    own_char_count: int = 0
    forwarded_char_count: int = 0

    def duration_seconds(self) -> float:
        return (self.end_dt - self.start_dt).total_seconds()

@dataclass
class ParsedChat:
    """Один чат после парсинга."""
    chat_id: str
    client_name: str
    operator_account: str  # имя аккаунта оператора в этом чате
    messages: List[RawMessage]
    turns: List[Turn] = field(default_factory=list)
    operator_turns: List[Turn] = field(default_factory=list)
    client_turns: List[Turn] = field(default_factory=list)

    # Пересылки третьих лиц: по методичке (стр 13-15) их текст засчитан
    # переславшей стороне (влит в её сообщения). Здесь — копии для трассировки.
    forwarded_messages: List[RawMessage] = field(default_factory=list)
    # Эхо-цитаты участников чата (собеседник цитирует прошлое сообщение при
    # ответе): в объём текста НЕ входят, иначе двойной счёт.
    echo_quotes: List[RawMessage] = field(default_factory=list)
    declared_messages: int = 0

    # aggregated quick stats (after processing)
    total_chars_operator: int = 0
    total_chars_client: int = 0
    num_turns_operator: int = 0
    num_turns_client: int = 0

@dataclass
class ResponseTimeSample:
    """Одно измерение времени ответа оператора."""
    chat_id: str
    client_name: str
    turn_index_operator: int
    turn_index_client_prev: int
    response_seconds: float

@dataclass
class ChatMetrics:
    """Метрики по одной переписке."""
    chat_id: str
    client_name: str
    # response time (operator -> client)
    median_response_seconds: Optional[float]
    min_response_seconds: Optional[float]
    max_response_seconds: Optional[float]
    n_response: int
    # text ratio
    chars_operator: int
    chars_client: int
    ratio_operator_over_client: Optional[float]  # None — у собеседника нет текста
    # отброшенные замеры (не видны в n_response): delta < 0 (кривые часы)
    # и паузы дольше порога сессии
    n_dropped_negative: int = 0
    n_dropped_gap: int = 0
    # вложения без текста (фото, стикер, голосовое, файл) — «объём текста» их не показывает,
    # а сообщения они полноценные (п.27: счётчик виден в отчёте)
    n_attachments: int = 0
    n_voice: int = 0

@dataclass
class ClientProfile:
    """Профиль клиента (агрегирует несколько чатов/переписок).
    Даёт сводную статистику по времени ответа, соотношению текста и кол-ву чатов.
    """
    client_name: str
    chat_ids: List[str] = field(default_factory=list)
    chat_client_names: List[str] = field(default_factory=list)  # for traceability
    # aggregated
    total_chats: int = 0
    total_chars_operator: int = 0
    total_chars_client: int = 0
    all_response_times: List[float] = field(default_factory=list)
    median_response_seconds: Optional[float] = None
    n_responses_total: int = 0
    # per-chat summaries for display
    per_chat_stats: List[Dict[str, Any]] = field(default_factory=list)

    def add_chat_metrics(self, m: ChatMetrics):
        self.chat_ids.append(m.chat_id)
        self.total_chats += 1
        self.total_chars_operator += m.chars_operator
        self.total_chars_client += m.chars_client
        # response times collected separately in aggregator

    def finalize(self):
        if self.all_response_times:
            import statistics
            self.median_response_seconds = statistics.median(self.all_response_times)
            self.n_responses_total = len(self.all_response_times)
        if self.total_chats > 0:
            self.total_chats = len(set(self.chat_ids)) or self.total_chats

@dataclass
class OperatorProfile:
    """Профиль оператора (может иметь несколько аккаунтов)."""
    operator_id: str
    name: str
    accounts: List[str] = field(default_factory=list)  # e.g. ["Владимир", "Vlad", ...]
    chat_ids: List[str] = field(default_factory=list)
    client_names: List[str] = field(default_factory=list)
