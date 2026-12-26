from pathlib import Path

import pytest

from src.tg_pdf_parser import (
    looks_like_telegram_pdf,
    looks_like_telegram_filename,
    load_telegram_pdf,
)
from src.turns import attach_turns_to_chat
from src.validation import run_all_checks

PDF = Path(__file__).parent / "fixtures" / "Edward Tsyrkin_2026-08-19.pdf"


@pytest.mark.skipif(not PDF.exists(), reason="нет PDF Циркина")
def test_tsyrkin_telegram_pdf_parses_and_matches_declared():
    assert looks_like_telegram_filename("Алексей Климовский_2026-08-20.pdf")
    assert looks_like_telegram_filename("Dima TITW_2026-08-03.pdf")
    assert not looks_like_telegram_filename("VK Артем Морозов 2026-05-12 23-12.pdf")
    assert looks_like_telegram_pdf(PDF)
    chat = load_telegram_pdf(PDF)
    assert chat.client_name == "Edward Tsyrkin"
    via_tmp = load_telegram_pdf(PDF, original_name="tmpq_fy5v14.pdf")
    assert via_tmp.client_name == "Edward Tsyrkin"
    assert chat.declared_messages == 32
    assert len(chat.messages) == 32
    assert chat.messages[0].author == "operator"
    assert "Ильи Коровина" in (chat.messages[0].text or "")
    assert chat.messages[-1].author == "operator"
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)


# Новая версия выгрузки Telegram в PDF (ноябрь 2026): оператор подписан «Имя (я)», под заголовком
# ответа — цитата, под сообщением — «Вложение: …». Самого PDF в репозитории нет: модель его строк.
NEW_LINES = Path(__file__).parent / "fixtures" / "tg_new_format_lines.txt"


def _new_format_chat(monkeypatch, indent=7.0, quote_size=9.5):
    """Строки модели: O| — пузырь оператора, C| — собеседника, Q| — цитата ответа, S| — разделитель."""
    from src import tg_pdf_parser as T
    from src.vk_parser import _Line
    lines, sizes, bubble = [], [], 51.0
    for i, raw in enumerate(x for x in NEW_LINES.read_text(encoding="utf-8").split("\n") if x):
        kind, text = raw.split("|", 1)
        if kind in "OC":
            bubble = 158.0 if kind == "O" else 51.0
        x0 = bubble + indent if kind == "Q" else (259.0 if kind == "S" else bubble)
        lines.append(_Line(text=text, x0=x0, x1=500.0, top=float(i), page=0))
        is_header = kind in "OC" and bool(T.RE_HDR.match(text))
        sizes.append(quote_size if kind == "Q" else 7.5 if kind == "S" else 8.0 if is_header or text.startswith("Вложение:") else 9.5)
    monkeypatch.setattr(T, "_extract_tg", lambda p: (lines, "\n".join(x.text for x in lines), sizes))
    return T.load_telegram_pdf(Path("Andrew Artemiev_2026-11-07.pdf"), original_name="Andrew Artemiev_2026-11-07.pdf")


@pytest.mark.parametrize("indent,quote_size", [(7.0, 9.5), (0.0, 8.0), (7.0, 8.0)])
def test_new_export_format_operator_marked_with_ya(monkeypatch, indent, quote_size):
    chat = _new_format_chat(monkeypatch, indent, quote_size)
    assert chat.client_name == "Andrew Artemiev" and chat.declared_messages == 67 and len(chat.messages) == 67
    authors = [m.author for m in chat.messages]
    assert authors.count("operator") == 28 and authors.count("client") == 39
    first = chat.messages[0]
    assert first.author == "operator" and first.text.startswith("Добрый, вижу вас в канале")
    assert first.dt.strftime("%d.%m.%Y %H:%M") == "26.10.2026 10:20"
    # Цитата ответа и строка «Вложение: …» — не текст сообщения
    for m in chat.messages:
        assert "Виталий Всеволодович:" not in m.text and "Andrew Artemiev:" not in m.text and "Вложение" not in m.text, m.text
    reply = next(m for m in chat.messages if m.dt.strftime("%d.%m %H:%M") == "03.11 17:06" and "голодную" in m.text)
    assert reply.text == "С учетом того, что имеете голодную семью тем более…"   # хвост цитаты «нынешними ценами» не попал
    # Голосовые: вместо текста была длительность «1:10» — сообщение без текста, вложение записано
    voice = [m for m in chat.messages if not m.text]
    assert [m.dt.strftime("%d.%m %H:%M") for m in voice] == ["26.10 20:53", "03.11 17:08", "04.11 06:15", "06.11 14:17"]
    assert all("аудио" in m.raw["attachment"] and m.author == "client" for m in voice)
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)


def test_new_export_format_without_layout_hints_still_recognised(monkeypatch):
    # Ни отступа, ни кегля: цитату узнаём по подписи участника; файл всё равно принимается
    from src import tg_pdf_parser as T
    chat = _new_format_chat(monkeypatch, 0.0, 9.5)
    monkeypatch.undo()
    assert len(chat.messages) == 67 and [m.author for m in chat.messages].count("operator") == 28
    assert not any(m.text.startswith(("Виталий Всеволодович:", "Andrew Artemiev:")) for m in chat.messages)
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)
    assert T._is_self("Виталий Всеволодович (я)") and T._is_self("Я") and not T._is_self("Andrew Artemiev")


def _chat_from(monkeypatch, rows, name="x_2026-11-07.pdf"):
    """rows — (текст, x0, кегль): как строки PDF."""
    from src import tg_pdf_parser as T
    from src.vk_parser import _Line
    lines = [_Line(text=t, x0=float(x), x1=500.0, top=float(i), page=0) for i, (t, x, _s) in enumerate(rows)]
    monkeypatch.setattr(T, "_extract_tg", lambda p: (lines, "\n".join(l.text for l in lines), [float(s) for _t, _x, s in rows]))
    return T.load_telegram_pdf(Path(name), original_name=name)


def test_old_format_text_that_looks_like_a_quote_is_kept(monkeypatch):
    # Прежняя выгрузка («Я»): цитат в ней нет — «Я: …» и строка со сдвигом остаются текстом
    chat = _chat_from(monkeypatch, [
        ("Edward Tsyrkin", 43, 15.0), ("3 сообщений · выгружено 19.08.2026, 22:50:58", 43, 8.5), ("10 АВГУСТА 2026 Г.", 259, 7.5),
        ("Edward Tsyrkin 10.08.2026, 12:37", 51, 8.0), ("Я: мерчендайзер, жена: бухгалтер", 51, 9.5), ("так и живём...", 51, 9.5),
        ("Я 10.08.2026, 12:40", 158, 8.0), ("Вопрос: сколько стоит обучение?", 161, 9.5), ("и когда старт", 158, 9.5),
        ("Edward Tsyrkin 10.08.2026, 12:45", 51, 8.0), ("Вложение: договор и счёт пришлю завтра", 51, 9.5),
    ])
    assert [m.text for m in chat.messages] == ["Я: мерчендайзер, жена: бухгалтер так и живём...",
                                               "Вопрос: сколько стоит обучение? и когда старт",
                                               "Вложение: договор и счёт пришлю завтра"]
    assert [m.author for m in chat.messages] == ["client", "operator", "client"]


def test_new_format_edge_cases(monkeypatch):
    chat = _chat_from(monkeypatch, [
        ("Dima TITW", 43, 15.0), ("@dima · 6 сообщений · выгружено 07.11.2026, 18:51:38", 43, 8.5), ("26 ОКТЯБРЯ 2026 Г.", 259, 7.5),
        ("Олег Иванов (я) 26.10.2026, 10:20", 158, 8.0), ("как дела?", 158, 9.5),
        ("встретимся в понедельник 02.11.2026, 10:30", 158, 9.5),          # не заголовок: автор неизвестен
        ("Dima TITW", 51, 8.0), ("26.10.2026, 19:50", 137, 7.5), ("нормально", 51, 9.5),   # имя и дата на двух строках
        ("27 ОКТЯБРЯ 2026 Г.", 259, 7.5),
        ("Dima TITW 27.10.2026, 09:00", 51, 8.0), ("Олег Иванов: как дела?", 58, 8.0), ("ну такое, средний", 54, 9.5),  # сдвиг на пробел — текст
        ("Dima TITW 27.10.2026, 09:01", 51, 8.0), ("12:30", 51, 9.5), ("Вложение: стикер", 51, 8.0),   # время, а не голосовое
        ("Олег Иванов (я) 27.10.2026, 09:05", 158, 8.0), ("Dima TITW: ну такое, средний", 165, 8.0), ("Кстати: да", 158, 9.5),
        ("Dima TITW 27.10.2026, 09:06", 51, 8.0), ("0:45", 51, 9.5), ("Вложение: аудио, файл", 51, 8.0),
    ])
    assert chat.client_name and len(chat.messages) == 6
    assert [(m.author, m.text) for m in chat.messages] == [
        ("operator", "как дела? встретимся в понедельник 02.11.2026, 10:30"),
        ("client", "нормально"),
        ("client", "ну такое, средний"),
        ("client", "12:30"),
        ("operator", "Кстати: да"),
        ("client", ""),
    ]
    assert chat.messages[-1].raw["attachment"] == "аудио, файл"
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=False)
