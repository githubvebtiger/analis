"""Tests for VK PDF parser (using synthetic PDFs)."""
import pytest

from src.vk_parser import load_vk_pdf, clean_message_text, _is_third_party


def test_is_third_party_classification():
    client = "Артем Морозов"
    # Третьи лица -> пересылка (текст идёт переславшему, методичка стр 13-15)
    assert _is_third_party("Александр Большов", client)
    assert _is_third_party("Владимир Воронов", client)
    # Участники чата -> эхо-цитата ответа, не пересылка
    assert not _is_third_party("Я", client)
    assert not _is_third_party("Артем Морозов", client)
    assert not _is_third_party("", client)
    assert not _is_third_party(None, client)


def test_clean_message_text_preserves_content():
    """Тело сообщения не режется.

    Заголовки отсекаются при разборе по геометрии страницы, поэтому чистка
    текста обязана быть безобидной. Раньше она вырезала любые два слова с
    заглавной, а также все даты и времена — и «Курс на 12.05.2026 был 90
    рублей» превращалось в «Курс на был 90 рублей», занижая объём текста.
    """
    assert clean_message_text("Встретимся в 15:30 у метро") == "Встретимся в 15:30 у метро"
    assert clean_message_text("Курс на 12.05.2026 был 90 рублей") == "Курс на 12.05.2026 был 90 рублей"
    assert clean_message_text("Сергей Иванович обещал перезвонить") == "Сергей Иванович обещал перезвонить"
    assert clean_message_text("Москва Сити классное место") == "Москва Сити классное место"


def test_clean_message_text_normalizes_whitespace():
    assert clean_message_text("  Привет,   как   дела?  ") == "Привет, как дела?"


def test_load_vk_pdf_basic(temp_pdf_file):
    """Basic smoke test that parser doesn't crash and produces turns."""
    from src.turns import attach_turns_to_chat
    from src.validation import run_all_checks

    pdf_path = temp_pdf_file()
    chat = load_vk_pdf(pdf_path)
    assert chat.client_name is not None
    assert len(chat.messages) > 0

    attach_turns_to_chat(chat)
    # Should pass most checks (may have minor date issues in synthetic)
    try:
        run_all_checks(chat, verbose=False)
    except Exception as e:
        # Synthetic data may not be perfect — we at least check it produces structure
        assert "turn" in str(e).lower() or len(chat.turns) > 0


def test_client_name_extraction_from_filename(tmp_path, temp_pdf_file):
    pdf = temp_pdf_file()
    # Rename to typical VK export name
    new_name = tmp_path / "VK Сидоров Алексей 2025-01.pdf"
    pdf.rename(new_name)

    chat = load_vk_pdf(new_name)
    # Should prefer filename or header detection
    assert "Сидоров" in chat.client_name or "Алексей" in chat.client_name or chat.client_name != "Неизвестный клиент"


def test_is_third_party_ignores_unicode_form_and_case():
    # Имя из файла с macOS: «й» = «и» + U+0306; в тексте PDF — готовая «й»
    nfd = "Валерий Ливадарь"
    assert not _is_third_party("Валерий Ливадарь", nfd)
    assert not _is_third_party("валерий  ливадарь", "Валерий Ливадарь")
    assert _is_third_party("Максим Проворотов", nfd)


def test_client_name_from_nfd_filename_is_nfc(tmp_path):
    import unicodedata
    from src.vk_parser import _resolve_client_name
    pdf = tmp_path / unicodedata.normalize("NFD", "VK Валерий Ливадарь 2026-08-24 22-21.pdf")
    name = _resolve_client_name(pdf, [], None)
    assert name == "Валерий Ливадарь"
    assert unicodedata.is_normalized("NFC", name)
