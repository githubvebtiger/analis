"""Ответы позже 2 часов и нераспознанные сообщения видны в отчёте; файл Telegram JSON с ником и поясами читается."""
import json
import math
from datetime import date

import pytest

from src.late_replies import late_replies
from src.metrics import compute_chat_metrics
from src.parser import load_telegram_json
from src.turns import _gap_hours, attach_turns_to_chat, compute_response_times
from src.validation import run_all_checks

REF = date(2026, 11, 24)


def _t(*lines):
    return "Переписка: Оператор ↔ Иван\n\n" + "\n".join(lines)


def test_late_counts_replies_not_messages():
    r = late_replies(_t("[01.10 10:00] Иван: а", "[01.10 10:05] Оператор: б", "[01.10 10:06] Оператор: б2",
                        "[01.10 11:00] Иван: в", "[01.10 14:00] Оператор: г", "[01.10 23:00] Иван: д",
                        "[02.10 09:00] Оператор: е", "[05.10 09:00] Оператор: напоминание"), REF)
    assert r == {"n": 2, "total": 3, "approx": False}


def test_border_two_hours_is_in_time():
    assert late_replies(_t("[01.10 10:00] Иван: а", "[01.10 12:00] Оператор: б"), REF)["n"] == 0
    assert late_replies(_t("[01.10 10:00] Иван: а", "[01.10 12:01] Оператор: б"), REF)["n"] == 1


def test_wait_is_from_last_client_message():
    assert late_replies(_t("[01.10 10:00] Иван: а", "[01.10 12:30] Иван: ау", "[01.10 13:00] Оператор: б"), REF)["n"] == 0


def test_merged_attachments_have_unknown_time():
    """Голосовые в 10:00 и 14:00 склеены в строку с 10:00, ответ в 14:05 — поздним не считаем."""
    lines = ["[01.10 10:00] Иван: [вложение без текста ×2]", "[01.10 14:05] Оператор: б"]
    assert late_replies(_t(*lines), REF, n_response=1) == {"n": 0, "total": 1, "approx": True}
    assert late_replies(_t(lines[0].replace(" ×2", ""), lines[1]), REF)["n"] == 1


def test_incomplete_text_is_marked_approx():
    lines = ["[01.10 10:00] Иван: а", "[01.10 10:05] Оператор: б", "[01.10 11:00] Иван: в", "[01.10 19:00] Оператор: г"]
    assert late_replies(_t(*lines), REF, n_response=1) == {"n": 1, "total": 2, "approx": False}
    assert late_replies(_t(*lines), REF, n_response=5) == {"n": 1, "total": 6, "approx": True}


def test_no_timestamps_or_filter_off_gives_none():
    assert late_replies(None) is None and late_replies(_t("Иван: а", "Оператор: б")) is None
    assert late_replies(_t("[01.10 10:00] Иван: а", "[01.10 19:00] Оператор: б"), REF, gap_seconds=0) is None


def test_cut_marker_is_not_a_late_reply():
    r = late_replies(_t("[01.10 10:00] Иван: а", "", "[...середина переписки опущена из-за объёма...]", "",
                        "[20.10 10:00] Оператор: б"), REF)
    assert r == {"n": 0, "total": 0, "approx": False}


@pytest.mark.parametrize("raw,hours", [(None, 2), ("", 2), ("2", 2), ("2.5", 2.5), ("2,5", 2.5), (" 3 ", 3), ("0", 0),
                                       ("два", 2), ("nan", 2), ("inf", 2)])
def test_gap_hours_typo_does_not_break_start(raw, hours):
    assert _gap_hours(raw) == hours


# ── Telegram JSON ──
def _json(tmp_path, msgs, **top):
    p = tmp_path / "result.json"
    p.write_text(json.dumps({**top, "messages": msgs}, ensure_ascii=False), encoding="utf-8")
    return attach_turns_to_chat(load_telegram_json(p, "x", "Иван", "Я", ["Я", "я", "Me", "me"]))


def _m(i, date_, frm, uid=None, text="привет", **kw):
    return {"id": i, "type": "message", "date": date_, "from": frm, "text": text, **({"from_id": uid} if uid else {}), **kw}


def _who(chat):
    return [m.author for m in chat.messages]


def test_json_mixed_time_zones(tmp_path):
    chat = _json(tmp_path, [_m(1, "2026-01-01T10:00:00", "Иван"), _m(2, "2026-01-01T10:05:00+03:00", "Я"),
                            _m(3, "2026-01-01T07:10:00Z", "Иван"), _m(4, "2026-01-01T10:20:00", "Я")])
    run_all_checks(chat, verbose=False)
    assert [m.dt.strftime("%H:%M") for m in chat.messages] == ["10:00", "10:05", "10:10", "10:20"]
    assert [s[2] for s in compute_response_times(chat)] == [300, 600]


def test_json_operator_under_own_name(tmp_path):
    msgs = [_m(1, "2026-01-01T10:00:00", "Иван", "user7"), _m(2, "2026-01-01T10:05:00", "ivan_petrov", "user99")]
    assert _who(_json(tmp_path, msgs, name="Иван", type="personal_chat", id=7)) == ["client", "operator"]
    # без id — по имени собеседника
    msgs = [_m(1, "2026-01-01T10:00:00", "Иван"), _m(2, "2026-01-01T10:05:00", "Пётр")]
    assert _who(_json(tmp_path, msgs, name="Иван", type="personal_chat")) == ["client", "operator"]


def test_json_only_client_wrote_has_no_operator(tmp_path):
    chat = _json(tmp_path, [_m(1, "2026-01-01T10:00:00", "Иван", "user7")], name="Иван", type="personal_chat", id=7)
    assert _who(chat) == ["client"]


def test_json_alias_wins_and_ignores_case_and_at(tmp_path):
    msgs = [_m(1, "2026-01-01T10:00:00", "Иван", "user7"), _m(2, "2026-01-01T10:05:00", "@ME", "user99")]
    assert _who(_json(tmp_path, msgs)) == ["client", "operator"]


def test_json_client_named_like_alias(tmp_path):
    msgs = [_m(1, "2026-01-01T10:00:00", "Я", "user7"), _m(2, "2026-01-01T10:05:00", "Пётр", "user99")]
    assert _who(_json(tmp_path, msgs, name="Я", type="personal_chat", id=7)) == ["client", "operator"]


def test_json_group_chat_is_not_guessed(tmp_path):
    msgs = [_m(1, "2026-01-01T10:00:00", "Иван", "user7"), _m(2, "2026-01-01T10:05:00", "Пётр", "user8")]
    assert _who(_json(tmp_path, msgs, name="Иван", type="private_group", id=7)) == ["client", "client"]


def test_json_service_messages_are_skipped(tmp_path):
    msgs = [{"id": 1, "type": "service", "date": "мусор"}, _m(2, "2026-01-01T10:00:00", "Иван"), _m(3, "2026-01-01T10:01:00", "Я")]
    assert _who(_json(tmp_path, msgs)) == ["client", "operator"]


def test_no_client_text_gives_valid_json(tmp_path):
    from app.services.analysis_service import _serialize_metrics
    from app.services.seller_base import _avg
    chat = _json(tmp_path, [_m(1, "2026-01-01T10:00:00", "Иван", text=""), _m(2, "2026-01-01T10:05:00", "Я")])
    m = _serialize_metrics(compute_chat_metrics(chat))
    assert m["ratio_operator_over_client"] is None
    json.dumps(m, allow_nan=False)
    assert _avg([1.0, math.inf, None, 3.0]) == 2.0


# ── Отчёт ──
def _page(lines, declared, parsed, client_chars=5):
    from tests.test_features_nov import _uniq, _user   # первым: импорт приложения создаёт тестовую БД
    from app.db import ensure_operator, get_conn, init_db, save_analysis, save_chat
    init_db()
    op = ensure_operator(_uniq("late_op"))
    u = _user("operator", op)
    name = _uniq("Поздний")
    text = f"Переписка: Оператор ↔ {name}\n\n" + "\n".join(x.replace("{name}", name) for x in lines)
    chat_id = save_chat(op, name, f"{name}.pdf", parsed, 2, {"transcript": text})
    full = {"results": [{"chat": {"client_name": name}, "qualitative": {}, "original_filename": f"{name}.pdf",
                         "metrics": {"median_response_seconds": 60, "min_response_seconds": 10, "max_response_seconds": 90,
                                     "n_response": 1, "chars_operator": 30, "chars_client": client_chars,
                                     "ratio_operator_over_client": 6.0 if client_chars else None}}]}
    aid = save_analysis(chat_id, op, declared, parsed, {}, {}, {}, full_analysis=full, stage=2, uploaded_by=u["id"], batch_id=_uniq("b"))
    conn = get_conn()
    conn.execute("UPDATE analyses SET created_at = '2026-11-01T10:00:00' WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    return name, " ".join(u["client"].get(f"/analysis/{aid}").text.split())


LINES = ["[16.10 08:00] {name}: привет", "[16.10 08:01] Оператор: ау", "[16.10 09:00] {name}: да", "[16.10 15:00] Оператор: ок"]


def test_report_shows_late_and_missed():
    name, page = _page(LINES, declared=103, parsed=100)
    assert "· позже 2 часов — 1 из 2 ответов" in page and "<td>1 из 2</td>" in page
    assert f"{name} — 3 сообщения из 103." in page and ">100*</span>" in page


def test_report_marks_approximate():
    _, page = _page(["[16.10 09:00] {name}: да", "[16.10 15:00] Оператор: ок"], declared=2, parsed=2)
    assert "≈1 из 2</td>" in page and "позже 2 часов — ≈1 из 2 ответов" in page


def test_report_without_late_and_missed_is_quiet():
    _, page = _page(LINES[:2], declared=2, parsed=2, client_chars=0)
    assert "· позже 2 часов —" not in page and "Файл прочитан не полностью" not in page and "<td>0 из 1</td>" in page
    assert "∞" in page and "≈" not in page
