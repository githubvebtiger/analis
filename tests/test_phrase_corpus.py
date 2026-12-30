"""Корпус удачных фраз (app/services/phrase_corpus.py): извлечение реплик операторов, чистка,
кэш в настройках и блок для промта. Исход «купил» задаётся через outcome_user — effective()/is_success()
настоящие, мокаются только источники данных (переписки, настройки)."""
from __future__ import annotations

import json

import app.services.phrase_corpus as PC


def test_operator_msgs_and_clean():
    t = ("[10.03 12:00] Оператор: привет\n"
         "[10.03 12:05] Клиент: ага\n"
         "[10.03 12:10] Оператор (Иван): давай посмотрим\n")
    msgs = PC._msgs_with_context(t)             # пары (реплика операторов, предшествующая реплика клиента)
    assert len(msgs) == 2                       # строки клиента не берутся
    assert msgs[0] == ("привет", "")
    assert msgs[1] == ("давай посмотрим", "ага")   # «Оператор (Иван)» — тоже оператор; контекст — реплика клиента
    assert PC._clean("  давай   посмотрим ") == "давай посмотрим"
    assert PC._clean("«цитата»") == "цитата"


def test_build_closes_dedupe_and_filters(monkeypatch):
    rows = [
        {"id": 1, "has_text": 1, "outcome_user": json.dumps({"outcome": "bought"})},
        {"id": 2, "has_text": 1, "outcome_user": json.dumps({"outcome": "refused"})},   # отказ — не берём
        {"id": 3, "has_text": 0, "outcome_user": json.dumps({"outcome": "bought"})},   # без текста — не берём
    ]
    monkeypatch.setattr(PC, "get_outcome_rows", lambda: rows)
    monkeypatch.setattr(PC, "get_chat_transcript", lambda aid: (
        "[10.03 12:00] Оператор: привет, как дела?\n"
        "[10.03 12:05] Оператор: ок\n"
        "[10.03 12:10] Оператор: у меня самому в повышении отказали, тебе сколько платят?\n"
        "[10.03 12:15] Оператор: понимаю, сам через это проходил, давай посмотрим что сделать\n"
        "[10.03 12:20] Оператор: у меня самому в повышении отказали, тебе сколько платят?\n"
    ) if aid == 1 else "")
    good, fallback = PC.build()
    # вторая половина сделки; «ок» в неё не попала, дубли слиты, отказ/без-текста пропущены
    assert good == [
        {"text": "у меня самому в повышении отказали, тебе сколько платят?", "ctx": ""},
        {"text": "понимаю, сам через это проходил, давай посмотрим что сделать", "ctx": ""},
    ]
    assert fallback == []


def test_build_empty_when_no_success(monkeypatch):
    monkeypatch.setattr(PC, "get_outcome_rows", lambda: [])
    assert PC.build() == ([], [])


def test_build_survives_db_error(monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(PC, "get_outcome_rows", boom)
    assert PC.build() == ([], [])
    monkeypatch.setattr(PC, "get_setting", lambda k, d=None: None)
    assert PC.prompt_block() == ""              # не падает, анализ идёт без примеров


def test_get_caches_in_settings(monkeypatch):
    store = {}
    monkeypatch.setattr(PC, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(PC, "set_setting", lambda k, v: store.__setitem__(k, v))
    calls = {"n": 0}

    def rows():
        calls["n"] += 1
        return [{"id": 1, "has_text": 1, "outcome_user": json.dumps({"outcome": "bought"})}]

    monkeypatch.setattr(PC, "get_outcome_rows", rows)
    phrase = "сам через это проходил, давай посмотрим под твою ситуацию"
    monkeypatch.setattr(PC, "get_chat_transcript", lambda aid: f"[10.03 12:10] Оператор: {phrase}")
    assert [i["text"] for i in PC.get()[0]] == [phrase]
    assert calls["n"] == 1
    assert [i["text"] for i in PC.get()[0]] == [phrase]   # из кэша
    assert calls["n"] == 1                      # пересборки не было


def test_prompt_block_full(monkeypatch):
    store = {}
    monkeypatch.setattr(PC, "get_setting", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(PC, "set_setting", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(PC, "get_outcome_rows",
                        lambda: [{"id": 1, "has_text": 1, "outcome_user": json.dumps({"outcome": "bought"})}])
    monkeypatch.setattr(PC, "get_chat_transcript",
                        lambda aid: "[10.03 12:10] Оператор: сам через это проходил, давай посмотрим под твою ситуацию")
    block = PC.prompt_block()
    assert "УДАЧНЫЕ ФРАЗЫ" in block
    assert "НЕ копируй дословно" in block
    assert "сам через это проходил" in block