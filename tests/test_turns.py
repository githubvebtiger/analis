"""Tests for src.turns.py - core turn grouping logic."""
from datetime import datetime, timedelta

import pytest

from src.models import RawMessage, ParsedChat
from src.turns import group_into_turns, attach_turns_to_chat, compute_response_times
from src.validation import run_all_checks


def test_group_into_turns_basic():
    msgs = [
        RawMessage(1, datetime(2025,1,1,10,0), "client", "hi"),
        RawMessage(2, datetime(2025,1,1,10,1), "client", "how are you"),
        RawMessage(3, datetime(2025,1,1,10,5), "operator", "fine"),
        RawMessage(4, datetime(2025,1,1,10,6), "operator", "thanks"),
    ]
    turns = group_into_turns(msgs)
    assert len(turns) == 2
    assert turns[0].author == "client"
    assert turns[0].msg_count == 2
    assert turns[1].author == "operator"
    assert turns[1].msg_count == 2
    assert turns[0].char_count == len("hi") + len("how are you")


def test_attach_turns_populates_fields(sample_parsed_chat):
    chat = attach_turns_to_chat(sample_parsed_chat)
    assert len(chat.turns) > 0
    assert chat.num_turns_operator + chat.num_turns_client == len(chat.turns)
    assert chat.total_chars_operator > 0 or chat.total_chars_client > 0


def test_compute_response_times_only_operator_after_client():
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "question"),
        RawMessage(2, base + timedelta(minutes=2), "operator", "answer"),
        RawMessage(3, base + timedelta(minutes=5), "client", "followup"),
    ]
    chat = ParsedChat("t", "c", "Я", msgs)
    attach_turns_to_chat(chat)

    samples = compute_response_times(chat)
    assert len(samples) == 1
    assert samples[0][2] > 0  # seconds


def test_no_response_time_when_operator_first():
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "operator", "I start"),
        RawMessage(2, base + timedelta(minutes=1), "client", "ok"),
    ]
    chat = ParsedChat("t", "c", "Я", msgs)
    attach_turns_to_chat(chat)
    samples = compute_response_times(chat)
    assert len(samples) == 0


def test_attachment_only_turn_kept_and_validates():
    """Вложение без текста — полноценный тёрн: входит в счётчик, не в объём."""
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "смотри"),
        RawMessage(2, base + timedelta(seconds=20), "operator", ""),  # стикер
        RawMessage(3, base + timedelta(minutes=1), "client", "ок"),
    ]
    chat = ParsedChat("t", "c", "Я", msgs)
    attach_turns_to_chat(chat)
    assert len(chat.turns) == 3
    assert chat.turns[1].author == "operator"
    assert chat.turns[1].msg_count == 1
    assert chat.turns[1].char_count == 0
    assert sum(t.msg_count for t in chat.turns) == 3
    run_all_checks(chat, verbose=False)
    samples = compute_response_times(chat)
    assert len(samples) == 1


def test_session_gap_excludes_long_pauses():
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "hi"),
        RawMessage(2, base + timedelta(minutes=2), "operator", "hey"),
        RawMessage(3, base + timedelta(minutes=5), "client", "still there?"),
        RawMessage(4, base + timedelta(hours=10), "operator", "yes"),
    ]
    chat = ParsedChat("t", "c", "Я", msgs)
    attach_turns_to_chat(chat)
    samples = compute_response_times(chat, session_gap_seconds=2 * 3600)
    assert len(samples) == 1
    assert samples[0][2] == 120


def test_dropped_counter_counts_excluded_intervals():
    """Отброшенное интервалы считаются: delta < 0 (кривые часы) и паузы > порога сессии."""
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "hi"),
        RawMessage(2, base + timedelta(minutes=2), "operator", "hey"),               # ответ 120 с
        RawMessage(3, base + timedelta(hours=10), "client", "still there?"),         # пауза ~9ч > 2ч
        RawMessage(4, base + timedelta(hours=19), "operator", "yes"),                # межсессионная пауза
        RawMessage(5, base + timedelta(hours=20), "client", "ок"),
        RawMessage(6, base + timedelta(hours=19, minutes=58), "operator", "oops"),   # delta < 0 — кривые часы
    ]
    chat = ParsedChat("t", "c", "Я", msgs)
    attach_turns_to_chat(chat)
    dropped = {}
    samples = compute_response_times(chat, session_gap_seconds=2 * 3600, dropped=dropped)
    assert len(samples) == 1
    assert dropped == {"dropped_negative": 1, "dropped_gap": 1}


def test_metrics_carry_dropped_counters():
    """Счётчики доходят до ChatMetrics (и оттуда — в metrics_json)."""
    from src.metrics import compute_chat_metrics
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "hi"),
        RawMessage(2, base + timedelta(minutes=2), "operator", "hey"),
        RawMessage(3, base + timedelta(hours=10), "client", "still there?"),
        RawMessage(4, base + timedelta(hours=19), "operator", "yes"),   # ответ через 9ч — межсессионная пауза
    ]
    chat = ParsedChat("t", "c", "Я", msgs)
    attach_turns_to_chat(chat)
    m = compute_chat_metrics(chat)
    assert m.n_dropped_gap == 1          # 9ч > 2ч — не время ответа
    assert m.n_dropped_negative == 0
    assert m.n_response == 1
