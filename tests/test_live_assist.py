"""Память живого разбора по chat_id (app/services/live_assist.py + app/db/live_state.py).

Повторный вызов для того же чата получает блок «ПАМЯТЬ ЭТОГО ЧАТА»: достигнутая фаза не
откатывается (максимум по всем вызовам), профиль клиента дополняется, уже предложенные ходы
уходят в промпт — модель продолжает разговор, а не повторяется. Тесты делят одну тестовую БД:
ключ по chat_id, live_state чистится после каждого теста.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import login_client

CHAT = ("Привет!\n"
        "Привет, как дела? давно не общались\n"
        "Да нормально, работаю потихоньку. А ты как?\n"
        "Тоже потихоньку, деньги кончились совсем\n")

CHAT2 = CHAT + "\nКлиент: да, работаю курьером, денег в обрез\n"


@pytest.fixture(autouse=True)
def _clean_memory():
    """Тестовая БД одна на прогон: таблица памяти живого разбора чистится после каждого теста."""
    yield
    from app.db import _db
    with _db() as conn:
        conn.execute("DELETE FROM live_state")


def _client(test_operator):
    return login_client(TestClient(app), test_operator["name"], test_operator["password"])


def _post(c: TestClient, text=CHAT, chat_id=None):
    body = {"text": text}
    if chat_id:
        body["chat_id"] = chat_id
    return c.post("/live/analyze", json=body, headers={"x-csrf-token": c.cookies.get("csrf_token")})


def _fake_llm(monkeypatch, answers):
    """Подмена ИИ: каждый вызов пишет промпт в calls и берёт следующий ответ из очереди."""
    import app.services.live_assist as LA
    calls = []

    def fake(system, user, tool, **kw):
        calls.append({"system": system, "user": user})
        return answers.pop(0)
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    return calls


def _ans(phase="Ф2", facts=None, variants=("вариант advising клиенту про работу",), next_step="следующий шаг сценария", steps=None):
    return {"phase": phase, "phase_why": "w", "state": "тёплый", "state_why": "w",
            "anchor": "а", "next_step": next_step,
            "scenario_step": steps[0] if steps else "",
            "profile": {"facts": list(facts or []), "objections": [], "agreements": []},
            "signals": [],
            "variants": [{"text": v, "why": "w"} for v in variants]}


def test_second_call_gets_memory_block(test_operator, monkeypatch):
    """Второй вызов того же chat_id видит в промпте уже предложенные ходы и профиль — не повторяет их."""
    calls = _fake_llm(monkeypatch, [_ans(facts=["деньги кончились"], variants=("расспроси про работу клиента",)),
                                    _ans(facts=["деньги кончились"], variants=("новый вариант advising",))])
    c = _client(test_operator)
    r = _post(c, chat_id="mem-one")
    assert r.status_code == 200
    r2 = _post(c, text=CHAT2, chat_id="mem-one")
    assert r2.status_code == 200
    assert "ПАМЯТЬ ЭТОГО ЧАТА" not in calls[0]["user"]          # первый вызов: память пуста
    assert "ПАМЯТЬ ЭТОГО ЧАТА" in calls[1]["user"]              # второй: блок памяти дошёл
    assert "расспроси про работу клиента" in calls[1]["user"]   # сам предложенный ход указан
    assert "деньги кончились" in calls[1]["user"]               # профиль из памяти в промпте


def test_prompt_orders_not_to_regress_phase(test_operator, monkeypatch):
    """Блок памяти называет достигнутую фазу: более бедный текст не откатывает фазу назад."""
    calls = _fake_llm(monkeypatch, [_ans(phase="Ф3"), _ans(phase="Ф1")])
    c = _client(test_operator)
    _post(c, chat_id="mem-two")
    _post(c, chat_id="mem-two")
    assert "Ф3" in calls[1]["user"]
    assert "не откатывайся" in calls[1]["user"]


def test_phase_is_monotonic_between_calls(test_operator, monkeypatch):
    """Фаза — максимум по всем вызовам: Ф3 → Ф1 (бедный текст) остаётся Ф3, Ф4 поднимает её."""
    calls = _fake_llm(monkeypatch, [_ans(phase="Ф3"), _ans(phase="Ф1"), _ans(phase="Ф4")])
    c = _client(test_operator)
    r1 = _post(c, chat_id="mem-three")
    assert r1.json()["phase"] == "Ф3"
    r2 = _post(c, chat_id="mem-three")
    assert r2.json()["phase"] == "Ф3"                    # отката нет — фаза зафиксирована
    r3 = _post(c, chat_id="mem-three")
    assert r3.json()["phase"] == "Ф4"                    # движение вперёд сохраняется
    from app.db.live_state import get_live_state
    st = get_live_state("mem-three")
    assert st["phase"] == "Ф4" and st["phase_idx"] == 3  # в БД — максимум


def test_profile_merges_between_calls(test_operator, monkeypatch):
    """Профиль клиента дополняется между вызовами: старые факты не теряются, новые добавляются."""
    calls = _fake_llm(monkeypatch, [_ans(facts=["факт старый"]), _ans(facts=["факт новый"])])
    c = _client(test_operator)
    _post(c, chat_id="mem-four")
    r2 = _post(c, chat_id="mem-four")
    facts = r2.json()["profile"]["facts"]
    assert "факт старый" in facts and "факт новый" in facts
    assert "факт старый" in calls[1]["user"]             # старый факт ушёл в промпт второго вызова


def test_moves_are_not_duplicated_in_memory(test_operator, monkeypatch):
    """Один и тот же ход, предложенный дважды, хранится в памяти один раз."""
    _fake_llm(monkeypatch, [_ans(variants=("один и тот же совет",)), _ans(variants=("один и тот же совет",))])
    c = _client(test_operator)
    _post(c, chat_id="mem-five")
    _post(c, chat_id="mem-five")
    from app.db.live_state import get_live_state
    assert get_live_state("mem-five")["moves"].count("один и тот же совет") == 1


def test_new_message_reaches_current_moment(test_operator, monkeypatch):
    """Инкрементальное обновление текста: свежая реплика клиента попадает в «Текущий момент»."""
    calls = _fake_llm(monkeypatch, [_ans(), _ans()])
    c = _client(test_operator)
    _post(c, chat_id="mem-six")
    _post(c, text=CHAT2, chat_id="mem-six")
    moment = calls[1]["user"].split("Текущий момент")[1]
    assert "работаю курьером" in moment                  # новая реплика — в текущий момент


def test_without_chat_id_no_memory(test_operator, monkeypatch):
    """Вызов без chat_id: блок памяти не строится и ничего не пишется — старый вызов не ломается."""
    calls = _fake_llm(monkeypatch, [_ans(), _ans()])
    c = _client(test_operator)
    _post(c, chat_id="mem-seven")
    _post(c, text=CHAT2)
    assert "ПАМЯТЬ ЭТОГО ЧАТА" not in calls[1]["user"]
    from app.db.live_state import get_live_state
    assert get_live_state("mem-seven")["moves"]          # запись есть
    # а вызов без chat_id ничего не создал
    from app.db import _db
    with _db() as conn:
        rows = conn.execute("SELECT chat_id FROM live_state").fetchall()
    assert [r["chat_id"] for r in rows] == ["mem-seven"]


def test_analyze_dialog_memory_unit(monkeypatch):
    """Память работает и на прямом вызове analyze_dialog(chat_id=...) — роутер просто пробрасывает поле."""
    import app.services.live_assist as LA
    calls = _fake_llm(monkeypatch, [_ans(phase="Ф2", variants=("первый совет по диалогу",)),
                                    _ans(phase="Ф2", variants=("второй совет по диалогу",))])
    LA.analyze_dialog(CHAT, chat_id="mem-eight")
    LA.analyze_dialog(CHAT2, chat_id="mem-eight")
    assert "первый совет по диалогу" in calls[1]["user"]
    from app.db.live_state import get_live_state
    st = get_live_state("mem-eight")
    assert st["moves"] == ["первый совет по диалогу", "второй совет по диалогу"]
    assert st["next_step"] == "следующий шаг сценария"


def test_tool_schema_requires_scenario_step():
    """Модель обязана вернуть scenario_step — какой подпункт сценария отработан; шаг копится в памяти."""
    import app.services.live_assist as LA
    schema = LA._LIVE_TOOL["input_schema"]
    assert "scenario_step" in schema["properties"]
    assert "scenario_step" in schema["required"]
    assert "scenario_step" in LA.SYSTEM          # задача описана в промпте
    assert LA._normalize({**_ans(phase="Ф2"), "phase": "Ф2",
                          "signals": [], "variants": [{"text": "нормальный вариант текста", "why": "w"}]
                          })["scenario_step"] == _ans()["scenario_step"]


def test_memory_block_has_phase_ladder(test_operator, monkeypatch):
    """Второй вызов видит лестницу фаз: достигнутая и следующая ступень — модель ведёт по порядку."""
    calls = _fake_llm(monkeypatch, [_ans(phase="Ф2"), _ans(phase="Ф2")])
    c = _client(test_operator)
    _post(c, chat_id="ladder-one")
    _post(c, chat_id="ladder-one")
    assert "Пройдено: Ф1, Ф2" in calls[1]["user"]
    assert "Следующая ступень: Ф3" in calls[1]["user"]


def test_steps_accumulate_and_reach_prompt(test_operator, monkeypatch):
    """Отработанные шаги сценария копятся в памяти и уходят в промпт следующего вызова."""
    calls = _fake_llm(monkeypatch, [_ans(phase="Ф2", steps=["переслать переписку Основа-Лицо"]),
                                    _ans(phase="Ф2", steps=["спросить о целях"])])
    c = _client(test_operator)
    _post(c, chat_id="steps-one")
    _post(c, chat_id="steps-one")
    from app.db.live_state import get_live_state
    st = get_live_state("steps-one")
    assert "переслать переписку Основа-Лицо" in st["steps"]      # шаг сохранён
    assert "переслать переписку Основа-Лицо" in calls[1]["user"]  # и дошёл в промпт


def test_phase_skip_warning_logged(test_operator, monkeypatch, caplog):
    """Перескок фазы больше чем на одну ступень — в лог (БД держит максимум, но оператор видит скачок)."""
    import logging
    _fake_llm(monkeypatch, [_ans(phase="Ф1"), _ans(phase="Ф3")])   # Ф1(0) → Ф3(2): скачок
    c = _client(test_operator)
    with caplog.at_level(logging.WARNING, logger="app.services.live_assist"):
        _post(c, chat_id="skip-one")
        _post(c, chat_id="skip-one")
    assert any("skip-one" in str(r.getMessage()) for r in caplog.records)


def test_unknown_phase_keeps_fixed_phase_in_result(test_operator, monkeypatch):
    import app.services.live_assist as LA
    raws = []
    def fake(system, user, tool, **kw):
        raws.append(1)
        a = _ans(phase="Ф2")
        if len(raws) == 2:
            a = _ans(phase="ФХ")           # мусорная фаза — нормализуется в ""
        return a
    LA._call_claude_structured = fake
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    c = _client(test_operator)
    _post(c, chat_id="unknown-one")
    r2 = _post(c, chat_id="unknown-one")
    assert "phase" in r2.json(), r2.text
    assert r2.json()["phase"] == "Ф2"      # откат не сжёг фазу и в панели


def _two_pass_llm(monkeypatch, plan_fails=False):
    """Подмена ИИ для two-pass: вызовы пишутся в calls; план-вызов либо отдаёт план, либо падает."""
    import app.services.live_assist as LA
    from app.errors import AI_BAD_ANSWER
    from app.services.llm_analysis import LLMCallError
    calls = []

    def fake(system, user, tool, **kw):
        calls.append({"tool": tool["name"], "user": user, "kw": kw})
        if tool["name"] == "live_assist_plan":
            if plan_fails:
                raise LLMCallError(AI_BAD_ANSWER)
            return {"phase": "Ф2", "phase_why": "w", "state": "тёплый", "state_why": "w",
                    "anchor": "а", "next_step": "шаг плана", "scenario_step": "подпункт плана",
                    "signals": []}
        return _ans(phase="Ф2")
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    return calls


def test_two_pass_off_by_default(test_operator, monkeypatch):
    """Tумблер LIVE_TWO_PASS выключен по умолчанию — один вызов, как раньше."""
    calls = _two_pass_llm(monkeypatch)
    monkeypatch.delenv("LIVE_TWO_PASS", raising=False)
    c = _client(test_operator)
    r = _post(c, chat_id="tp-off")
    assert r.json()["phase"] == "Ф2"
    assert [x["tool"] for x in calls] == ["live_assist"]


def test_two_pass_on_plan_then_variants(test_operator, monkeypatch):
    """Tумблер включён: pass-1 — план (фаза и шаг), pass-2 — варианты по плану."""
    calls = _two_pass_llm(monkeypatch)
    monkeypatch.setenv("LIVE_TWO_PASS", "1")
    c = _client(test_operator)
    r = _post(c, chat_id="tp-on")
    assert [x["tool"] for x in calls] == ["live_assist_plan", "live_assist"]
    assert "шаг плана" in calls[1]["user"] and "подпункт плана" in calls[1]["user"]
    assert r.json()["phase"] == "Ф2"


def test_two_pass_plan_failure_falls_back(test_operator, monkeypatch):
    """План-вызов упал — страховка: полный разбор одним вызовом, результат как при выключенном тумблере."""
    calls = _two_pass_llm(monkeypatch, plan_fails=True)
    monkeypatch.setenv("LIVE_TWO_PASS", "1")
    c = _client(test_operator)
    r = _post(c, chat_id="tp-fb")
    assert r.json()["phase"] == "Ф2"
    assert [x["tool"] for x in calls] == ["live_assist_plan", "live_assist"]