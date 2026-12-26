"""Круги оператора по дням: считаются «ответы», а не отдельные сообщения, и видны дни без ответа."""
from datetime import date

from src.daily_rounds import daily_rounds

HEAD = "Переписка: Оператор ↔ Иван\n\n"


def _t(*lines):
    return HEAD + "\n".join(lines)


def test_rounds_are_bursts_between_client_replies():
    d = daily_rounds(_t(
        "[01.10 10:00] Оператор: привет",
        "[01.10 10:01] Оператор: как дела",
        "[01.10 10:02] Оператор: чего молчишь",       # три подряд — один круг
        "[01.10 10:05] Иван: норм",
        "[01.10 10:06] Иван: сам как",                 # два подряд — один круг собеседника
        "[01.10 10:07] Оператор: тоже",
        "[01.10 10:08] Оператор (переслал(а) от «Макс»): гляди",   # пересылка оператора — тот же круг
        "[01.10 10:09] Иван: ок",
        "[01.10 11:00] Оператор: ну вот",
    ), date(2026, 11, 24))
    day = d["days"][0]
    assert (day["op"], day["cl"], day["op_msgs"], day["cl_msgs"]) == (3, 2, 6, 3)
    assert day["date"] == date(2026, 10, 1) and day["label"] == "01.10" and day["wd"] == "чт" and day["kind"] == "ok"
    assert (d["n_days"], d["active"], d["missed"], d["quiet"], d["rounds"], d["max"], d["avg"]) == (1, 1, 0, 0, 3, 3, 3.0)


def test_days_without_operator_are_listed():
    d = daily_rounds(_t(
        "[01.10 10:00] Оператор: привет",
        "[01.10 23:50] Оператор: ты тут?",            # тот же круг: собеседник не отвечал
        "[02.10 00:10] Оператор: доброе утро",        # новый день — новый круг, хотя собеседник молчал
        "[03.10 09:00] Иван: привет",                  # собеседник писал, оператор в этот день нет
        "[03.10 12:00] Иван: ау",                      # подряд — тот же круг собеседника
        "[05.10 09:00] Оператор: прости, был занят",  # 04.10 — никто не писал
    ), date(2026, 11, 24))
    assert [(x["label"], x["op"], x["cl"], x["kind"]) for x in d["days"]] == [
        ("01.10", 1, 0, "ok"), ("02.10", 1, 0, "ok"), ("03.10", 0, 1, "missed"), ("04.10", 0, 0, "quiet"), ("05.10", 1, 0, "ok")]
    assert (d["n_days"], d["active"], d["missed"], d["quiet"], d["rounds"]) == (5, 3, 1, 1, 3)
    assert [c["kind"] for c in d["cells"]] == ["ok", "ok", "missed", "quiet", "ok"]   # один тихий день не сворачиваем


def test_long_silence_is_collapsed_and_year_rolls_over():
    d = daily_rounds(_t(
        "[30.12 10:00] Оператор: с наступающим",
        "[30.12 10:05] Иван: и тебя",
        "[03.01 10:00] Оператор: с новым годом",
    ), date(2026, 11, 24))
    assert d["days"][0]["date"] == date(2025, 12, 30) and d["days"][-1]["date"] == date(2026, 1, 3)
    assert d["n_days"] == 5 and d["quiet"] == 3
    assert [c["kind"] for c in d["cells"]] == ["ok", "gap", "ok"]
    assert d["cells"][1]["n"] == 3 and d["cells"][1]["label"] == "31.12 – 02.01"
    # Переписка кончилась в декабре, загружена в январе — это прошлый декабрь, а не будущий
    d = daily_rounds(_t("[20.12 10:00] Оператор: a", "[28.12 10:00] Иван: b"), date(2027, 1, 5))
    assert d["days"][0]["date"] == date(2026, 12, 20)


def test_no_timestamps_or_empty_text_gives_none():
    assert daily_rounds(None) is None and daily_rounds("") is None
    assert daily_rounds(HEAD + "Оператор: привет\nИван: привет") is None
    # Только собеседник: оператор не писал вовсе
    d = daily_rounds(_t("[01.10 10:00] Иван: привет"), date(2026, 11, 24))
    assert (d["active"], d["missed"], d["rounds"], d["avg"], d["max"]) == (0, 1, 0, None, 0)
    # Имя собеседника, похожее на «Оператор…», оператором не считается
    d = daily_rounds("Переписка: Оператор ↔ Операторов\n\n[01.10 10:00] Операторов: привет\n[01.10 10:01] Оператор: привет", date(2026, 11, 24))
    assert (d["days"][0]["op"], d["days"][0]["cl"]) == (1, 1)


def test_report_page_shows_daily_rounds():
    from tests.test_features_nov import _uniq, _user   # первым: импорт приложения создаёт тестовую БД
    from app.db import ensure_operator, get_conn, init_db, save_analysis, save_chat
    init_db()
    op = ensure_operator(_uniq("daily_op"))
    u = _user("operator", op)
    name = _uniq("Дневной")
    text = (f"Переписка: Оператор ↔ {name}\n\n[01.10 10:00] Оператор: привет\n[01.10 10:01] Оператор: тут?\n"
            f"[01.10 10:05] {name}: да\n[01.10 10:06] Оператор: супер\n[02.10 09:00] {name}: ау\n"
            "[07.10 09:00] Оператор: прости")
    chat_id = save_chat(op, name, f"{name}.pdf", 6, 4, {"transcript": text})
    full = {"results": [{"chat": {"client_name": name}, "qualitative": {}, "original_filename": f"{name}.pdf",
                         "metrics": {"median_response_seconds": 60, "min_response_seconds": 10, "max_response_seconds": 90,
                                     "n_response": 2, "chars_operator": 30, "chars_client": 5,
                                     "ratio_operator_over_client": 6.0}}]}
    aid = save_analysis(chat_id, op, 8, 8, {}, {}, {}, full_analysis=full, stage=2, uploaded_by=u["id"], batch_id=_uniq("b"))
    conn = get_conn()   # год дат — по дню загрузки: фиксируем, чтобы дни недели не уехали
    conn.execute("UPDATE analyses SET created_at = '2026-11-01T10:00:00' WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    page = u["client"].get(f"/analysis/{aid}").text
    assert "Ответы оператора по дням" in page and "ответы по дням" in page
    # 01.10 — два круга из трёх сообщений; 02.10 — собеседник писал, оператор нет; 03–06.10 — тишина одной ячейкой
    assert 'class="rp-day ok" title="чт 01.10 · оператор: 2 круга (3 сообщения) · собеседник: 1 (1 сообщение)"' in page
    assert 'class="rp-day missed" title="пт 02.10' in page and "4 дня тишины" in page
    assert '<b class="rp-days-bad">1 день</b>' in page
    # В файле 8 сообщений, в тексте 6 — два без текста потеряны, отчёт об этом говорит
    assert "в тексте нет 2 сообщений без текста" in page and "Загрузите тот же файл ещё раз" in page


def test_empty_marks_count_as_messages_and_garbage_dates_are_rejected():
    d = daily_rounds(_t("[01.10 10:00] Иван: привет", "[01.10 10:05] Оператор: [вложение без текста ×3]",
                        "[01.10 10:09] Оператор: вот"), date(2026, 11, 24))
    assert (d["days"][0]["op"], d["days"][0]["op_msgs"], d["msgs"]) == (1, 4, 5)
    # Метки с годом в тексте не бывает: цитата с такой «меткой» — продолжение сообщения, а не дата
    assert daily_rounds(_t("[01.10 10:00] Иван: y", "[01.01.0100 10:00] Оператор: x"), date(2026, 11, 24))["n_days"] == 1
    # Мусорные даты (год «перекатывается» больше чем на два года) — по дням не считаем
    lines = [f"[01.{m:02d} 10:00] Оператор: x" for m in (12, 1, 12, 1, 12, 1)]
    assert daily_rounds(_t(*lines), date(2026, 11, 24)) is None


def test_transcript_does_not_merge_empty_messages_across_days():
    from datetime import datetime
    from app.services.llm_analysis import build_transcript
    from src.models import ParsedChat, RawMessage
    stamps = [("client", datetime(2026, 10, 1, 10, 0), "привет"), ("operator", datetime(2026, 10, 1, 23, 0), ""),
              ("operator", datetime(2026, 10, 1, 23, 5), ""), ("operator", datetime(2026, 10, 2, 9, 0), ""),
              ("client", datetime(2026, 10, 3, 9, 0), "ок")]
    chat = ParsedChat.__new__(ParsedChat)
    chat.client_name = "Иван"
    chat.messages = [RawMessage(msg_id=i, dt=dt, author=a, text=t) for i, (a, dt, t) in enumerate(stamps)]
    text = build_transcript(chat)
    assert "[01.10 23:00] Оператор: [вложение без текста ×2]" in text and "[02.10 09:00] Оператор: [вложение без текста]" in text
    d = daily_rounds(text, date(2026, 11, 24))
    assert [(x["label"], x["op"], x["op_msgs"]) for x in d["days"]] == [("01.10", 1, 2), ("02.10", 1, 1), ("03.10", 0, 0)]
    assert d["msgs"] == 5
