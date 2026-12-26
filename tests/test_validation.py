"""Tests for src.validation.py - the mandatory checks."""
import pytest
from datetime import datetime, timedelta

from src.models import RawMessage, ParsedChat, Turn
from src.turns import attach_turns_to_chat
from src.validation import (
    ValidationError,
    run_all_checks,
    check_1_message_turn_integrity,
    check_2_turn_alternation,
    check_3_no_empty_turns,
    check_4_monotonic_timestamps,
    check_6_char_cross_validation,
)


def _make_chat(messages: list[RawMessage]) -> ParsedChat:
    chat = ParsedChat("t1", "Test", "Я", messages)
    attach_turns_to_chat(chat)
    return chat


def test_check_1_integrity_passes():
    msgs = [
        RawMessage(1, datetime(2025,1,1), "client", "hi"),
        RawMessage(2, datetime(2025,1,1,0,1), "operator", "hello"),
    ]
    chat = _make_chat(msgs)
    check_1_message_turn_integrity(chat)


def test_check_1_integrity_fails():
    msgs = [
        RawMessage(1, datetime(2025,1,1), "client", "hi"),
        RawMessage(2, datetime(2025,1,1,0,1), "operator", "hello"),
    ]
    chat = _make_chat(msgs)
    chat.turns[0].msg_count = 99
    with pytest.raises(ValidationError, match="check1"):
        check_1_message_turn_integrity(chat)


def test_check_2_alternation_fails():
    msgs = [
        RawMessage(1, datetime(2025,1,1), "client", "a"),
        RawMessage(2, datetime(2025,1,1,0,1), "client", "b"),
    ]
    chat = ParsedChat("t1", "Test", "Я", msgs)
    attach_turns_to_chat(chat)
    if len(chat.turns) >= 1:
        bad_turn = chat.turns[0]
        chat.turns.append(bad_turn)
    with pytest.raises(ValidationError, match="check2"):
        check_2_turn_alternation(chat)


def test_check_3_rejects_zero_messages():
    chat = ParsedChat("t1", "Test", "Я", [])
    empty = Turn(0, "client", datetime(2025,1,1), datetime(2025,1,1), "", 0, 0)
    chat.turns = [empty]
    with pytest.raises(ValidationError, match="check3"):
        check_3_no_empty_turns(chat)


def test_check_3_allows_attachment_only():
    msgs = [
        RawMessage(1, datetime(2025,1,1,10,0), "client", "hi"),
        RawMessage(2, datetime(2025,1,1,10,1), "operator", ""),
    ]
    chat = _make_chat(msgs)
    check_3_no_empty_turns(chat)
    check_1_message_turn_integrity(chat)


def test_check_4_monotonic():
    msgs = [
        RawMessage(1, datetime(2025,1,1,10,0), "client", "hi"),
        RawMessage(2, datetime(2025,1,1,9,59), "operator", "hello"),
    ]
    chat = ParsedChat("t1", "Test", "Я", msgs)
    with pytest.raises(ValidationError, match="check4"):
        check_4_monotonic_timestamps(chat)


def test_check_6_cross_validation_chars():
    msgs = [
        RawMessage(1, datetime(2025,1,1), "client", "hello"),
        RawMessage(2, datetime(2025,1,1,0,1), "operator", "hi"),
    ]
    chat = _make_chat(msgs)
    chat.total_chars_operator = 999
    with pytest.raises(ValidationError, match="check6"):
        check_6_char_cross_validation(chat)


def test_run_all_checks_passes_on_valid(sample_turns_chat):
    result = run_all_checks(sample_turns_chat, verbose=False)
    assert result["status"] == "passed"


def test_full_validation_raises_on_bad_data():
    bad_msgs = [
        RawMessage(1, datetime(2025,1,1), "client", "a"),
        RawMessage(2, datetime(2025,1,1), "client", "b"),
    ]
    chat = ParsedChat("bad", "Bad", "Я", bad_msgs)
    attach_turns_to_chat(chat)
    if chat.turns:
        chat.turns.append(chat.turns[0])
    with pytest.raises(ValidationError):
        run_all_checks(chat, verbose=False)
