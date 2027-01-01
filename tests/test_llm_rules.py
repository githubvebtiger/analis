"""Правила разбора ИИ, которые держит код, а не только промпт."""
from app.services.llm_analysis import _drop_kstati, _normalize_recs, _volume_hint
from app.services.qual_prompts import SYSTEM_SINGLE, SYSTEM_GROUP


def test_volume_hint():
    assert _volume_hint(None) == ""
    assert _volume_hint((0, 0)) == ""
    h = _volume_hint((5832, 2904))
    assert "оператор 5832" in h and "собеседник 2904" in h and "2.01" in h
    assert "∞" in _volume_hint((100, 0))


def test_question_demands_are_dropped():
    data = {
        "scores": {"emotion": 7, "human": 7, "reactions": 7, "balance": 7, "finale": 7},
        "weaknesses": [
            "Нет уточняющих вопросов по конкретным цифрам (500 тыс., просадка)",
            "Скорее общую сентенцию в ответ, чем конкретный вопрос по деталям",
            "Оператор задаёт давящие вопросы про деньги",
        ],
        "missed_signals": [
            {"quote": "в январе огромная просадка", "note": "Нет вопроса о масштабе просадки или деталях фондирования",
             "suggested": "Ого, серьёзная просадка"},
            {"quote": "Не повезло со здоровьем", "note": "Серьёзное признание закрыто сменой темы",
             "suggested": "Кстати про здоровье — держись. А ты чем сейчас занят?"},
        ],
        "recommendations": [{"kind": "rewrite", "original": "Ок", "suggested": "Вендинг кстати неплохая тема", "why": "x"}],
    }
    n = _normalize_recs(data)
    assert n["weaknesses"] == ["Оператор задаёт давящие вопросы про деньги"]
    assert len(n["missed_signals"]) == 1
    assert n["missed_signals"][0]["suggested"] == "Про здоровье, держись. А ты чем сейчас занят?"  # «кстати» вырезан, тире → запятая
    assert all("кстати" not in (r.get("suggested") or "").lower() for r in n["recommendations"])


def test_drop_kstati_keeps_text():
    assert _drop_kstati("Да, согласен. Кстати, вот тебе сколько нужно?") == "Да, согласен. Вот тебе сколько нужно?"
    assert _drop_kstati("Без мостика") == "Без мостика"


def test_prompt_has_operator_standards():
    for p in (SYSTEM_SINGLE, SYSTEM_GROUP):
        assert "Рубрика оценки" in p
        assert "Подстройка под стиль собеседника" in p
        assert "Без давления и допросов" in p
        assert "САМОПРОВЕРКА" in p


def test_real_misses_survive_filter():
    from app.services.llm_analysis import _asks_question
    for t in ["нет ответа на вопрос о работе", "вместо ответа на вопрос — шаблон",
              "не поинтересовался его самочувствием после больницы", "не спросил разрешения, сразу скинул ссылку",
              "Про детей не спросил ничего конкретного, ушёл сразу в тему капитала",
              "Критичный сигнал о ранении обработан одной фразой без уточняющих вопросов",
              "зачем вопрос про деньги в лоб", None, ["x"], 5]:
        assert not _asks_question(t), t
    assert _asks_question("Не спросил, почему оба ИП закрылись")


def test_missing_rec_cannot_resurrect_dropped_signal():
    data = {
        "missed_signals": [{"quote": "просадка", "note": "нет вопроса о масштабе просадки", "suggested": "x"}],
        "recommendations": [{"kind": "missing", "trigger": "просадка", "suggested": "y",
                             "why": "не уточнил детали просадки"}],
    }
    assert _normalize_recs(data)["missed_signals"] == []


def test_drop_kstati_keeps_operator_case():
    assert _drop_kstati("ну смотри сам). кстати а ты где?") == "ну смотри сам). а ты где?"
    assert _drop_kstati("Кстати — а ты где?") == "А ты где?"
    assert _drop_kstati("А сколько нужно, кстати?") == "А сколько нужно?"


def test_heavy_signal_verbs_kept():
    from app.services.llm_analysis import _asks_question
    for t in ["у него погиб брат, без вопросов и сочувствия", "нет вопроса, заболел — оператор промолчал",
              "Нет уточняющих вопросов про переезд, хотя он развёлся",
              "На сильные личные сигналы (армия сломала планы, ребёнок и семья) реакции формальные, без уточняющих вопросов"]:
        assert not _asks_question(t), t
    assert _asks_question("Нет вопроса о масштабе просадки")


def test_retry_failure_keeps_first_answer(monkeypatch):
    from app.services import llm_analysis as L
    calls = []
    def fake(system, user, tool, max_tokens=4000):
        calls.append(1)
        if len(calls) == 1:
            return {"client_type": "Закрытый", "overall": 6, "strengths": ["a"], "weaknesses": [], "recommendations": [],
                    "continuation_chance": 5, "verdict": "v"}
        raise L.LLMCallError("rate limit")
    monkeypatch.setattr(L, "_call_claude_structured", fake)
    md, data = L.analyze_single("[01.01 10:00] Оператор: привет", "Клиент", 2)
    assert len(calls) == 2 and data["verdict"] == "v"


def test_volume_rule_penalizes_only_less():
    from app.services.qual_prompts import SYSTEM_SINGLE, SYSTEM_SINGLE_STAGE1, SYSTEM_GROUP
    for p in (SYSTEM_SINGLE, SYSTEM_SINGLE_STAGE1, SYSTEM_GROUP):
        assert "норма при ЛЮБОМ значении" in p
        assert "Голосовые, фото и стикеры собеседника в подсчёт символов не входят" in p
        assert "минус только если это простыни" not in p
        assert "нет давления или" in p and "пограничная зона" in p
    assert "только ниже ~0.7" in _volume_hint((70, 100))


def test_strict_schema_shape():
    from app.services.llm_analysis import _strict_schema
    from app.services.qual_prompts import ANALYSIS_TOOL, ANALYSIS_TOOL_STAGE2
    for tool in (ANALYSIS_TOOL, ANALYSIS_TOOL_STAGE2):
        s = _strict_schema(tool["input_schema"])
        def walk(n):
            if isinstance(n, dict):
                assert "maxItems" not in n
                if n.get("type") == "object":
                    assert n.get("additionalProperties") is False
                for v in n.values(): walk(v)
            elif isinstance(n, list):
                for v in n: walk(v)
        walk(s)
    # исходная схема не мутирует
    assert "additionalProperties" not in ANALYSIS_TOOL["input_schema"]


def test_strict_schema_keeps_field_names():
    from app.services.llm_analysis import _strict_schema
    s = _strict_schema({"type": "object", "properties": {"minimum": {"type": "number", "minimum": 0},
                                                          "items": {"type": "array", "maxItems": 3, "items": {"type": "string"}}}})
    assert set(s["properties"]) == {"minimum", "items"}
    assert "minimum" not in s["properties"]["minimum"] and "maxItems" not in s["properties"]["items"]


def test_strict_fallback_on_400(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5")
    import httpx
    from app.services import llm_analysis as L
    sent = []

    class Resp:
        def __init__(self, code, body):
            self.status_code, self.text, self._body = code, json_dumps(body), body
        def json(self):
            return self._body

    def json_dumps(b):
        import json
        return json.dumps(b)

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            import copy; sent.append(copy.deepcopy(json))
            if len(sent) == 1:
                return Resp(400, {"error": {"message": "tools.0.strict: not supported"}})
            return Resp(200, {"content": [{"type": "tool_use", "input": {"ok": 1}}]})

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    out = L._call_claude_structured("s", "u", {"name": "t", "input_schema": {"type": "object", "properties": {}}})
    assert out == {"ok": 1} and len(sent) == 2
    assert sent[0]["tools"][0].get("strict") is True and "strict" not in sent[1]["tools"][0]


def test_empty_chat_is_not_scored(monkeypatch):
    import pytest
    from app.services import llm_analysis as L
    assert not L.has_messages("Переписка: Оператор ↔ ТЕСТ1\n")
    assert not L.has_messages(None)
    assert L.has_messages("Переписка: Оператор ↔ Иван\n[01.10 13:04] Оператор: Привет")
    monkeypatch.setattr(L, "_call_claude_structured", lambda *a, **k: pytest.fail("не должно звать модель"))
    with pytest.raises(L.LLMCallError):
        L.analyze_single("Переписка: Оператор ↔ ТЕСТ1\n", "ТЕСТ1")


def test_weaknesses_without_intensifiers():
    from app.services.llm_analysis import _soften
    assert _soften("Сильный перекос по объёму") == "Перекос по объёму"
    assert _soften("Явный намёк на капитал не подхвачен") == "Намёк на капитал не подхвачен"
    assert _soften("Ответы очень длинные, собеседник крайне скупо отвечает") == "Ответы длинные, собеседник скупо отвечает"
    assert _soften("Оператор давит после отказа") == "Оператор давит после отказа"
    assert _soften("Собеседник не очень вовлечён") == "Собеседник не очень вовлечён"
    assert _soften("Отвечал сухо. Очень длинные паузы") == "Отвечал сухо. Длинные паузы"
    assert _soften("«Очень длинные» сообщения") == "«Длинные» сообщения"
    assert _soften("Много сильных сторон, но сильнее давит") == "Много сильных сторон, но сильнее давит"
    d = _normalize_recs({"weaknesses": ["Сильный разрыв объёма"]})
    assert d["weaknesses"] == ["Разрыв объёма"]


def _fake_api(monkeypatch, responses):
    import httpx
    from app.services import llm_analysis as L

    class Resp:
        def __init__(self, status, body):
            self.status_code, self._b = status, body
            import json
            self.text = json.dumps(body)
        def json(self): return self._b

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return Resp(200, r)

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    return L


def test_thinking_ate_the_limit(monkeypatch):
    import httpx, pytest
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5")
    L = _fake_api(monkeypatch, [
        {"stop_reason": "max_tokens", "content": [{"type": "thinking", "thinking": "..."}]},
        {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "начало ответа"}]},
        # таймаут чтения не повторяется (запрос ушёл и оплачен) — сразу ошибка
        httpx.ReadTimeout("slow"),
        {"stop_reason": "max_tokens", "content": [{"type": "tool_use", "input": {"chats": [1]}}]},
    ])
    with pytest.raises(L.LLMCallError, match="не уместил ответ"):
        L._call_claude("s", "u")
    assert L._call_claude("s", "u").endswith("_[ответ обрезан по лимиту длины]_")
    with pytest.raises(L.LLMCallError, match="слишком долго"):
        L._call_claude("s", "u")
    with pytest.raises(L.LLMCallError, match="не уместил ответ"):
        L._call_claude_structured("s", "u", {"name": "t", "input_schema": {"type": "object", "properties": {}}})


def test_rules_are_cached_and_sonnet55_uses_json_output(monkeypatch):
    """Правила разбора идут с точкой кэша; Sonnet 5.5 — без принудительного tool_choice."""
    import copy, httpx, json
    from app.services import llm_analysis as L
    sent = []

    class Resp:
        status_code = 200
        def __init__(self, body): self._b = body; self.text = json.dumps(body)
        def json(self): return self._b

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            sent.append(copy.deepcopy(json))
            if "output_config" in json:
                return Resp({"stop_reason": "end_turn", "content": [
                    {"type": "thinking", "thinking": ""}, {"type": "text", "text": '{"ok": 1}'}]})
            return Resp({"stop_reason": "tool_use", "content": [{"type": "tool_use", "input": {"ok": 2}}]})

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    tool = {"name": "t", "input_schema": {"type": "object", "properties": {"ok": {"type": "integer"}}}}

    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5")
    assert L._call_claude_structured("правила", "u", tool) == {"ok": 2}
    assert sent[-1]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent[-1]["tool_choice"]["type"] == "tool"

    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    assert L._call_claude_structured("правила", "u", tool, max_tokens=1000) == {"ok": 1}
    p = sent[-1]
    assert "tool_choice" not in p and "tools" not in p
    assert p["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert p["system"][0]["cache_control"] == {"type": "ephemeral"} and p["max_tokens"] == 2000


def test_overall_is_mean_of_scores():
    d = _normalize_recs({"scores": {"emotion": 7, "human": 8, "reactions": 7, "balance": 8, "finale": 6}, "overall": 7.5})
    assert d["overall"] == 7.2


def test_seller_overall_is_mean_of_six_with_sale():
    # Продажник: шестой балл sale входит в общую; комментарий к нему сохраняется
    d = _normalize_recs({"scores": {"emotion": 9, "human": 8, "reactions": 7, "balance": 8, "finale": 8, "sale": 5},
                         "score_notes": {"sale": "Ф2: о целях не спросил"}, "overall": 9})
    assert d["overall"] == 7.5 and d["scores"]["sale"] == 5 and d["score_notes"]["sale"] == "Ф2: о целях не спросил"
    # Русский ключ и строка вместо числа — как у остальных баллов
    d = _normalize_recs({"scores": {"emotion": 8, "human": 8, "reactions": 8, "balance": 8, "finale": 8, "Продажа": "6"}})
    assert d["scores"]["sale"] == 6 and d["overall"] == 7.7


def test_seller_prompt_has_stretched_scale_and_sale_score():
    from app.services import qual_prompts as Q
    s1, s2 = Q.system_single(1), Q.system_single(2)
    # Набивщик — та же строгая шкала, что у продажника (с 31.12.2026), но пять баллов
    assert "ТИПИЧНАЯ ОЦЕНКА ДЛЯ" not in s1 and "замечаний нет И есть хотя бы одно сильное место" in s1 \
        and "пять баллов" in s1 and "sale" not in s1
    assert "sale" not in Q.ANALYSIS_TOOL["input_schema"]["properties"]["scores"]["properties"]
    # Продажник — шкала без «7–8 по умолчанию», шестой балл, общая — среднее шести
    assert "ТИПИЧНАЯ ОЦЕНКА ДЛЯ" not in s2 and "не ниже 7, пока нет" not in s2
    assert "замечаний нет И есть хотя бы одно сильное место" in s2 and "sale — шестой балл" in s2 and "среднее арифметическое шести" in s2
    assert "balance не ниже 7" not in s2 and "7–8" not in s2 and "финал и работа по фазам продажи" in s2
    for must in ("Подстройка под стиль собеседника", "Без давления и допросов", "САМОПРОВЕРКА"):
        assert must in s2
    sc = Q.ANALYSIS_TOOL_STAGE2["input_schema"]["properties"]["scores"]
    assert sc["properties"]["sale"] == {"type": "integer"} and "sale" in sc["required"]
    notes = Q.ANALYSIS_TOOL_STAGE2["input_schema"]["properties"]["score_notes"]
    assert "sale" in notes["properties"] and notes["required"] == sc["required"]
    assert "score_notes" in Q.ANALYSIS_TOOL_STAGE2["input_schema"]["required"]
    assert "score_notes" not in Q.ANALYSIS_TOOL["input_schema"]["required"]
    # Мягкой шкалы («7–8 по умолчанию») больше нет ни у кого
    assert not any("ТИПИЧНАЯ ОЦЕНКА ДЛЯ" in p for p in (Q.SYSTEM_GROUP_STAGE2, Q.SYSTEM_GROUP, Q.system_single(1)))


def test_scale_is_strict_for_both_stages():
    """Строгая шкала: продажник с 22.12.2026, набивщик с 31.12.2026; с 31.12.2026 норма — 7,
    8 требует сильного места с цитатой, самопроверка «все ≥ 8»."""
    from app.services import qual_prompts as Q
    from app.services.llm_analysis import scale_era
    s1, s2 = Q.system_single(1), Q.system_single(2)
    for must in ("Норма — не сильное место", "в РАЗНЫХ моментах разговора", "Своя история — шаг сценария",
                 "обязательная норма (7)"):
        assert must in s1 and must in s2, must
    for must in ("Итоговая самопроверка", "замечаний нет И есть хотя бы одно сильное место"):
        assert must in s1 and must in s2, must
    for must in ("Сильный ход — конкретный и выше сценария", "это и есть норма (7), а не сильный ход", "норма, а не «сухость»"):
        assert must in s2 and must not in s1, must
    # У набивщика своя лестница finale и ни слова о sale; у продажника — фазы
    assert "Цель набивщика — НЕ назначить встречу" in s1 and "Цель набивщика" not in s2
    assert "в блоке этапа продажника" in s2 and "в блоке этапа продажника" not in s1
    assert [scale_era(d) for d in ({}, {"scale": None}, {"scale": 2}, {"scale": 3}, {"scale": 4}, {"scale": 5}, None)] == \
        ["old", "old", "new", "new", "strict", "strict", "old"]


def test_seller_analysis_retries_once_without_sale_score(monkeypatch):
    from app.services import llm_analysis as L
    calls = []
    base = {"scores": {k: 8 for k in ("emotion", "human", "reactions", "balance", "finale")}, "client_type": "Контактный",
            "strengths": [], "weaknesses": [], "recommendations": [], "continuation_chance": 5, "verdict": "ок",
            "reply_check": [], "phases": {"reached": 2, "items": [], "overall": "x"}}

    def fake(system, user, tool, max_tokens=4000):
        calls.append(user)
        d = {**base, "scores": dict(base["scores"])}
        if len(calls) > 1:
            d["scores"]["sale"] = 5
        return d
    monkeypatch.setattr(L, "_call_claude_structured", fake)
    monkeypatch.setattr(L, "REPLY_CHECK", False)
    md, data = L.analyze_single("[01.01 10:00] Оператор: привет\n[01.01 10:01] Иван: привет", "Иван", stage=2)
    assert len(calls) == 2 and data["scores"]["sale"] == 5 and data["overall"] == 7.5 and data["scale"] == 4
    assert "шесть чисел" in calls[0] and "Продажа (работа по фазам) | 5/10" in md
    # Набивщику шестой балл не нужен — повтора нет
    calls.clear()
    md, data = L.analyze_single("[01.01 10:00] Оператор: привет\n[01.01 10:01] Иван: привет", "Иван", stage=1)
    assert len(calls) == 1 and "sale" not in data["scores"] and "пять чисел" in calls[0] and "Продажа" not in md
    assert data["scale"] == L.SCALE_STAGE1_STRICT   # строгая шкала набивщика с 31.12.2026
    # Набивщик, а модель всё же вернула шестой балл — отбрасываем, общая — среднее пяти
    monkeypatch.setattr(L, "_call_claude_structured",
                        lambda *a, **k: {**base, "scores": {**base["scores"], "sale": 2}, "score_notes": {"sale": "x"}})
    md, data = L.analyze_single("[01.01 10:00] Оператор: привет\n[01.01 10:01] Иван: привет", "Иван", stage=1)
    assert "sale" not in data["scores"] and "sale" not in data["score_notes"] and data["overall"] == 8.0



def test_unknown_model_rejecting_tool_choice_falls_back_to_json(monkeypatch):
    import copy, httpx, json
    from app.services import llm_analysis as L
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-6")
    sent = []

    class Resp:
        def __init__(self, status, body): self.status_code, self._b = status, body; self.text = json.dumps(body)
        def json(self): return self._b

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            sent.append(copy.deepcopy(json))
            if "tool_choice" in json:
                return Resp(400, {"error": {"message": 'tool_choice: type "tool" and "any" are not supported for this model.'}})
            return Resp(200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"ok": 3}'}]})

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    tool = {"name": "t", "input_schema": {"type": "object", "properties": {"ok": {"type": "integer"}}}}
    assert L._call_claude_structured("s", "u", tool) == {"ok": 3}
    assert "output_config" in sent[-1] and "tool_choice" not in sent[-1]


def test_signal_that_only_repeats_operator_is_dropped():
    reply = ("разве 0.0002 больше 0.0008? Монета от двух тысячных выросла до восьми тысячных, вот её график, "
             "может будет понятнее 3600 баксов заработал это пиздец Главное деньги вывести")
    same = {"quote": "Почему средняя цена входа больше чем цена выхода?", "operator_reply": reply,
            "note": "сорвался в эмоции", "suggested": reply.replace("понятнее 3600", "понятнее. 3600").replace("Главное", "главное")}
    real = dict(same, suggested="Да, тут легко запутаться, вход был ниже. " + reply)
    one_word = dict(same, suggested="Сочувствую. " + reply)
    stub = dict(same, operator_reply="(нет ответа)", suggested="Держись, брат.")
    d = _normalize_recs({"scores": {}, "missed_signals": [same]})
    assert d["missed_signals"] == []
    d = _normalize_recs({"scores": {}, "missed_signals": [real, one_word, stub]})
    assert len(d["missed_signals"]) == 3


def test_script_usage():
    from src.script_match import script_usage
    hooks = [
        "Так вот, написал ему уточнить некоторые моменты и он мне рассказал про то как зарабатывает на криптовалюте с помощью маркет мейкеров. Слышал что-то про это?",
        "Как я понял, речь идет о держателях крипты, притом не самой популярной, которые за определенную сумму через посредников сообщают, когда будут совершать продажу.",
        "Да вот поэтому и хочу разобрать в этой теме получше. Все таки цена в 50 тыс. рублей сразу не малая. Потому и написал тебе, дабы ты посмотрел трезвым взглядом.",
    ]
    script = "\n\n".join(hooks)
    # Весь скрипт одним многоабзацным сообщением (Telegram) — строки без заголовка тоже его
    multi = f"Переписка: Оператор ↔ Иван\n[01.10 10:00] Оператор: {script}\n[01.10 10:05] Иван: не слышал"
    u = script_usage(multi, [script])
    assert u["copied"] == 1.0 and u["flag"] and u["own"] == 0.0
    # Реплики собеседника не считаются; двоеточие внутри сообщения — не новый автор
    own = ("Переписка\n[01.10 10:00] Оператор: Слушай, тут знакомый рассказал про крипту, говорит заработал.\n"
           f"Цена: 50 тысяч, ты в таком разбираешься?\n[01.10 10:05] Иван: {script}")
    u = script_usage(own, [script])
    assert u["copied"] < 0.1 and not u["flag"] and u["own"] == 1.0
    # Ранняя переписка: дошёл только до первого хука, но шлёт его слово в слово
    long_script = script + "\n\n" + " ".join(f"слово{i}" for i in range(400))
    early = f"Переписка\n[01.10 10:00] Оператор: {hooks[0]}\n[01.10 10:01] Оператор: {hooks[1]}"
    u = script_usage(early, [long_script])
    assert u["copied"] < 0.2 and u["own"] == 0.0 and u["flag"]


def test_short_script_does_not_count_as_copied():
    from src.script_match import script_usage
    greet = "Привет, как поживаешь, помнишь мужика с которым я общался про электронику из Китая?"
    tr = (f"Переписка\n[01.10 10:00] Оператор: {greet}\n[01.10 10:02] Оператор: " +
          "Я тут на выходных ездил на рыбалку с братом, поймали щуку килограмма на три, потом жарили "
          "на костре и до ночи сидели, разговаривали про работу и про то, куда бы съездить летом всей семьёй.")
    u = script_usage(tr, [greet])
    assert u["copied"] == 0.0 and not u["flag"]


def test_script_hint_numbers_always_give_direction():
    """С цифрами скрипта строка идёт всегда (для own_words); предписание human — только при flag."""
    from app.services.llm_analysis import _script_hint
    assert _script_hint(None) == ""
    h = _script_hint({"copied": 0.3, "own": 0.85, "flag": False})
    assert "15% текста оператора" in h and "own_words" in h and "weaknesses" not in h
    h = _script_hint({"copied": 0.72, "own": 0.2, "flag": True})
    assert "80% текста оператора" in h and "перенесён на 72%" in h and "weaknesses" in h
    h = _script_hint({"copied": 0.1, "own": 0.3, "flag": True})
    assert "70% текста оператора" in h and "перенесён" not in h


def test_nabiv_scripts_repo_file():
    """Скрипты набивщика из репо: 13 ниш, текст не пустой, ветки «Собеседник:» вычищены."""
    from src.nabiv_scripts import nabiv_scripts
    from src.script_match import script_usage
    scripts = nabiv_scripts()
    assert len(scripts) == 13 and all(s["title"] and s["text"].strip() for s in scripts)
    assert all("Собеседник:" not in s["text"] for s in scripts)
    # Оператор гоняет реплики из «Риэлтора» дословно → своя малая доля
    lines = next(s for s in scripts if s["title"] == "Риэлтор")["text"].splitlines()[:3]
    tr = "Переписка\n" + "\n".join(f"[01.10 10:0{i}] Оператор: {r}" for i, r in enumerate(lines)) \
         + "\n[01.10 10:09] Иван: а ты сам откуда будешь знать?"
    u = script_usage(tr, [s["text"] for s in scripts])
    assert u["own"] < 0.2 and u["flag"]


def test_chat_script_stage1_uses_repo_scripts(monkeypatch):
    """_chat_script: этап 1 берёт скрипты набивщика из файла + DB stage 1; этап 2 — только DB."""
    from app.services import ai_jobs as J
    monkeypatch.setattr(J, "list_scripts", lambda stage: [{"text": "db stage скрипт"}])
    texts = J.list_scripts(1)
    # Набивщик с файлом: цифры считаются по union файла и DB
    tr = "Переписка\n[01.10 10:00] Оператор: короткое своё сообщение про жизнь и работу"
    u1 = J._chat_script(1, tr)
    assert u1 is not None and u1["own"] > 0.5          # свой текст против скриптов набивщика
    u2 = J._chat_script(2, tr)
    assert u2 is not None                              # этап 2 — DB продажника
    assert J._chat_script(1, None) is None and J._chat_script(2, None) is None


def test_own_words_field_and_report_row():
    """own_words в обеих схемах; строка «Как говорит оператор» в отчёте — только при наличии поля."""
    from app.services import qual_prompts as Q
    from app.services.llm_analysis import _fmt_analysis_md
    for tool in (Q.ANALYSIS_TOOL, Q.ANALYSIS_TOOL_STAGE2):
        props = tool["input_schema"]["properties"]
        assert "own_words" in props and "own_words_note" in props
        assert "own_words" in tool["input_schema"]["required"]
        assert props["own_words"]["enum"] == ["своими словами", "смешанно", "заготовки"]
    base = {"overall": 7.5, "overall_note": "ок", "continuation_chance": 6, "verdict": "в",
            "scores": {"emotion": 8, "human": 8, "reactions": 8, "balance": 8, "finale": 8}, "client_type": "Контактный"}
    md = _fmt_analysis_md(dict(base), "Иван")
    assert "Как говорит оператор" not in md
    md = _fmt_analysis_md({**base, "own_words": "заготовки", "own_words_note": "Почти всё из скрипта."}, "Иван")
    assert "### Как говорит оператор\nзаготовки. Почти всё из скрипта." in md
    # Строка идёт после типа собеседника и до критериев
    assert md.index("Как говорит оператор") < md.index("### Критерии оценки")


def test_reply_check_texts_and_issues(monkeypatch):
    """Разметка списка: текст реплики по номеру, без дублей с карточками, раздел в выгрузке."""
    from app.services import llm_analysis as L
    tr = ("Переписка: Оператор ↔ Иван\n"
          "[30.10 15:57] Оператор: таким темпом смогу свою табачку запустить\n"
          "[30.10 15:58] Иван: Уже есть наброски?\n"
          "[30.10 15:58] Оператор: Или ипотеку закрыть\n"
          "[30.10 16:10] Иван: Я сам еле выбрался, не ведись\n"
          "[30.10 16:11] Оператор: Да ладно, тема рабочая\n"
          "[30.10 16:20] Иван: А ты как выходные провёл?\n"
          "[30.10 16:21] Оператор: На рыбалке был")
    sent = {}

    def fake(system, user, tool, max_tokens=4000):
        sent["user"] = user
        return {"scores": {k: 7 for k in ("emotion", "human", "reactions", "balance", "finale")},
                "reply_check": [{"n": 1, "status": "partial", "note": "ответил про ипотеку"},
                                {"n": 2, "status": "missed", "note": "предупреждение пропущено"},
                                {"n": 3, "status": "answered", "note": "ок"}],
                "missed_signals": [{"quote": "Я сам еле выбрался, не ведись", "operator_reply": "Да ладно, тема рабочая",
                                    "note": "мимо", "suggested": "Понимаю, осторожность не помешает. Да ладно, тема рабочая"}]}
    monkeypatch.setattr(L, "_call_claude_structured", fake)
    md, d = L.analyze_single(tr, "Иван", 2)
    assert "СПИСОК ДЛЯ ПРОВЕРКИ" in sent["user"] and "1. [30.10 15:58] Уже есть наброски?" in sent["user"]
    assert d["reply_check"][0]["text"] == "Уже есть наброски?" and d["reply_check"][1]["text"].startswith("Я сам еле")
    # Блок в отчёт и выгрузку не выводим: проверка работает внутри, находки — в сигналах и слабых сторонах
    assert "Вопросы и реплики без ответа" not in md
    # Набивщику список не даём
    L.analyze_single(tr, "Иван", 1)
    assert "СПИСОК ДЛЯ ПРОВЕРКИ" not in sent["user"]


def test_reply_candidates_keywords_and_forwards():
    from src.reply_check import reply_candidates, HEAVY
    for w in ("долго ждать", "долгосрочно", "здорово получилось", "скинул скрин", "умеренно рискую", "кредитка есть"):
        assert not HEAVY.search(w), w
    for w in ("долги душат", "здоровье подкашивает", "меня кинули", "в кредите", "не ведись", "Я ели выбрался", "На 200 к попал в ремонт"):
        assert HEAVY.search(w), w
    tr = ("Переписка: Оператор ↔ Иван\n"
          "[01.10 10:00] Оператор (переслал(а) от «Наставник»): Риск есть? Долги закроешь?\n"
          "[01.10 10:01] Иван (переслал(а) от «Брат»): А сколько стоит вход?\n"
          "[01.10 10:02] Иван: А сколько стоит вход?\n"
          "[01.10 10:03] Оператор: 50 тысяч")
    assert [c["text"] for c in reply_candidates(tr)] == ["А сколько стоит вход?"]



def test_stage2_phases(monkeypatch):
    """Продажник: схема и промпт с фазами, фазы в выгрузке; набивщик — без фаз."""
    from app.services import llm_analysis as L
    from app.services import qual_prompts as Q
    assert "ЭТАП ПРОДАЖНИКА" in Q.system_single(2) and "ЭТАП ПРОДАЖНИКА" not in Q.system_single(1)
    assert "phases" in Q.ANALYSIS_TOOL_STAGE2["input_schema"]["required"]
    assert "phases" not in Q.ANALYSIS_TOOL["input_schema"]["properties"]
    tr = "Переписка: Оператор ↔ Иван\n[01.10 10:00] Оператор: Привет\n[01.10 10:01] Иван: Привет, как дела?"
    seen = {}

    def fake(system, user, tool, max_tokens=4000):
        seen["tool"], seen["user"] = tool, user
        return {"scores": {k: 7 for k in ("emotion", "human", "reactions", "balance", "finale")},
                "continuation_chance": 6,
                "phases": {"reached": "3", "overall": "Доверие есть, возражения не разбиты", "items": [
                    {"phase": "f2", "status": "achieved", "summary": "Рассказал про ипотеку", "wins": ["«ипотека душит»"], "fails": []},
                    {"phase": "f3", "status": "failed", "summary": "Сомнение проигнорировано", "wins": [], "fails": ["«не ведись» без ответа"]},
                    {"phase": "f4", "status": "weird"}]}}
    monkeypatch.setattr(L, "_call_claude_structured", fake)
    md, d = L.analyze_single(tr, "Иван", 2)
    assert seen["tool"] is Q.ANALYSIS_TOOL_STAGE2 and "возражение Ф3" in seen["user"]
    assert d["phases"]["reached"] == 3 and d["phases"]["f4"]["status"] == "not_reached"
    assert "### Фазы продажника (дошли до Ф3 · застрял на Ф3)" in md and "Ф3 · возражения — провал" in md and "❌ «не ведись» без ответа" in md
    assert "Готовность клиента купить: 6/10" in md
    md1, d1 = L.analyze_single(tr, "Иван", 1)
    assert seen["tool"] is Q.ANALYSIS_TOOL and "После отказа — стоп" in seen["user"]


def test_group_prompt_by_stage(monkeypatch):
    from app.services import llm_analysis as L
    got = {}

    def fake(system, user, **k):
        got.setdefault("s", []).append(system)
        got.setdefault("u", []).append(user)
        got.setdefault("k", []).append(k)
        return "ok"

    monkeypatch.setattr(L, "_call_claude", fake)
    L.summarize_group([{"client_name": "A", "analysis_md": "x"}], 2)
    L.summarize_group([{"client_name": "A", "analysis_md": "x"}], 1)
    assert "Фазы продажника" in got["s"][0] and "(N диалогов)" in got["s"][0]
    assert "Фазы продажника" not in got["s"][1] and "остаться на связи" in got["s"][1]
    # Число переписок — в сообщении, системный промпт от размера группы не зависит и кэшируется
    assert got["u"][0].startswith("В группе 1 переписка.\n")
    assert all("{n}" not in s for s in got["s"]) and all(k.get("cache_system") for k in got["k"])
    L.summarize_group([{"client_name": c, "analysis_md": "x"} for c in "ABCDE"], 2)
    assert got["s"][2] == got["s"][0] and got["u"][2].startswith("В группе 5 переписок.\n")


def test_summary_system_prompt_is_cached(monkeypatch):
    """Сводка: system уходит блоком с cache_control, как у разборов; у прочих текстовых вызовов — строкой."""
    import copy, httpx, json
    from app.services import llm_analysis as L
    sent = []

    class Resp:
        status_code = 200
        headers = {}
        def __init__(self): self._b = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "сводка"}]}; self.text = json.dumps(self._b)
        def json(self): return self._b

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            sent.append(copy.deepcopy(json))
            return Resp()

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    L.summarize_group([{"client_name": "A", "analysis_md": "x"}, {"client_name": "B", "analysis_md": "y"}], 2)
    sysblock = sent[-1]["system"]
    assert isinstance(sysblock, list) and sysblock[0]["cache_control"] == {"type": "ephemeral"}
    assert sysblock[0]["text"] == L.SYSTEM_GROUP_STAGE2
    content = sent[-1]["messages"][0]["content"]
    assert content.startswith(L._DATA_FRAME) and "В группе 2 переписки." in content
    # Без cache_system системный промпт уходит строкой
    L._call_claude("системный промпт", "контекст", max_tokens=4000)
    assert isinstance(sent[-1]["system"], str)



def test_phase_reached_from_statuses():
    d = _normalize_recs({"scores": {}, "phases": {"reached": 3, "overall": "", "items": [
        {"phase": "f2", "status": "achieved"}, {"phase": "f3", "status": "partial"}, {"phase": "f4", "status": "failed"}]}})
    assert d["phases"]["reached"] == 4
    d = _normalize_recs({"scores": {}, "phases": "мусор"})
    assert "phases" not in d



def test_phases_robust():
    bad = {"scores": {}, "phases": {"reached": 9, "items": [{"phase": ["f2"]}, {"phase": "f3", "status": "achieved"}]}}
    d = _normalize_recs(bad)
    assert d["phases"]["reached"] == 3 and d["phases"]["f2"]["status"] == "not_reached"
    d = _normalize_recs({"scores": {}, "phases": {"reached": 4, "items": []}})
    assert d["phases"]["reached"] is None
    d = _normalize_recs({"scores": {}, "phases": '{"reached": 2, "items": [{"phase": "f2", "status": "partial"}]}'})
    assert d["phases"]["f2"]["status"] == "partial"


def test_stale_stage2_cache(monkeypatch):
    from app.services import ai_jobs
    store = {1: {"data": {"scores": {"emotion": 7}}, "md": "старый"},
             2: {"data": {"scores": {"emotion": 7}, "phases": {"reached": 2}}, "md": "новый"}}
    monkeypatch.setattr(ai_jobs, "get_llm_qualitative", lambda rid: store.get(rid))
    monkeypatch.setattr(ai_jobs, "qual_md_from_llm", lambda llm, name: llm["md"] if llm else "")
    assert ai_jobs._cached_md(1, "А", 2) == "" and ai_jobs._cached_md(2, "А", 2) == "новый"
    assert ai_jobs._cached_md(1, "А", 1) == "старый"


def test_phase_stuck_and_consistency_rules(monkeypatch):
    from app.services import llm_analysis as L
    from app.services import qual_prompts as Q
    ph = lambda *st: {"scores": {}, "phases": {"reached": 4, "overall": "", "items": [
        {"phase": k, "status": s} for k, s in zip(("f2", "f3", "f4"), st)]}}
    assert _normalize_recs(ph("achieved", "partial", "failed"))["phases"]["stuck"] == 4
    assert _normalize_recs(ph("partial", "achieved", "achieved"))["phases"]["stuck"] is None
    assert _normalize_recs(ph("achieved", "achieved", "achieved"))["phases"]["stuck"] is None
    assert _normalize_recs(ph("achieved", "not_reached", "not_reached"))["phases"]["stuck"] is None
    assert _normalize_recs(ph("failed", "not_reached", "not_reached"))["phases"]["stuck"] == 2
    # Ф4 partial — «в процессе», не застревание
    p4 = _normalize_recs(ph("achieved", "achieved", "partial"))["phases"]
    assert p4["stuck"] is None and p4["in_progress"] is True
    assert "Ф4 в процессе" in L.format_qual_md({"scores": {}, "phases": p4}, "x")
    assert _normalize_recs(ph("achieved", "partial", "not_reached"))["phases"]["stuck"] == 3
    s2 = Q.system_single(2)
    assert "ТОЛЬКО если цель фазы выполнена целиком" in s2 and "Одно поведение — одна оценка" in s2
    assert "«Застрял на ФN»" in s2 and "Если возражение без довода по сути названо в fails" in s2 and "Пересказ — не карточка" in s2
    assert "ТОЛЬКО если цель фазы" not in Q.system_single(1)
    assert "приёмы не советуют уходить" in Q.SYSTEM_GROUP_STAGE2 and "застрял на ФN" in Q.SYSTEM_GROUP_STAGE2
    seen = {}
    monkeypatch.setattr(L, "_call_claude_structured", lambda s, u, t, max_tokens=0: seen.setdefault("u", u) and {"scores": {}})
    L.analyze_single("Переписка\n[01.10 10:00] Оператор: Привет\n[01.10 10:01] Иван: Привет", "Иван", 2)
    assert "неснятое возражение — карточка" in seen["u"]
    seen.clear()
    L.analyze_single("Переписка\n[01.10 10:00] Оператор: Привет\n[01.10 10:01] Иван: Привет", "Иван", 1)
    assert "неснятое возражение" not in seen["u"]
    assert "не дал довода по сути" in Q.ANALYSIS_TOOL_STAGE2["input_schema"]["properties"]["missed_signals"]["description"]
    assert "ни слова по ней" in Q.ANALYSIS_TOOL["input_schema"]["properties"]["missed_signals"]["description"]
    # Карточка-возражение не режется фильтром «требует вопрос»
    card = {"quote": "Пока с деньгами решу вопрос", "operator_reply": "Понял", "note": "вместо довода встречный вопрос, возражение не снято",
            "suggested": "Понимаю, деньги не лишние. Я и сам начинал с малого, проверял на графиках"}
    assert len(_normalize_recs({"scores": {}, "missed_signals": [card]})["missed_signals"]) == 1



def test_phase_header_without_stuck():
    from app.services.llm_analysis import format_qual_md
    d = _normalize_recs({"scores": {}, "phases": {"reached": 3, "overall": "", "items": [
        {"phase": "f2", "status": "partial"}, {"phase": "f3", "status": "achieved"}, {"phase": "f4", "status": "not_reached"}]}})
    md = format_qual_md(d, "x")
    assert "### Фазы продажника (дошли до Ф3)" in md and "застрял" not in md


def test_achieved_phase_with_contradicting_fail_becomes_partial():
    from app.services.llm_analysis import _norm_phases

    def st(k, fails):
        d = {"phases": {"items": [{"phase": k, "status": "achieved", "fails": fails}]}}
        _norm_phases(d)
        return d["phases"][k]["status"]

    assert st("f3", ["Сомнение «я бы за такую сумму ничего делать не стал» осталось без прямого довода"]) == "partial"
    assert st("f2", ["Боли и планы собеседника так и не прозвучали"]) == "partial"
    assert st("f4", ["Собеседник про себя не спрашивает, ограничивается «Жесть»"]) == "partial"
    # мелкий недочёт, цели фазы не противоречит
    assert st("f3", ["Оператор сам засомневался вслух"]) == "achieved"
    assert st("f4", ["Оператор предложил подождать второй инсайд, но Данил уже сам рвётся"]) == "achieved"
    assert st("f2", ["Вопросы идут цепочкой"]) == "achieved"


# --- Сообщения без текста (голосовое, фото, стикер) в транскрипте для ИИ ---

def _msg(author, text, fwd=None):
    from datetime import datetime
    from types import SimpleNamespace
    return SimpleNamespace(author=author, dt=datetime(2026, 10, 25, 15, 0), text=text,
                           is_forward=bool(fwd), forwarded_from=fwd)


def test_empty_messages_marked_and_collapsed():
    from types import SimpleNamespace
    from app.services.llm_analysis import build_transcript
    t = build_transcript(SimpleNamespace(client_name="Саня", messages=[
        _msg("client", ""), _msg("client", ""), _msg("operator", "Ок"),
        _msg("client", " "), _msg("operator", "", fwd="Марк"), _msg("operator", ""),
    ]))
    lines = t.splitlines()[2:]
    assert lines == [
        "[25.10 15:00] Саня: [вложение без текста ×2]",
        "[25.10 15:00] Оператор: Ок",
        "[25.10 15:00] Саня: [вложение без текста]",
        "[25.10 15:00] Оператор (переслал(а) от «Марк»): [вложение без текста]",
        "[25.10 15:00] Оператор: [вложение без текста]",
    ]


def test_has_messages_ignores_marks_only():
    from app.services.llm_analysis import has_messages
    assert not has_messages("Переписка\n\n[25.10 15:00] Саня: [вложение без текста ×3]")
    assert has_messages("[25.10 15:00] Саня: [вложение без текста]\n[25.10 15:01] Оператор: привет")


def test_marks_not_searchable_and_not_quotable():
    from app.services.chat_search import search_chats
    from app.services.group_view import drop_unverified_examples
    tr = "[25.10 15:00] Саня: [вложение без текста]\n[25.10 15:01] Оператор: скинь фото"
    res = search_chats([{"analysis_id": 1, "transcript": tr, "client_name": "Саня"}], "текста")
    assert res["total"] == 0
    md = "Пример (Саня): собеседник: «[вложение без текста]» → оператор: «скинь фото» → лучше: «ок»"
    _, dropped = drop_unverified_examples(md, [tr])
    assert dropped == 1


def test_stage1_skip_mark_not_spent_on_empty():
    from src.stage_slice import annotate_stage1
    from src.empty_mark import empty_mark
    tr = ("[1.1 10:00] Оператор: Чем занимаешься по жизни?\n"
          f"[1.1 10:01] Саня: {empty_mark()}\n[1.1 10:02] Саня: я водитель")
    out = annotate_stage1(tr)
    assert empty_mark() + "  [[" not in out
    assert "я водитель  [[НЕ УЧИТЫВАТЬ В ОЦЕНКЕ]]" in out   # пометка досталась настоящему ответу


def test_contact_stay_is_minimum_not_strength():
    """Согласие остаться на связи, обмен и «давай в друзья» — обязательные условия
    скрипта, не сила: правило есть в вердикте группы обоих этапов и в калибровке
    шкалы набивщика (1.1)."""
    from app.services.qual_prompts import SYSTEM_SINGLE_STAGE1, SYSTEM_GROUP_STAGE2
    assert "обязательные\nусловия скрипта, а не результат" in SYSTEM_GROUP
    assert "«добавили в друзья», «договорились обменяться»" in SYSTEM_GROUP
    assert "«Согласился общаться», «не оборвал разговор» — не плюс" in SYSTEM_GROUP_STAGE2
    assert "обязательные\n  условия скрипта, а не сильное место и не повод для 8+" in SYSTEM_SINGLE_STAGE1