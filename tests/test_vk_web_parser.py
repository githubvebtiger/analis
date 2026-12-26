"""Формат экспортёра 0.16.0+ (лента одной колонкой, как веб-ВК).

Фикстуры собраны настоящим pdf-builder.js расширения.
"""
from pathlib import Path

from src.vk_parser import load_vk_pdf
from src.vk_web_parser import looks_like_vk_web_pdf
from src.turns import attach_turns_to_chat
from src.validation import run_all_checks

FIX = Path(__file__).parent / "fixtures" / "vk_web"
OSHLAKOV = FIX / "VK Дмитрий Ошлаков 2026-09-27 22-55.pdf"
MULTIPAGE = FIX / "VK Азат Нурлыгаянов 2026-10-01 10-00.pdf"
OLD = Path(__file__).parent.parent / "Files"   # реальные экспорты старого формата


def test_detects_new_format_only():
    assert looks_like_vk_web_pdf(OSHLAKOV)
    olds = sorted(OLD.glob("VK *.pdf"))
    for old in olds:
        assert not looks_like_vk_web_pdf(old), old.name


def test_oshlakov_authors_quotes_forwards():
    chat = load_vk_pdf(OSHLAKOV)
    assert chat.client_name == "Дмитрий Ошлаков"
    assert chat.declared_messages == len(chat.messages) == 17

    first, second = chat.messages[0], chat.messages[1]
    assert first.author == "operator" and first.raw["author_raw"] == "Иван Анатольевич"
    assert first.dt.isoformat() == "2026-09-25T01:20:00"
    assert first.text.startswith("Надеюсь не отвлек")
    assert second.author == "client" and second.dt.hour == 6

    # Сгруппированные сообщения без имени — свои метки времени, тот же автор
    assert [m.dt.strftime("%H:%M") for m in chat.messages[3:6]] == ["08:02", "08:02", "08:04"]
    assert all(m.author == "client" for m in chat.messages[3:8])
    # Время внутри текста не вырезается и не путается с меткой
    assert chat.messages[6].text == "Поставил майнер в 15:30 у метро"

    # Цитата ответа — эхо, в объём не идёт
    reply = chat.messages[10]
    assert reply.text.startswith("Что бы понимать")
    assert "спасибо за наводку" not in reply.text
    assert {q.forwarded_from for q in chat.echo_quotes} == {"Иван Анатольевич", "Дмитрий Ошлаков"}

    # Пересылка третьего лица вливается в сообщение переславшего
    fwd = chat.messages[14]
    assert fwd.is_forward and fwd.forwarded_from == "Пётр Третьяков"
    assert fwd.raw["own_text"] == "Глянь что пишут"
    assert "Пересланный текст" in fwd.text

    # Стикер без текста — сообщение без объёма
    assert chat.messages[13].text == "" and chat.messages[13].raw["attachment_only"]

    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)


def test_multipage_relative_dates_and_attachments():
    chat = load_vk_pdf(MULTIPAGE)
    assert chat.declared_messages == len(chat.messages) == 60
    days = sorted({m.dt.date() for m in chat.messages})
    assert len(days) == 3 and (days[2] - days[0]).days == 2   # «Вчера»/«Сегодня» от даты экспорта
    photo = chat.messages[10]
    assert photo.text == "" and photo.raw["attachments"] == ["Фотография (открыть)"]
    assert [m.msg_id for m in chat.messages] == list(range(1, 61))
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)
