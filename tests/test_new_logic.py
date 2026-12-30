# -*- coding: utf-8 -*-
"""Тесты новой логики: штраф за неисправленную ошибку + отклонение набивщика без договорённости."""
from __future__ import annotations

import app.services.ai_jobs as J


class _FakeResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    """Подделка соединения: каждый execute отдаёт следующую заданную строку через fetchone()."""
    def __init__(self, rows_by_call):
        self._rows = list(rows_by_call)
        self.closed = False

    def execute(self, sql, params=()):
        row = self._rows.pop(0) if self._rows else None
        return _FakeResult(row)

    def close(self):
        self.closed = True


def _patch_conn(monkeypatch, rows):
    import app.db.connection as C
    monkeypatch.setattr(C, "get_conn", lambda: _FakeConn(rows))


def test_recurring_error_penalty_cuts_reactions(monkeypatch):
    # прошлый разбор того же оператора/этапа с тем же пропуском
    prev_data = {"missed_signals": [{"text": "не отработал возражение про риск"}]}
    # первый execute — operator_id/stage, второй — прошлый json
    _patch_conn(monkeypatch, [(7, 1), (__import__("json").dumps(prev_data), None)])

    data = {
        "scores": {"emotion": 7, "human": 7, "reactions": 6, "balance": 7, "finale": 7},
        "missed_signals": [{"text": "Не отработал возражение про риск"}],
        "score_notes": {},
    }
    J._recurring_error_penalty(1, data)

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


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False