"""Где это было: переписки у пунктов сводки (point_refs) и примеры в «Внимании» (attention)."""
from app.services.attention import add_examples, attention_items
from app.services.group_view import parse_group_md
from app.services.point_refs import chats_in_text, group_refs


def _c(*names):
    return [{"id": i, "name": n} for i, n in enumerate(names, 1)]


def _names(text, chats, texts=None):
    return [x["name"] for x in chats_in_text(text, chats, texts)]


def test_names_in_any_case():
    ch = _c("Константин Еньшин", "Саня Омнислэш", "Артём Лихобабин", "Григорий Морозов", "Павел Колыванов", "Игорь Белый", "Юра Черных")
    assert _names("Константину не ответил. Сане ответил шуткой.", ch) == ["Константин Еньшин", "Саня Омнислэш"]
    assert _names("У Артема короткие ответы, Григорию без довода, у Павла хорошо", ch) == \
        ["Артём Лихобабин", "Григорий Морозов", "Павел Колыванов"]
    assert _names("У Игоря Белого подряд вопросы, Юре не ответил", ch) == ["Игорь Белый", "Юра Черных"]
    assert _names("Собеседники согласились, оператор не давит", ch) == []


def test_ambiguous_name_is_not_linked_but_surname_resolves():
    ch = _c("Дмитрий Буров", "Дмитрий Трофимов")
    assert _names("Дмитрию оператор не ответил", ch) == []
    assert _names("У Дмитрия Бурова ответы короче", ch) == ["Дмитрий Буров"]


def test_name_inside_quote_is_ignored():
    assert _names("Оператор пишет: «доверие Максу большое у меня»", _c("Макс Урсул")) == []


def test_quote_finds_chat_when_no_names():
    ch = _c("Анна", "Борис")
    texts = lambda: {1: "[01.11 10:00] Анна: меня не берут, так как я не слышу", 2: "[01.11 10:00] Борис: привет"}
    assert _names("Осталось без ответа: «меня не берут так как я не слышу»", ch, texts) == ["Анна"]
    assert _names("Ответ «да ладно» короткий", ch, texts) == []        # два слова — не доказательство


def test_texts_are_not_loaded_without_long_quote():
    def boom():
        raise AssertionError("не нужно")
    assert _names("Анне «меня не берут так» без ответа", _c("Анна"), boom) == ["Анна"]


def test_common_words_are_not_names():
    ch = _c("Тоня К", "Тёма В", "Ника О", "Люда П", "Надя Р", "Тая С", "Мира Т", "Олег Живой", "Вера У", "VK_Александр_Клиновицкий")
    for t in ("Тон ровный, без давления", "Тем не менее собеседник ушёл", "Темы денег обходит", "Никому не ответил",
              "Никого не дожал", "Люди открываются", "Людей много", "Над возражениями работать", "Та же ошибка",
              "Мир не меняется", "Живой тон", "Вера в результат", "Проверка даты в VK"):
        assert _names(t, ch) == [], t
    assert _names("Тоне не ответил, Люде тоже, Вере У помог", ch)[:2] == ["Тоня К", "Люда П"]
    assert _names("Клиновицкому без довода", ch) == ["VK_Александр_Клиновицкий"]


def test_similar_names_do_not_mix():
    ch = _c("Макс Урсул", "Максим Котов")
    assert _names("Максим открылся, Максу не ответил", ch) == ["Максим Котов", "Макс Урсул"]
    assert _names("Максим открылся", _c("Макс Урсул")) == []
    assert _names("Андреев открылся", _c("Андрей К")) == []
    assert _names("Александр отказался", _c("Александра Белова")) == []


def test_foreign_surname_blocks_link():
    assert _names("Дмитрий Трофимов отказался", _c("Дмитрий Буров", "Dmitry Trofimov")) == []
    assert _names("У Анны Петровой нет довода", _c("Анна Сидорова", "Анна Котова", "Иван Петров")) == []
    assert _names("**Анна** Белова открылась", _c("Анна Белова", "Анна Котова")) == ["Анна Белова"]


def test_quote_rules():
    ch = _c("Дмитрий Буров", "Дмитрий Трофимов", "Олег", "Nikita Irk")
    t = {1: "привет", 2: "ну я так не думаю вообще", 3: "нет", 4: "свободных денег нет 50 к не мало"}
    assert _names("Дмитрию на «я так не думаю» не ответил", ch, lambda: t) == ["Дмитрий Трофимов"]
    assert _names("Дмитрию на «я так не думаю» не ответил", ch, lambda: {3: "я так не думаю"}) == []
    # имя в базе латиницей: переписку находит длинная цитата
    assert _names("У Никиты на «свободных денег нет, 50 к не мало» формально, Олегу помог", ch, lambda: t) == ["Олег", "Nikita Irk"]
    # фраза у нескольких — это не «где»
    assert _names("Говорит «ты ж не против на связи оставаться»", ch, lambda: {i: "ты ж не против на связи оставаться" for i in (1, 2)}) == []


def test_initial_after_name():
    ch = _c("Магомед Д", "Alexiy Cherkasov")
    assert _names("У Магомеда Д вопрос в лоб, у Alexiy Ф3 пройдена", ch) == ["Магомед Д", "Alexiy Cherkasov"]


def test_nested_and_plain_quotes_hide_names():
    ch = _c("Макс Урсул")
    assert _names('Оператор: "Макс, привет"', ch) == []
    assert _names("«Она сказала «да» и Макс ушёл» без ответа", ch) == []


def test_group_refs_by_point_text():
    md = ("**Общий уровень группы: 7 / 10**\n\n### Общий вердикт по группе\nИтог.\n\n"
          "- Получается: Анна открылась.\n- Мешает: Борису не ответил.\n\n**Главный резерв роста:** отвечать.\n")
    p = parse_group_md(md)
    r = group_refs(p, _c("Анна К", "Борис В"))
    assert [x["name"] for x in r[p["pros"][0]]] == ["Анна К"] and [x["name"] for x in r[p["cons"][0]]] == ["Борис В"]


def _iss(kind, reason=""):
    return {"kind": kind, "phase": "f2", "title": "т", "reason": reason, "weight": 1}


def test_attention_example_by_kind_without_repeats():
    d = {"missed_signals": [{"quote": "зачем ему помогать", "operator_reply": "ты в плюсе?"}],
         "recommendations": [{"original": "Ты либо рискуешь, либо нет"}]}
    iss = [_iss("chance", "без цитаты"), _iss("overall", "без цитаты")]
    add_examples(iss, d)
    assert iss[0]["example"] == [{"who": "client", "text": "зачем ему помогать"}, {"who": "seller", "text": "ты в плюсе?"}]
    assert iss[1]["example"][0] == {"who": "seller", "text": "Ты либо рискуешь, либо нет"}
    iss = [_iss("chance"), _iss("overall")]
    add_examples(iss, {"recommendations": [{"original": "один пример"}]})
    assert "example" in iss[0] and "example" not in iss[1]


def test_attention_quoted_reason_and_odd_data():
    iss = [_iss("phase", "«уже есть цитата»")]
    add_examples(iss, {"missed_signals": [{"quote": "х"}]})
    assert "example" not in iss[0]
    iss = [_iss("chance")]
    add_examples(iss, {"missed_signals": ["строка", {"quote": None}], "phases": [], "weaknesses": [1, None], "recommendations": None})
    assert "example" not in iss[0]


def test_attention_items_use_cleaned_data_for_examples():
    import json
    d = {"overall": 3, "overall_note": "слабо", "recommendations": [{"original": "спорная фраза"}]}
    row = {"id": 7, "stage": 1, "llm_qualitative_json": json.dumps({"md": "x", "data": d})}
    assert attention_items([row])[0]["issues"][0]["example"][0]["text"] == "спорная фраза"
    assert "example" not in attention_items([row], clean=lambda aid, x: {})[0]["issues"][0]


def test_attention_phase_example_only_from_same_phase():
    d = {"missed_signals": [{"quote": "а сколько стоит вход?"}],
         "phases": {"f2": {"fails": ["Не спросил о целях", "Клиент: «зачем мне это»"]}, "f3": {"fails": ["«развод»"]}}}
    iss = [_iss("phase", "Не спросил о целях")]
    add_examples(iss, d)
    assert iss[0]["example"] == [{"who": "", "text": "Клиент: «зачем мне это»"}]


def test_attention_survives_broken_analysis():
    import json
    bad = {"overall": 3, "weaknesses": 5, "missed_signals": 3, "recommendations": True, "phases": {"f3": {"fails": "сказал «да»"}}}
    row = {"id": 1, "stage": 1, "llm_qualitative_json": json.dumps({"md": "x", "data": bad})}
    assert "example" not in attention_items([row])[0]["issues"][0]

    def boom(aid, x):
        raise AttributeError("битый разбор")
    assert len(attention_items([row], clean=boom)) == 1
