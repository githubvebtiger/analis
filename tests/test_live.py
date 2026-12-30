"""POST /live/analyze — живой разбор диалога для расширения VK (app/services/live_assist.py)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import login_client

CHAT = ("Привет!\n"
        "Привет, как дела? давно не общались\n"
        "Да нормально, работаю потихоньку. А ты как?\n"
        "Тоже потихоньку, деньги кончились совсем\n")


def _client(test_operator):
    return login_client(TestClient(app), test_operator["name"], test_operator["password"])


def _post(c: TestClient, text=CHAT):
    return c.post("/live/analyze", json={"text": text}, headers={"x-csrf-token": c.cookies.get("csrf_token")})


def test_live_analyze_returns_phase_state_and_variants(test_operator, monkeypatch):
    import app.services.live_assist as LA
    seen = {}

    def fake(system, user, tool, **kw):
        seen["system"], seen["user"] = system, user
        return {"phase": "Ф2", "phase_why": "собеседник сам рассказал про деньги",
                "state": "тёплый", "state_why": "отвечает охотно",
                "anchor": "деньги кончились совсем",
                "profile": {"facts": ["деньги кончились", "деньги кончились"], "objections": [], "agreements": []},
                "signals": ["деньги кончились", "  деньги кончились  "],
                "variants": [{"text": "у меня самому в повышении отказали, тебе сколько платят?", "why": "свой рассказ + вопрос"},
                             {"text": "", "why": "пустой текст отбрасываем"},
                             {"text": "а ты как Plans строишь?", "why": "вопрос сценария"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    r = _post(_client(test_operator))
    assert r.status_code == 200
    d = r.json()
    assert d["phase"] == "Ф2" and d["state"] == "тёплый"
    assert d["anchor"] == "деньги кончились совсем"     # якорь дошёл до панели
    assert d["profile"]["facts"] == ["деньги кончились"]  # профиль: дубль убран
    assert d["signals"] == ["деньги кончились"]          # дубль склеен
    assert len(d["variants"]) == 2                      # пустой вариант отброшен
    assert "СЦЕНАРИЙ ФАЗ" in seen["system"]              # сценарий фаз в промпте
    assert "деньги кончились совсем" in seen["user"]    # текст диалога дошёл


def test_live_system_is_clean_prompt(test_operator, monkeypatch):
    """SYSTEM живого разбора — только правила движения и сценарий Ф1–Ф4: без методички отчётов
    (значок «скрипт N%», время ответа) и без дубля «ПЛАН ПО ФАЗАМ» (сценарий один — PHASE_SCRIPT_LIVE)."""
    import app.services.live_assist as LA
    seen = {}

    def fake(system, user, tool, **kw):
        seen["system"] = system
        return {"phase": "Ф2", "phase_why": "w", "state": "тёплый", "state_why": "w", "anchor": "а",
                "next_step": "s", "profile": {"facts": [], "objections": [], "agreements": []},
                "signals": [], "variants": [{"text": "вариант хода оператора", "why": "w"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    _post(_client(test_operator))
    s = seen["system"]
    assert "МЕТODИЧКА" not in s and "МЕТОДИЧКА" not in s        # методичка отчётов убрана
    assert "скрипт N%" not in s and "Значок" not in s            # рубрика отчёта не в SYSTEM
    assert "ПЛАН ПО ФАЗАМ" not in s                              # дубль плана убран (сценарий один)
    assert "Ф1" in s                                             # сценарий с Ф1 дошёл


def test_live_analyze_requires_login(test_operator, monkeypatch):
    import app.services.live_assist as LA
    monkeypatch.setattr(LA, "_call_claude_structured", lambda *a, **k: pytest.fail("ИИ не должен вызываться"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    anon = TestClient(app)
    r = anon.post("/live/analyze", json={"text": CHAT})
    assert r.status_code in (401, 403)                  # csrf-мидлвэр или обработчик


def test_live_analyze_rejects_short_text(test_operator, monkeypatch):
    import app.services.live_assist as LA
    monkeypatch.setattr(LA, "_call_claude_structured", lambda *a, **k: pytest.fail("ИИ не должен вызываться"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    c = _client(test_operator)
    r = c.post("/live/analyze", json={"text": "привет"}, headers={"x-csrf-token": c.cookies.get("csrf_token")})
    assert r.status_code == 400
    # текст длиннее 20 символов, но строк меньше MIN_LINES — сервис сам отрабатывает
    r2 = _post(c, text="Привет, как дела?\nНормально работаю потихоньку, а у тебя как жизнь?\n")
    assert r2.status_code == 502                        # LLMCallError «слишком короткий»


def test_live_analyze_without_key(test_operator, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    c = _client(test_operator)
    r = _post(c)
    assert r.status_code == 400
    assert "ключ" in r.json()["error"].lower()


def test_live_analyze_ai_error_is_502(test_operator, monkeypatch):
    import app.services.live_assist as LA
    from app.services.llm_analysis import LLMCallError

    def fake(*a, **k):
        raise LLMCallError("ИИ недоступен")
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    c = _client(test_operator)
    r = _post(c)
    assert r.status_code == 502
    assert "ИИ недоступен" in r.json()["error"]


def test_live_analyze_truncates_long_dialog(test_operator, monkeypatch):
    import app.services.live_assist as LA
    seen = {}

    def fake(system, user, tool, **kw):
        seen["user"] = user
        return {"phase": "Ф3", "phase_why": "возражения", "state": "сложный", "state_why": "сомневается",
                "signals": [], "variants": [{"text": "понимаю сомнения, давай так…", "why": "снятие возражения"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    c = _client(test_operator)
    long_text = ("строка сообщения\n" * (LA.MAX_TEXT // 10 + 50)) + "последнее сообщение клиента\n"
    r = _post(c, text=long_text)
    assert r.status_code == 200
    assert len(seen["user"]) <= LA.MAX_TEXT + 200      # сам диалог ≤ MAX_TEXT, плюс заголовки блоков
    assert "последнее сообщение" in seen["user"]        # хвост сохранён


def test_live_prompt_splits_context_and_current_moment(test_operator, monkeypatch):
    """Длинный диалог режется на «Ранее (контекст)» и «Текущий момент» — модель не цепляется за середину."""
    import app.services.live_assist as LA
    seen = {}

    def fake(system, user, tool, **kw):
        seen["user"] = user
        return {"phase": "Ф3", "phase_why": "возражения", "state": "сложный", "state_why": "сомневается",
                "anchor": "реплика номер 30",
                "signals": [], "variants": [{"text": "понимаю сомнения, давай так…", "why": "снятие возражения"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    c = _client(test_operator)
    text = "\n".join(f"реплика номер {i}" for i in range(1, 31))
    r = _post(c, text=text)
    assert r.status_code == 200
    assert "Ранее (контекст" in seen["user"]
    assert "Текущий момент" in seen["user"]
    assert "реплика номер 1" in seen["user"]            # начало ушло в контекст
    assert "реплика номер 30" in seen["user"]           # хвост — в текущий момент
    assert r.json()["anchor"] == "реплика номер 30"


def _answer():
    return {"phase": "Ф2", "phase_why": "спрашивает о деньгах", "state": "тёплый", "state_why": "отвечает охотно",
            "signals": [], "variants": [{"text": "вариант ответа оператору", "why": "шаг сценария"}]}


def test_agent_pass_live_analyze(test_operator, monkeypatch):
    """Вход по коду пропуска: продажник не залогинен, но пропуск привязан к оператору."""
    import app.services.live_assist as LA
    from app.db import create_user
    from app.services import agent_access as A
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(LA, "_call_claude_structured", lambda *a, **k: _answer())
    # пропуск выдаёт админ: в тестовой БД своего админа нет — заводим временного
    adm = create_user(f"adm_live_{test_operator['id']}", "adminpass12345", role="admin")
    token = A.create_link("тест", adm, "7d", test_operator["id"], False)
    c = TestClient(app)
    r = c.post(f"/a/{token}/live/analyze", json={"text": CHAT})
    assert r.status_code == 200
    assert r.json()["phase"] == "Ф2"


def test_agent_pass_bad_and_unbound(test_operator, monkeypatch):
    import app.services.live_assist as LA
    from app.db import create_user
    from app.services import agent_access as A
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(LA, "_call_claude_structured", lambda *a, **k: _answer())
    adm = create_user(f"adm_live2_{test_operator['id']}", "adminpass12345", role="admin")
    c = TestClient(app)
    bad = c.post("/a/неверный-код/live/analyze", json={"text": CHAT})
    assert bad.status_code == 403
    token = A.create_link("без оператора", adm, "7d", None, False)
    r = c.post(f"/a/{token}/live/analyze", json={"text": CHAT})
    assert r.status_code == 400
    assert "оператор" in r.json()["error"]


def test_normalize_drops_unknown_phase_and_caps_lists():
    import app.services.live_assist as LA
    raw = {"phase": "Ф9", "phase_why": "не по схеме", "state": "злой", "state_why": "",
           "signals": [f"сигнал {i}" for i in range(9)],
           "profile": {"facts": [f"факт {i}" for i in range(9)], "objections": "не список", "agreements": []},
           "variants": [{"text": f"вариант ответа номер {i}", "why": "why"} for i in range(6)]}
    d = LA._normalize(raw)
    assert d["phase"] == "" and d["state"] == ""
    assert len(d["signals"]) == LA.MAX_SIGNALS
    assert len(d["variants"]) == LA.MAX_VARIANTS
    assert len(d["profile"]["facts"]) == LA.PROFILE_MAX    # профиль режется
    assert d["profile"]["objections"] == []                # не-список → пусто


def test_live_analyze_injects_corpus(test_operator, monkeypatch):
    import app.services.live_assist as LA
    import app.services.phrase_corpus as PC
    monkeypatch.setattr(LA, "get_setting", lambda key, default=None: "1")  # корпус включён для теста
    seen = {}

    def fake(system, user, tool, **kw):
        seen["system"] = system
        return {"phase": "Ф3", "phase_why": "сомнение в тексте", "state": "сложный", "state_why": "проверяет",
                "anchor": "а точно откуда инсайд?", "profile": {}, "signals": [],
                "variants": [{"text": "слушаю, давай разберём твой случай по сути", "why": "отработка"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setattr(PC, "prompt_block",
                        lambda: "\n\n=== УДАЧНЫЕ ФРАЗЫ ИЗ ЗАКРЫВШИХСЯ ДИАЛОГОВ ===\n- тестовая удачная фраза")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    r = _post(_client(test_operator))
    assert r.status_code == 200
    assert "УДАЧНЫЕ ФРАЗЫ" in seen["system"]               # корпус дошёл до промта
    assert "тестовая удачная фраза" in seen["system"]


def test_live_analyze_avoid_block(monkeypatch):
    """Перегенерация: прошлые варианты уходят в промпт блоком «не понравились»."""
    import app.services.live_assist as LA
    seen = {}

    def fake(system, user, tool, **kw):
        seen["user"] = user
        return {"phase": "Ф3", "phase_why": "w", "state": "сложный", "state_why": "w",
                "anchor": "а", "profile": {}, "signals": [],
                "variants": [{"text": "другой вариант перегенерации", "why": "иной подход"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    LA.analyze_dialog("\n".join(f"строка {i}" for i in range(12)), avoid=["старый вариант один"])
    assert "НЕ ПОНРАВИЛИСЬ" in seen["user"]                 # блок перегенерации дошёл до промта
    assert "старый вариант один" in seen["user"]            # сам вариант тоже указан


def test_live_analyze_returns_corpus_for_panel(test_operator, monkeypatch):
    """Готовые фразы корпуса (основной + запасной слои) уходят в ответ — панель показывает их."""
    import app.services.live_assist as LA
    import app.services.phrase_corpus as PC
    monkeypatch.setattr(LA, "get_setting", lambda key, default=None: "1")  # корпус включён для теста

    def fake(system, user, tool, **kw):
        return {"phase": "Ф3", "phase_why": "w", "state": "сложный", "state_why": "w",
                "anchor": "а", "profile": {}, "signals": [],
                "variants": [{"text": "вариант ответа", "why": "why"}]}
    items = [{"text": f"удачная фраза {i}", "ctx": ""} for i in range(10)]
    extras = [{"text": f"запасная фраза {i}", "ctx": ""} for i in range(4)]
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setattr(PC, "prompt_block", lambda: "")
    monkeypatch.setattr(PC, "get", lambda force=False: (items, extras))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    r = _post(_client(test_operator))
    assert r.status_code == 200
    assert r.json()["corpus"] == (items + extras)[:LA.CORPUS_LIMIT]   # оба слоя, режется по пределу


def test_live_analyze_corpus_hidden_by_default(test_operator, monkeypatch):
    """Корпус скрыт по умолчанию (мало переписок — не с чего брать): промпт без блока фраз, corpus пустой."""
    import app.services.live_assist as LA
    import app.services.phrase_corpus as PC
    seen = {}

    def fake(system, user, tool, **kw):
        seen["system"] = system
        return {"phase": "Ф3", "phase_why": "w", "state": "сложный", "state_why": "w",
                "anchor": "а", "profile": {}, "signals": [],
                "variants": [{"text": "вариант ответа", "why": "why"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setattr(PC, "prompt_block", lambda: "\n\n=== УДАЧНЫЕ ФРАЗЫ ===\n- фраза")
    monkeypatch.setattr(PC, "get", lambda force=False: (["x"], []))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    r = _post(_client(test_operator))
    assert r.status_code == 200
    assert "УДАЧНЫЕ ФРАЗЫ" not in seen["system"]      # блок корпуса не дошёл до промта
    assert r.json()["corpus"] == []                   # панель скрывает блок


def test_live_analyze_corpus_failure_does_not_break(test_operator, monkeypatch):
    """Корпус упал — разбор всё равно отвечает, corpus пустой."""
    import app.services.live_assist as LA
    import app.services.phrase_corpus as PC

    def fake(system, user, tool, **kw):
        return {"phase": "Ф2", "phase_why": "w", "state": "тёплый", "state_why": "w",
                "anchor": "а", "profile": {}, "signals": [],
                "variants": [{"text": "вариант ответа", "why": "why"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    monkeypatch.setattr(PC, "prompt_block", lambda: "")
    monkeypatch.setattr(PC, "get", lambda force=False: (_ for _ in ()).throw(RuntimeError("БД упала")))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    r = _post(_client(test_operator))
    assert r.status_code == 200
    assert r.json()["corpus"] == []


def test_corpus_build_two_layers(monkeypatch):
    """Мало фраз из купивших сделок — запасной слой из nezakrytyh диалогов добирает минимум."""
    import app.services.phrase_corpus as PC
    rows = [{"id": 1}, {"id": 2}, {"id": 3}]
    outcomes = {1: "bought", 2: "refused", 3: "ghosted"}
    texts = {
        1: "Оператор: единственная фраза из купившей сделки здесь",
        2: "Оператор: фраза из отказавшегося диалога номер один",
        3: "Оператор: фраза из пропавшего диалога номер два",
    }
    monkeypatch.setattr(PC, "get_outcome_rows", lambda: rows)
    monkeypatch.setattr(PC, "outcome_has_text", lambda row: True)
    monkeypatch.setattr(PC, "effective", lambda row: {"state": "ok", "outcome": outcomes[row["id"]]})
    monkeypatch.setattr(PC, "get_chat_transcript", lambda cid: texts.get(cid, ""))
    good, extra = PC.build()
    assert good == [{"text": "единственная фраза из купившей сделки здесь", "ctx": ""}]
    assert extra == [{"text": "фраза из отказавшегося диалога номер один", "ctx": ""},
                     {"text": "фраза из пропавшего диалога номер два", "ctx": ""}]  # добраны до MIN_ITEMS


def test_corpus_build_no_fallback_when_successes_enough(monkeypatch):
    """Успешных сделок достаточно — запасной слой не подключается."""
    import app.services.phrase_corpus as PC
    monkeypatch.setattr(PC, "PER_CHAT", 8)
    rows = [{"id": 1}, {"id": 2}]
    texts = {
        1: "\n".join(f"Оператор: фраза купившей сделки номер {i}" for i in range(1, 13)),
        2: "Оператор: фраза из отказавшегося диалога",
    }
    monkeypatch.setattr(PC, "get_outcome_rows", lambda: rows)
    monkeypatch.setattr(PC, "outcome_has_text", lambda row: True)
    monkeypatch.setattr(PC, "effective",
                        lambda row: {"state": "ok", "outcome": "bought" if row["id"] == 1 else "refused"})
    monkeypatch.setattr(PC, "get_chat_transcript", lambda cid: texts.get(cid, ""))
    good, extra = PC.build()
    assert len(good) >= PC.MIN_ITEMS and extra == []


def test_corpus_prompt_block_labels_fallback(monkeypatch):
    """Запасной слой в промпте помечен: брать стиль и краткость, но не сами ходы; каждая фраза
    показывает ситуацию, на которую она была ответом."""
    import app.services.phrase_corpus as PC
    monkeypatch.setattr(PC, "get", lambda force=False: (
        [{"text": "фраза купившей сделки", "ctx": "сомнение в тексте"}],
        [{"text": "фраза отказавшегося", "ctx": ""}]))
    block = PC.prompt_block()
    assert "УДАЧНЫЕ ФРАЗЫ ИЗ ЗАКРЫВШИХСЯ ДИАЛОГОВ" in block
    assert "НЕ ЗАКРЫЛИСЯ ПОКУПКОЙ" in block
    assert "НЕ сами ходы" in block
    assert "была ответом на ситуацию: «сомнение в тексте»" in block   # ситуация показана
    assert "ТОЛЬКО когда" in block                                    # правило: брать только при похожей ситуации


def test_corpus_phrase_keeps_situation_context(monkeypatch):
    """Фразу хранят вместе с ситуацией, на которую она была ответом — предшествующая реплика клиента."""
    import app.services.phrase_corpus as PC
    rows = [{"id": 1}]
    transcript = ("Клиент: а точно откуда инсайд, не подделать что ли?\n"
                  "Оператор: смотри дату и время внутри ВК — подделать такую нельзя\n")
    monkeypatch.setattr(PC, "get_outcome_rows", lambda: rows)
    monkeypatch.setattr(PC, "outcome_has_text", lambda row: True)
    monkeypatch.setattr(PC, "effective", lambda row: {"state": "ok", "outcome": "bought"})
    monkeypatch.setattr(PC, "get_chat_transcript", lambda cid: transcript)
    good, extra = PC.build()
    assert len(good) == 1
    assert good[0]["text"] == "смотри дату и время внутри ВК — подделать такую нельзя"
    assert good[0]["ctx"] == "а точно откуда инсайд, не подделать что ли?"


def test_live_analyze_regen_single(monkeypatch):
    """Перегенерация одного варианта: блок называет позицию, сам вариант не повторяется."""
    import app.services.live_assist as LA
    seen = {}

    def fake(system, user, tool, **kw):
        seen["user"] = user
        return {"phase": "Ф3", "phase_why": "w", "state": "сложный", "state_why": "w",
                "anchor": "а", "profile": {}, "signals": [],
                "variants": [{"text": "новый вариант для позиции", "why": "иной подход"}]}
    monkeypatch.setattr(LA, "_call_claude_structured", fake)
    LA.analyze_dialog("\n".join(f"строка {i}" for i in range(12)), avoid=["старый вариант"], regen=1)
    assert "ПЕРЕГЕНЕРАЦИЯ ОДНОГО ВАРИАНТА" in seen["user"]  # блок одного варианта дошёл
    assert "позиция 2" in seen["user"]                      # позиция названа верно
    assert "старый вариант" in seen["user"]                 # непринятый вариант указан
