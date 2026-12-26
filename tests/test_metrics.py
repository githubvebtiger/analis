"""Tests for src/metrics.py and aggregation in analyzer."""
import statistics
from datetime import datetime, timedelta

from src.models import RawMessage, ParsedChat, ChatMetrics
from src.turns import attach_turns_to_chat
from src.metrics import compute_chat_metrics
from src.analyzer import build_client_profiles, collect_all_response_times


def _simple_chat(client_msgs: int = 2, op_msgs: int = 2, seed: int = 1) -> ParsedChat:
    base = datetime(2025, 1, 1, 10, 0)
    msgs = []
    mid = 100 + seed * 10
    for i in range(client_msgs):
        msgs.append(RawMessage(mid, base + timedelta(minutes=i), "client", "c" * 10))
        mid += 1
    for i in range(op_msgs):
        msgs.append(RawMessage(mid, base + timedelta(minutes=10 + i), "operator", "o" * 15))
        mid += 1
    chat = ParsedChat(f"ch{seed}", "TestClient", "Я", msgs)
    attach_turns_to_chat(chat)
    return chat


def test_compute_chat_metrics():
    chat = _simple_chat(3, 2)
    m = compute_chat_metrics(chat)
    assert isinstance(m, ChatMetrics)
    assert m.chars_client > 0
    assert m.chars_operator > 0
    assert m.n_response >= 0
    if m.n_response > 0:
        assert m.median_response_seconds is not None


def test_build_client_profiles_aggregates():
    chat1 = _simple_chat(2, 3, seed=1)
    chat1.client_name = "Иван"
    chat2 = _simple_chat(4, 1, seed=2)
    chat2.client_name = "Иван"

    chats = [chat1, chat2]
    metrics = [compute_chat_metrics(c) for c in chats]

    profiles = build_client_profiles(chats, metrics)
    prof = profiles["Иван"]

    assert prof.total_chats == 2
    assert prof.total_chars_client == chat1.total_chars_client + chat2.total_chars_client
    assert len(prof.all_response_times) > 0


def test_collect_all_response_times():
    chat = _simple_chat()
    times = collect_all_response_times([chat])
    assert isinstance(times, list)
