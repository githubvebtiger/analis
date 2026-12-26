"""Регрессия парсера на настоящих VK PDF из бэкапа."""
from pathlib import Path

import pytest

from src.vk_parser import load_vk_pdf
from src.turns import attach_turns_to_chat
from src.validation import run_all_checks
from src.metrics import compute_chat_metrics

FIXTURES = Path(__file__).parent / "fixtures"
PDFS = sorted(FIXTURES.glob("VK *.pdf"))


@pytest.mark.parser
@pytest.mark.skipif(not PDFS, reason="нет реальных PDF в tests/fixtures")
@pytest.mark.parametrize("pdf_path", PDFS[:2], ids=lambda p: p.name)
def test_real_vk_pdf_parses_and_validates(pdf_path: Path):
    chat = load_vk_pdf(pdf_path)
    assert chat.client_name
    assert len(chat.messages) > 0
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)
    m = compute_chat_metrics(chat)
    assert m.chars_operator >= 0
    assert m.chars_client >= 0
    if chat.declared_messages:
        # check_12 already enforced ±5%
        assert abs(len(chat.messages) - chat.declared_messages) / chat.declared_messages <= 0.05
