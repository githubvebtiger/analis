"""Напоминания о себе: сообщение продажника, когда собеседник не ответил, а с прошлого
сообщения продажника прошёл час и больше. Слишком часто — ошибка."""
from datetime import date

from src.reminders import reminders

HEAD = "Переписка: Оператор ↔ Иван\n\n"
REF = date(2026, 11, 24)


def _t(*lines):
    return HEAD + "\n".join(lines)


def test_no_timestamps_gives_none():
    assert reminders(None) is None and reminders("") is None
    assert reminders(HEAD + "Оператор: привет\nИван: привет") is None


def test_single_message_has_no_reminders():
    r = reminders(_t("[01.10 10:00] Оператор: привет"), REF)
    assert r["n"] == 0 and r["items"] == [] and r["errors"] == [] and r["freq"] == "" and r["max_streak"] == 0


def test_gap_59_is_same_round_60_is_reminder():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 10:59] Оператор: тут?"), REF)
    assert r["n"] == 0
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 11:00] Оператор: тут?"), REF)
    assert r["n"] == 1
    it = r["items"][0]
    assert (it["label"], it["gap_min"], it["gap_label"], it["text"], it["streak_pos"]) == ("01.10 11:00", 60, "1 ч", "тут?", 1)


def test_gap_counts_from_last_operator_message():
    # 10:00 → 10:30 (тот же заход) → 11:20: от 10:30 прошло 50 минут — не напоминание
    r = reminders(_t("[01.10 10:00] Оператор: а", "[01.10 10:30] Оператор: б", "[01.10 11:20] Оператор: в"), REF)
    assert r["n"] == 0


def test_client_reply_resets_streak_and_is_not_reminder():
    r = reminders(_t(
        "[01.10 10:00] Оператор: привет",
        "[02.10 10:00] Оператор: ау",          # напоминание 1, серия 1
        "[02.10 12:00] Иван: тут",
        "[03.10 12:00] Оператор: как ты",      # после ответа собеседника — не напоминание
        "[04.10 12:00] Оператор: ау?",         # напоминание, серия 1 заново
    ), REF)
    assert [i["streak_pos"] for i in r["items"]] == [1, 1]
    assert r["max_streak"] == 1 and r["errors"] == []


def _codes(*days_hours):
    """Оператор пишет в эти моменты («ДД ЧЧ:ММ»), собеседник молчит; первое — не напоминание."""
    r = reminders(_t(*[f"[{x[:2]}.10 {x[3:]}] Оператор: а" for x in days_hours]), REF)
    return [e["code"] for e in r["errors"]], [i["early"] for i in r["items"]]


def test_norm_day_then_two_days_is_ok():
    assert _codes("01 10:00", "02 10:00", "04 10:00", "06 10:00") == ([], [False, False, False])


def test_norm_borders_are_exact_hours():
    assert _codes("01 10:00", "02 09:59")[1] == [True]
    assert _codes("01 10:00", "02 10:00")[1] == [False]
    assert _codes("01 10:00", "02 10:00", "04 09:59")[1] == [False, True]
    assert _codes("01 10:00", "02 10:00", "04 10:00")[1] == [False, False]


def test_two_early_in_a_row_is_error():
    r = reminders(_t("[16.10 08:00] Оператор: привет", "[16.10 11:02] Оператор: ау", "[16.10 18:40] Оператор: ну что"), REF)
    assert [(e["code"], e["label"], e["when"], e["when_text"]) for e in r["errors"]] == [
        ("too_early", "Напоминал слишком рано несколько раз подряд", ["16.10 11:02", "16.10 18:40"], "16.10: 11:02, 18:40")]


def test_two_days_counted_from_reminder_not_from_its_tail():
    """Напомнил в 15:00, дописал в 15:50 — 2 дня считаем от 15:00; первое — от последнего сообщения без ответа."""
    assert _codes("01 10:00", "01 15:00", "01 15:50", "03 15:20") == ([], [True, False])
    assert _codes("01 10:00", "01 15:00", "01 15:50", "03 14:59") == (["too_early"], [True, True])
    assert _codes("01 10:00", "01 10:30", "02 10:10")[1] == [True]


def test_single_early_is_not_error():
    assert _codes("01 10:00", "01 15:00") == ([], [True])                                   # только первое раннее
    assert _codes("01 10:00", "02 10:00", "03 10:00") == ([], [False, True])                # только второе раннее
    # ранние есть, но не подряд
    assert _codes("01 10:00", "01 15:00", "03 15:00", "04 15:00") == ([], [True, False, True])


def test_every_day_is_error_from_third_reminder():
    """Раз в день: первое в срок, второе и третье раньше двух дней."""
    r = reminders(_t(*[f"[0{d}.10 10:00] Оператор: а" for d in (1, 2, 3, 4)]), REF)
    assert r["errors"][0]["when"] == ["03.10 10:00", "04.10 10:00"] and r["max_streak"] == 3


def test_reply_between_early_reminders_is_not_error():
    lines = ["[16.10 08:00] Оператор: а", "[16.10 10:00] Оператор: ау", "[16.10 11:00] Иван: тут",
             "[16.10 11:05] Оператор: б", "[16.10 14:00] Оператор: ау"]
    r = reminders(_t(*lines), REF)
    assert [i["early"] for i in r["items"]] == [True, True] and r["errors"] == []
    r = reminders(_t(*[x for x in lines if "Иван" not in x]), REF)
    assert [e["code"] for e in r["errors"]] == ["too_early"]



def test_year_boundary_gap():
    r = reminders(_t("[30.12 10:00] Оператор: с наступающим", "[02.01 10:00] Оператор: ау"), date(2027, 1, 5))
    assert r["items"][0]["gap_min"] == 3 * 24 * 60 and r["items"][0]["gap_label"] == "3 д"


def test_empty_mark_is_one_message():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 12:30] Оператор: [вложение без текста ×3]"), REF)
    assert r["n"] == 1 and r["items"][0]["text"] == "вложение" and r["items"][0]["gap_label"] == "2 ч"


def test_forwarded_by_operator_counts_as_operator():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор (переслал(а) от «Макс»): гляди"), REF)
    assert r["n"] == 1


def test_long_text_is_shortened():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: " + "слово " * 40), REF)
    assert r["items"][0]["text"].endswith("…") and len(r["items"][0]["text"]) <= 81


def test_garbage_dates_give_none():
    lines = [f"[01.{m:02d} 10:00] Оператор: x" for m in (12, 1, 12, 1, 12, 1)]
    assert reminders(_t(*lines), REF) is None


def test_frequency_classes_on_borders():
    def freq(gap_h):
        h1 = 10 + gap_h
        day, hour = 1 + h1 // 24, h1 % 24
        return reminders(_t("[01.10 10:00] Оператор: а", f"[{day:02d}.10 {hour:02d}:00] Оператор: б"), REF)
    assert freq(11)["freq"] == "many_per_day" and freq(11)["freq_label"] == "несколько раз в день"
    assert freq(12)["freq"] == "daily" and freq(12)["freq_label"] == "раз в день"
    assert freq(35)["freq"] == "daily"
    assert freq(36)["freq"] == "day_and_half" and freq(47)["freq_label"] == "раз в полтора дня"
    assert freq(48)["freq"] == "every_2_3" and freq(48)["freq_label"] == "раз в 2–3 дня"
    assert freq(83)["freq"] == "every_2_3"
    assert freq(84)["freq"] == "rare" and freq(84)["freq_label"] == "реже"


def test_attach_daily_adds_reminders_only_for_stage_2(monkeypatch):
    from app.services import report_view
    text = _t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: ау")
    monkeypatch.setattr(report_view, "get_transcripts", lambda ids: {i: text for i in ids})
    rows = [{"id": 1, "stage": 2, "created_at": "2026-11-01T10:00:00"},
            {"id": 2, "stage": 1, "created_at": "2026-11-01T10:00:00"},
            {"id": 3, "stage": None, "created_at": "2026-11-01T10:00:00"}]   # старые строки без этапа — этап 2
    results = [{"analysis_id": 1}, {"analysis_id": 2}, {"analysis_id": 3}]
    report_view.attach_daily(results, rows)
    assert results[0]["reminders"]["n"] == 1
    assert results[1]["reminders"] is None
    assert results[2]["reminders"]["n"] == 1
    assert all(r["daily"] for r in results)   # дневные круги — как раньше, для обоих этапов


def _report_page(stage: int, text_lines):
    from tests.test_features_nov import _uniq, _user   # первым: импорт приложения создаёт тестовую БД
    from app.db import ensure_operator, get_conn, init_db, save_analysis, save_chat
    init_db()
    op = ensure_operator(_uniq("rem_op"))
    u = _user("operator", op)
    name = _uniq("Напом")
    text = f"Переписка: Оператор ↔ {name}\n\n" + "\n".join(l.replace("{name}", name) for l in text_lines)
    chat_id = save_chat(op, name, f"{name}.pdf", len(text_lines), 2, {"transcript": text})
    full = {"results": [{"chat": {"client_name": name}, "qualitative": {}, "original_filename": f"{name}.pdf",
                         "metrics": {"median_response_seconds": 60, "min_response_seconds": 10, "max_response_seconds": 90,
                                     "n_response": 1, "chars_operator": 30, "chars_client": 5,
                                     "ratio_operator_over_client": 6.0}}]}
    aid = save_analysis(chat_id, op, 8, 8, {}, {}, {}, full_analysis=full, stage=stage, uploaded_by=u["id"], batch_id=_uniq("b"))
    conn = get_conn()
    conn.execute("UPDATE analyses SET created_at = '2026-11-01T10:00:00' WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    return u["client"].get(f"/analysis/{aid}").text


def test_report_page_shows_reminders_for_seller():
    page = _report_page(2, ["[16.10 08:00] Оператор: привет", "[16.10 11:02] Оператор: ау",
                            "[16.10 18:40] Оператор: ну что", "[17.10 09:00] {name}: да"])
    assert "Напоминания о себе" in page
    assert "Напоминал 2 раза" in page and "чаще всего несколько раз в день" in page
    assert "Напоминал слишком рано несколько раз подряд" in page and "16.10: 11:02, 18:40" in page
    assert page.count(">рано</span>") == 2 and 'title="Норма — сутки"' in page and 'title="Норма — 2 дня"' in page
    assert "<td>ну что</td>" in page          # строка таблицы (ловит rm.items вместо rm['items'])


def test_report_page_seller_without_reminders():
    page = _report_page(2, ["[16.10 08:00] Оператор: привет", "[16.10 08:05] {name}: да"])
    assert "Не напоминал о себе — собеседник отвечал" in page


def test_report_page_no_reminders_block_for_stage_1():
    page = _report_page(1, ["[16.10 08:00] Оператор: привет", "[16.10 11:02] Оператор: ау"])
    assert "Напоминания о себе" not in page


CUT = "[...середина переписки опущена из-за объёма...]"


def test_cut_marker_breaks_chain_no_false_reminder():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 10:10] Оператор: ок", "", CUT, "",
                     "[20.10 10:00] Оператор: продолжаем"), REF)
    assert r["n"] == 0 and r["max_streak"] == 0


def test_cut_marker_resets_streak_but_message_before_cut_still_counts():
    r = reminders(_t("[01.10 10:00] Оператор: а", "[02.10 10:00] Оператор: б", "[03.10 10:00] Оператор: в", "",
                     CUT, "", "[20.10 10:00] Оператор: г", "[21.10 10:00] Оператор: д"), REF)
    # до разрыва две (б, в); после — «г» начинает заново, «д» — первое напоминание
    assert [i["label"] for i in r["items"]] == ["02.10 10:00", "03.10 10:00", "21.10 10:00"]
    assert [i["streak_pos"] for i in r["items"]] == [1, 2, 1]
    assert r["errors"] == []


def test_error_when_text_grouped_by_day():
    r = reminders(_t("[25.10 08:00] Оператор: а", "[25.10 11:22] Оператор: б", "[25.10 16:42] Оператор: в",
                     "[13.11 11:41] Оператор: г", "[13.11 16:05] Оператор: д"), REF)
    e = r["errors"][0]
    # 13.11 11:41 — в срок, раннее после него одно: не ошибка
    assert e["when_text"] == "25.10: 11:22, 16:42"
    assert e["when"][0] == "25.10 11:22"


def test_attach_daily_reminders_failure_keeps_daily(monkeypatch):
    from app.services import report_view
    text = _t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: ау")
    monkeypatch.setattr(report_view, "get_transcripts", lambda ids: {i: text for i in ids})

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(report_view, "reminders_of", boom)
    results = [{"analysis_id": 1}]
    report_view.attach_daily(results, [{"id": 1, "stage": 2, "created_at": "2026-11-01T10:00:00"}])
    assert results[0]["reminders"] is None and results[0]["daily"]


def test_attach_daily_shared_analysis_skips_reminders(monkeypatch):
    from app.services import report_view
    text = _t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: ау")
    monkeypatch.setattr(report_view, "get_transcripts", lambda ids: {i: text for i in ids})
    results = [{"analysis_id": 1}, {"analysis_id": 1}]
    report_view.attach_daily(results, [{"id": 1, "stage": 2, "created_at": "2026-11-01T10:00:00"}])
    assert all(r["reminders"] is None for r in results)


def test_attach_daily_bad_stage_does_not_kill_daily(monkeypatch):
    from app.services import report_view
    text = _t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: ау")
    monkeypatch.setattr(report_view, "get_transcripts", lambda ids: {i: text for i in ids})
    results = [{"analysis_id": 1}]
    report_view.attach_daily(results, [{"id": 1, "stage": "мусор", "created_at": "2026-11-01T10:00:00"}])
    assert results[0]["daily"]


def test_report_page_escapes_html_in_message():
    page = _report_page(2, ["[16.10 08:00] Оператор: привет", "[16.10 11:02] Оператор: <b>ау</b>"])
    assert "&lt;b&gt;ау&lt;/b&gt;" in page and "<b>ау</b>" not in page
