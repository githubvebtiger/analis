"""Tests for qualitative feedback extraction (tied to client quotes)."""
from datetime import datetime, timedelta

from src.models import RawMessage, ParsedChat
from src.turns import attach_turns_to_chat
from src.qualitative import (
    extract_feedback_quality,
    find_relevance_examples,
    find_longest_operator_turn,
    find_engagement_examples,
    is_client_question,
)


def test_is_client_question_real_questions():
    assert is_client_question("Что такое мб?")
    assert is_client_question("Ты давно этого человека знаешь?")
    assert is_client_question("Сколько ждать")          # вопрос без «?»
    assert is_client_question("Расскажи подробнее")     # просьба-императив
    assert is_client_question("Откуда мне знать")       # strong-слово в начале


def test_is_client_question_rejects_conjunctions():
    # Союзы «что»/«как»/«когда» в середине фразы — не вопрос.
    # Раньше каждая из них ложно опознавалась вопросом.
    assert not is_client_question("Ха, мы с женой давно поняли что оба деньги тратить не умеем")
    assert not is_client_question("Думаю что получится")
    assert not is_client_question("Когда студентом был, подрабатывал")
    assert not is_client_question("Так как денег нет, беру в долг")
    assert not is_client_question("Подержать бы такую сумму в руках")  # «держать» в «подержать»


def _chat_with_engagement() -> ParsedChat:
    base = datetime(2025, 1, 1, 10, 0)
    msgs = [
        RawMessage(1, base, "client", "Что сейчас интересно?"),
        RawMessage(2, base + timedelta(minutes=2), "operator", "Брат, вчера сам зашёл. Инсайд от человека из проекта. +40%."),
        RawMessage(3, base + timedelta(minutes=5), "operator", "Хочешь, расскажу как я отслеживаю?"),
        RawMessage(4, base + timedelta(minutes=10), "client", "Да, расскажи подробнее"),
        RawMessage(5, base + timedelta(minutes=12), "operator", "Длинный рассказ про стратегию и результаты... " * 10),
    ]
    chat = ParsedChat("q1", "КлиентQ", "Я", msgs)
    attach_turns_to_chat(chat)
    return chat


def test_extract_feedback_quality_structure():
    chat = _chat_with_engagement()
    qual = extract_feedback_quality(chat)

    assert "relevance" in qual
    assert "elaboration" in qual
    assert "engagement" in qual
    assert qual["client_name"] == "КлиентQ"


def test_relevance_tied_to_client_quote():
    chat = _chat_with_engagement()
    rel = find_relevance_examples(chat)
    assert len(rel) > 0
    ex = rel[0]
    assert "client_text" in ex
    assert "op_text" in ex or "text" in ex
    assert ex.get("client_turn_index") is not None


def test_elaboration_has_client_context():
    chat = _chat_with_engagement()
    elab = find_longest_operator_turn(chat)
    if elab:
        assert "op_text" in elab
        assert "client_text" in elab or "client_turn_index" in elab


def test_engagement_detects_patterns():
    chat = _chat_with_engagement()
    eng = find_engagement_examples(chat, max_examples=5)
    # Should find at least the "инсайд" and "брат"
    assert len(eng) >= 1
    assert any("инсайд" in str(e).lower() or "брат" in str(e).lower() for e in eng)
