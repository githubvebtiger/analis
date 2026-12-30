# -*- coding: utf-8 -*-
"""Тесты новой логики: штраф за неисправленную ошибку + отклонение набивщика без договорённости."""
from __future__ import annotations

import app.services.ai_jobs as J


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    """Подделка соединения: каждый execute отдаёт следующую заданную строку через fetchone();
    sql всех вызовов запоминаются в .sqls — тесты сверяют, какой именно запрос ушёл."""
    def __init__(self, rows_by_call):
        self._rows = list(rows_by_call)
        self.closed = False
        self.sqls = []

    def execute(self, sql, params=()):
        self.sqls.append(sql)
        row = self._rows.pop(0) if self._rows else None
        return _FakeResult(row)

    def close(self):
        self.closed = True


def _patch_conn(monkeypatch, rows) -> _FakeConn:
    import app.db.connection as C
    conn = _FakeConn(rows)
    monkeypatch.setattr(C, "get_conn", lambda: conn)
    return conn


def test_recurring_error_penalty_cuts_reactions(monkeypatch):
    # прошлый разбор того же оператора/этапа с тем же пропуском
    prev_data = {"missed_signals": [{"text": "не отработал возражение про риск"}]}
    # первый execute — operator_id/stage, второй — прошлый json
    conn = _patch_conn(monkeypatch, [(7, 1), (__import__("json").dumps(prev_data), None)])

    data = {
        "scores": {"emotion": 7, "human": 7, "reactions": 6, "balance": 7, "finale": 7},
        "missed_signals": [{"text": "Не отработал возражение про риск"}],
        "score_notes": {},
    }
    J._recurring_error_penalty(1, data)

    # мок должен видеть настоящий SQL, а не произвольную подделку
    assert any("FROM analyses" in s for s in conn.sqls)
    assert data["scores"]["reactions"] == 5          # срезан на 1
    assert "не исправлена" in data["score_notes"]["reactions"]
    assert data["overall"] == round(sum(data["scores"].values()) / 5, 1)


def test_recurring_error_penalty_no_hit_leaves_score(monkeypatch):
    prev_data = {"missed_signals": [{"text": "старый промах"}]}
    _patch_conn(monkeypatch, [(7, 1), (__import__("json").dumps(prev_data), None)])

    data = {"scores": {"reactions": 6}, "missed_signals": [{"text": "совсем другой промах"}], "score_notes": {}}
    J._recurring_error_penalty(1, data)

    assert data["scores"]["reactions"] == 6          # не тронули


def test_rejection_when_goal_not_reached(monkeypatch):
    # stage 1, goal_reached=False → rejected=True
    captured = {}

    def fake_analyze_single(transcript, client_name, stage, volume=None, script=None, **kw):
        return "md", {"goal_reached": False, "overall_note": "", "scores": {}}

    monkeypatch.setattr(J, "analyze_single", fake_analyze_single)
    monkeypatch.setattr(J, "llm_context", lambda **kw: _NullCtx())
    monkeypatch.setattr(J, "_chat_volume", lambda aid: None)
    monkeypatch.setattr(J, "_chat_script", lambda stage, t: "")
    monkeypatch.setattr(J, "_interim_kw", lambda aid: {})
    monkeypatch.setattr(J, "_save_chat_analysis", lambda aid, md, model, data: captured.update(data))
    monkeypatch.setattr(J, "answered_model", lambda m: m)

    J._run_analyze_single(1, "текст", "Клиент", "m", 1)

    assert captured.get("rejected") is True
    assert "Цель не достигнута" in captured.get("overall_note", "")


def test_no_rejection_when_goal_reached(monkeypatch):
    captured = {}

    def fake_analyze_single(transcript, client_name, stage, volume=None, script=None, **kw):
        return "md", {"goal_reached": True, "overall_note": "", "scores": {}}

    monkeypatch.setattr(J, "analyze_single", fake_analyze_single)
    monkeypatch.setattr(J, "llm_context", lambda **kw: _NullCtx())
    monkeypatch.setattr(J, "_chat_volume", lambda aid: None)
    monkeypatch.setattr(J, "_chat_script", lambda stage, t: "")
    monkeypatch.setattr(J, "_interim_kw", lambda aid: {})
    monkeypatch.setattr(J, "_save_chat_analysis", lambda aid, md, model, data: captured.update(data))
    monkeypatch.setattr(J, "answered_model", lambda m: m)

    J._run_analyze_single(1, "текст", "Клиент", "m", 1)

    assert captured.get("rejected") is None or captured.get("rejected") is False


def test_job_start_discards_key_when_thread_fails(monkeypatch):
    # L6: сбой Thread.start не должен залипать ключом в _running
    import threading
    import app.jobs as J

    def boom(self):
        raise RuntimeError("thread start failed")

    monkeypatch.setattr(threading.Thread, "start", boom)
    try:
        J.start("k1", lambda: None)
        raised = False
    except RuntimeError:
        raised = True
    assert raised
    assert not J.is_running("k1")


def test_budget_thousands_comma_is_not_decimal():
    # L9: «1,000» — тысячная запятая, а не «1.000» (= 1.0)
    from app.services.budget import parse_amount
    assert parse_amount("1,000") == 1000.0
    assert parse_amount("12,5") == 12.5               # десятичная запятая сохраняется
    assert parse_amount("1,000,000") == 1000000.0


def test_hyphenated_words_are_not_questions():
    # L10: «Кто-то позвонил», «Где-то тут» — однокорневые слова с дефисом, не вопросы
    from src.qualitative import is_client_question
    assert is_client_question("Кто-то позвонил") is False
    assert is_client_question("Где-то тут") is False
    assert is_client_question("Кто звонил?") is True
    assert is_client_question("Где был?") is True


def test_undated_messages_are_counted_and_break_rounds():
    # L8: сообщение с мусорной датой (день 0) должно учитываться в msgs и рвать круг
    from datetime import date
    from src.daily_rounds import daily_rounds
    head = "Переписка: Оператор ↔ Иван\n\n"
    d = daily_rounds(head + "[01.10 10:00] Оператор: a\n[00.10 10:01] Оператор: b\n[01.10 10:02] Оператор: c",
                     date(2026, 11, 24))
    assert d["msgs"] == 3              # все три сообщения в тексте учтены
    assert d["rounds"] == 2            # мусорная дата разрывает круг: a — круг 1, c — круг 2
    assert d["days"][0]["op"] == 2


def test_owner_alive_without_proc_judges_by_pid(monkeypatch):
    # Windows-ветка: /proc отсутствует вовсе — владелец жив, если pid существует
    import os
    from pathlib import Path
    import app.db.procs as P

    monkeypatch.setattr(Path, "read_text", lambda self, **kw: (_ for _ in ()).throw(FileNotFoundError("нет /proc")))
    monkeypatch.setattr(Path, "exists", lambda self: False)
    assert P._proc_start(4242) == ""                       # /proc недоступен, а не «процесса нет»
    assert P.owner_alive(f"x:{os.getpid()}:") is True      # pid существует — владелец жив