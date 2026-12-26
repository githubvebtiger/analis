"""Tests for full_analysis flow."""
from datetime import datetime, timedelta

import pytest

from src.models import RawMessage, ParsedChat
from src.analyzer import full_analysis, process_chat
from src.models import OperatorProfile
from src.validation import ValidationError


def _make_minimal_chats() -> list[ParsedChat]:
    base = datetime(2025, 1, 1, 10, 0)
    chats = []
    for i, name in enumerate(["Алексей", "Марина"]):
        msgs = [
            RawMessage(10 + i, base, "client", "Привет"),
            RawMessage(11 + i, base + timedelta(minutes=1 + i), "operator", "Брат, инсайд. Вчера зашёл."),
        ]
        chat = ParsedChat(f"ch{i}", name, "Я", msgs)
        chats.append(chat)
    return chats


def test_process_chat_runs_validation():
    chat = _make_minimal_chats()[0]
    processed = process_chat(chat, verbose_checks=False)
    assert len(processed.turns) > 0


def test_full_analysis_returns_expected_structure():
    chats = _make_minimal_chats()
    op = OperatorProfile("test", "Test Operator")
    result = full_analysis(chats, op, verbose=False)

    assert "chats" in result
    assert "metrics" in result
    assert "client_profiles" in result
    assert "all_response_times" in result
    assert len(result["client_profiles"]) == 2


def test_full_analysis_fails_on_invalid_chat():
    # Time going backwards will fail check_4 even after attach
    bad_chat = ParsedChat("bad", "Bad", "Я", [
        RawMessage(1, datetime(2025,1,1,10,5), "client", "a"),
        RawMessage(2, datetime(2025,1,1,10,0), "operator", "b"),  # time backwards
    ])
    op = OperatorProfile("t", "T")
    with pytest.raises(ValidationError):
        full_analysis([bad_chat], op, verbose=False)
