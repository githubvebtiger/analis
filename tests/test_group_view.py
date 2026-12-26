"""Разбор Markdown-сводки группы на части для страницы отчёта."""
from app.services.group_view import parse_group_md, funnel

MD = """## Сводка по группе (2 диалогов)

**Общий уровень группы: 7.5 / 10.** Контакт тёплый.

### Фазы продажника

**Ф2 (потребности): дошли 2 из 2.**
- Получается: истории о себе.
- Проваливается: деньги не звучат.

### Сильные стороны группы
- без давления
- проверка фактами

### Слабые стороны / точки роста
- возражения без довода

### Общий вердикт по группе
Доверие строит хорошо. Застревает на Ф4. Причины две:
- скепсис не снят;
- интереса нет.

Практический вывод: отвечать фактом.

**Приём 1. На «развод» — факт.** Коротко.
Пример (Cat Black): собеседник: «это развод» → оператор: «а в чём развод?» → лучше: «Может и развод) но графики сошлись»

2. **Предоплата — признать и проверить.**
Пример (Вилли): собеседник: «деньги вперёд — херня» → оператор: «согласен» → лучше: «Да, меня тоже напрягает»
"""


def test_parse_group_md_parts():
    g = parse_group_md(MD)
    assert g["level"] == 7.5 and g["intro"] == "Контакт тёплый."
    assert g["strengths"] == ["без давления", "проверка фактами"]
    assert g["weaknesses"] == ["возражения без довода"]
    assert g["phase_notes"]["f2"] == {"ok": "Истории о себе.", "bad": "Деньги не звучат."}
    # Список причин остаётся в вердикте, а не превращается в приёмы
    assert g["verdict_lead"] == "Доверие строит хорошо."
    assert "скепсис не снят" in g["verdict_rest"] and "Практический вывод" in g["verdict_rest"]
    assert "\n\n- скепсис" in g["verdict_rest"]
    assert [t["title"] for t in g["tips"]] == ["На «развод» — факт.", "Предоплата — признать и проверить."]
    ex = g["tips"][0]["example"]
    assert ex == {"who": "Cat Black", "client": "это развод", "was": "а в чём развод?",
                  "better": "Может и развод) но графики сошлись", "how": "", "op_first": False}


def test_parse_group_md_without_tips_and_empty():
    g = parse_group_md("### Общий вердикт по группе\n1. **Делать так**: пояснение\n2. **И так**")
    assert g["tips"] == [] and "Делать так" in g["verdict"]
    assert parse_group_md("")["level"] is None


def test_funnel_counts():
    rs = [{"ai_data": {"phases": {"f2": {"status": "achieved"}, "f3": {"status": "partial"}, "f4": {"status": "not_reached"}}}},
          {"ai_data": {"phases": {"f2": {"status": "achieved"}, "f3": {"status": "achieved"}, "f4": {"status": "failed"}}}}]
    f = {x["key"]: x for x in funnel(rs)}
    assert (f["f2"]["achieved"], f["f2"]["reached"]) == (2, 2)
    assert (f["f3"]["achieved"], f["f3"]["partial"]) == (1, 1)
    assert (f["f4"]["reached"], f["f4"]["failed"]) == (1, 1)


def test_parse_group_md_messy_formats():
    md = """**Общий уровень группы: 6 / 10** — ровно.
### Таблица оценок
| a | b |

### Фазы продажника
- **Ф3 (возражения)**
- **Получается:** проверка.

### Общий вердикт по группе
Всё ок, т. е. норм. Дальше так.
Практический вывод — 2 приёма:

1. **Признать опасение.**
Пояснение к приёму.
Пример (Иван): **собеседник:** «а «точно» не развод?» → **оператор:** «ну» → **лучше:** «Сам проверял»
"""
    g = parse_group_md(md)
    assert g["intro"] == "Ровно." and g["level"] == 6.0
    assert g["phase_notes"]["f3"]["ok"] == "Проверка."
    assert g["verdict_lead"] == "Всё ок, т. е. норм." and "приём" not in g["verdict_rest"]
    t = g["tips"][0]
    assert t["title"] == "Признать опасение." and t["desc"] == "Пояснение к приёму."
    assert t["example"]["client"] == "а «точно» не развод?" and t["example"]["better"] == "Сам проверял"


def test_parse_group_md_tips_by_phase():
    md = """### Общий вердикт по группе
Доверие есть. Застревает на Ф3.

Главное — Ф3.

**Ф3**
1. **Довод вместо вопроса.** Коротко.
Пример (Иван): собеседник: «развод» → оператор: «почему?» → лучше: «графики сошлись»

**Ф2**
1. **Свой рассказ, потом вопрос.**
Пример (Олег): собеседник: «работаю» → оператор: «ок» → лучше: «я тоже на складе начинал) а ты где?»
2. **Второй.**
Пример (Олег): собеседник: «да» → оператор: «ну»
"""
    g = parse_group_md(md)
    assert g["main_phase"] == "f3"
    assert [(t["phase"], t["title"]) for t in g["tips"]] == [
        ("f3", "Довод вместо вопроса."), ("f2", "Свой рассказ, потом вопрос."), ("f2", "Второй.")]
    assert g["verdict_rest"] == "Застревает на Ф3." and g["tips"][2]["example"]["better"] == ""


def test_parse_group_md_phase_heading_variants():
    tip = "1. **Довод.** Коротко.\nПример (Иван): собеседник: «развод» → оператор: «почему?» → лучше: «графики сошлись»\n"
    for head in ("**Ф3** — возражения", "**Ф3.** Возражения", "- **Ф3**", "### Ф3", "### **Ф3 · возражения**"):
        md = "### Общий вердикт по группе\nВсё ок.\n\nГлавное — **Ф3**.\n\n" + head + "\n" + tip + "\n### Что-то ещё\nx"
        g = parse_group_md(md)
        assert [(t["phase"], t["title"]) for t in g["tips"]] == [("f3", "Довод.")], head
        assert g["main_phase"] == "f3" and "Главное" not in g["verdict"], head
    # Приём без примера не пропадает; длинная строка «Главное — …» остаётся в вердикте
    md = ("### Общий вердикт по группе\nГлавное — Ф3: там застревают трое из шести, это мешает всему остальному.\n\n"
          "**Ф3**\n" + tip + "\n2. **Без примера.** Пояснение.\n")
    g = parse_group_md(md)
    assert [t["title"] for t in g["tips"]] == ["Довод.", "Без примера."] and g["tips"][1]["phase"] == "f3"
    assert g["main_phase"] == "f3" and "застревают трое" in g["verdict"]


def test_parse_group_md_review_cases():
    tip = "1. **Довод.** Коротко.\nПример (Иван): собеседник: «развод» → оператор: «почему?» → лучше: «графики сошлись»\n"
    # Короткий пункт вердикта с «Ф3 —» — не подзаголовок; нумерованные причины — не карточки
    md = ("### Общий вердикт по группе\nГлавный вывод.\n- Ф3 — главный тормоз.\n- Ф4 в процессе у троих.\n- Про деньги.\n\n"
          "Главное — Ф3.\n1. Причина раз.\n\n**Ф3**\n" + tip + "\n2. **Без примера.**\nПояснение на второй строке.\n")
    g = parse_group_md(md)
    assert "Про деньги" in g["verdict_rest"] and "Ф4 в процессе" in g["verdict_rest"]
    assert [(t["phase"], t["title"], t["desc"]) for t in g["tips"]] == [
        ("f3", "Довод.", "Коротко."), ("f3", "Без примера.", "Пояснение на второй строке.")]
    # Два приёма без пустой строки — оба карточками
    g = parse_group_md("### Общий вердикт по группе\nВывод.\n\n**Ф2**\n1. **A.** a\n2. **B.** b\n"
                       "Пример (И): собеседник: «x» → оператор: «y»\n")
    assert sorted(t["title"] for t in g["tips"]) == ["A.", "B."]
    # «Не получилось» — тоже провал фазы
    g = parse_group_md("### Фазы продажника\n**Ф4 (желание)**\n- Получилось: интерес.\n- Не получилось: деньги.\n")
    assert g["phase_notes"]["f4"] == {"ok": "Интерес.", "bad": "Деньги."}


def test_phase_tags_only_in_text():
    from app.web import _phase_tags
    assert _phase_tags('<a href="https://e.com/Ф3">про Ф3</a>') == '<a href="https://e.com/Ф3">про <span class="ph-tag">Ф3</span></a>'


def test_verdict_parts_and_stage1_tips():
    md = """**Общий уровень группы: 6.5 / 10** — ровная работа.

### Общий вердикт по группе
Группа стабильно доводит до согласия остаться на связи.
- **Получается:** тон и легенда живые.
- Мешает: на конкретные факты собеседника отклика нет.
**Главный резерв роста:** одной фразой откликаться на факт собеседника.

1. **Цеплять деталь.** Назвать факт в первой фразе.
2. **Короче на молчание.** Один лёгкий вопрос.
Пример (Иван): собеседник: «ипотека душит» → оператор: «а я вот» → лучше: «Ипотека — это да»
"""
    g = parse_group_md(md)
    assert g["intro"] == "Ровная работа."
    assert g["verdict_lead"] == "Группа стабильно доводит до согласия остаться на связи."
    assert g["pros"] == ["Тон и легенда живые."]
    assert g["cons"] == ["На конкретные факты собеседника отклика нет."]
    assert g["reserve"] == "Одной фразой откликаться на факт собеседника."
    assert g["verdict_rest"] == "" and g["reasons"] == []
    assert [t["title"] for t in g["tips"]] == ["Цеплять деталь.", "Короче на молчание."]
    assert g["tips"][1]["example"]["better"] == "Ипотека — это да"


def test_verdict_parts_old_format_untouched():
    g = parse_group_md("### Общий вердикт по группе\nВсё ровно. Резерв — реакции.\n- пункт один\n")
    assert g["pros"] == [] and g["reserve"] == "" and "пункт один" in g["verdict_rest"]


def test_verdict_parts_labels_edge_cases():
    from app.services.group_view import _verdict_parts
    p = _verdict_parts("- Мешает в основном Ф3: уходит в схему.\n- Слабое место — Ф2: нет вопросов.\n"
                       "- Получается: тон тёплый,\nоператор шутит.\nГлавный резерв роста — отклик.")
    assert p["reasons"] == ["Мешает в основном Ф3: уходит в схему."]
    assert p["cons"] == ["Ф2: нет вопросов."] and p["pros"] == ["Тон тёплый, оператор шутит."]
    assert p["reserve"] == "Отклик." and p["rest"] == ""
    p = _verdict_parts("- Получается:\n  - тёплый тон\n- Мешает:\n  - нет вопросов\n")
    assert p["pros"] == ["Тёплый тон"] and p["cons"] == ["Нет вопросов"] and p["reasons"] == []


def test_stage2_new_format_with_main_phase():
    md = """### Общий вердикт по группе
Доверие есть, Ф3 тормозит.
- Получается: проверка фактами.
- Мешает: скепсис без довода.
Главный резерв роста: довод по сути.

Главное — Ф3.

**Ф3**
1. **Признать риск.** Потом довод.
Пример (Xren): собеседник: «обвалят» → оператор: «ордера» → лучше: «Да, риск есть»
"""
    g = parse_group_md(md)
    assert g["main_phase"] == "f3" and g["reserve"] == "Довод по сути."
    assert g["tips"][0]["phase"] == "f3" and g["tips"][0]["title"] == "Признать риск."
    assert g["verdict_rest"] == "" and g["pros"] == ["Проверка фактами."]


def test_quote_highlight_and_escaping():
    from app.web import _phase_tags, templates
    ai_text = templates.env.filters["ai_text"]
    assert str(ai_text('<script>«x»</script>')) == '&lt;script&gt;<span class="cq">«x»</span>&lt;/script&gt;'
    html = '<a href="/x?q=«a»" title="«t»">см. «b» и Ф3</a>'
    out = _phase_tags(html)
    assert 'href="/x?q=«a»" title="«t»"' in out and '<span class="cq">«b»</span>' in out and 'ph-tag' in out
    assert _phase_tags("«а «б» в»").count('class="cq"') == 1


def test_better_diff_marks_added_words():
    from app.web import _better_diff
    out = str(_better_diff("Жаль, держись. Да это финальная цель, позже скину заявку",
                           "Да это финальная цель, позже скину заявку"))
    assert out.startswith('<mark class="dif">Жаль, держись. </mark><span class="same">Да ')
    # Не копия ответа (режим «с нуля») — без подсветки, экранировано
    assert str(_better_diff("<b>совсем</b> новое", "старое")) == "&lt;b&gt;совсем&lt;/b&gt; новое"
    assert str(_better_diff("то же самое тут слово в слово", "то же самое тут слово в слово")) == "то же самое тут слово в слово"


def test_phase_notes_paragraph_and_synonyms():
    from app.services.group_view import _phase_notes
    n = _phase_notes("**Ф2 (доверие).** Дошли все 6. Бытовой контакт получается. Проваливается раскрытие целей.\n"
                     "**Ф3 (возражения):** дошли 5.\n- Получается: графики.\n- Недоработка: «развод» остался.")
    assert n["f2"] == {"ok": "Бытовой контакт получается.", "bad": "Раскрытие целей."}
    assert n["f3"] == {"ok": "Графики.", "bad": "«развод» остался."}


def test_phase_notes_paragraph_variants():
    from app.services.group_view import _phase_notes
    assert _phase_notes("**Ф2.** Бытовой контакт получается. Проваливается X.")["f2"] == {"ok": "Бытовой контакт получается.", "bad": "X."}
    assert _phase_notes("**Ф3.** Дошли 4. Получается: снимать сомнения. Мешает спешка.")["f3"] == {"ok": "Снимать сомнения.", "bad": "Спешка."}
    n = _phase_notes("**Ф4**\n- Проваливается: X.\n- Мешает: Y.")
    assert n["f4"]["bad"] == "X. Y."


def test_better_diff_not_edit_when_only_common_words():
    from app.web import _better_diff
    assert "<mark" not in str(_better_diff("Я понимаю, что вы не уверены и это нормально", "Да, я думаю что вы не правы, и это так"))


def test_group_history_excludes_current_after_failed_regen(tmp_path, monkeypatch):
    from app import db
    from app.services import report_view
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "h.db"), raising=False)
    monkeypatch.setenv("ANALIS_DB_PATH", str(tmp_path / "h.db"))
    db.init_db()
    db.save_group_summary(1, 2, "u1", "**Общий уровень группы: 6.0 / 10.** А.", "m", 3)
    db.save_group_summary(1, 2, "u1", "**Общий уровень группы: 7.0 / 10.** Б.", "m", 4)
    db.save_group_status(1, 2, "u1", "running")
    db.save_group_status(1, 2, "u1", "error", "сбой")
    cur = db.get_group_summary(1, 2, "u1")
    hist = report_view._history_view(1, 2, "u1", cur)
    assert [h["level"] for h in hist] == [6.0] and hist[0]["n"] == 3 and not hist[0]["same_n"]


def test_stage1_criteria_and_top():
    md = """### Топ диалогов группы
1. **Максим Краснощеков (7.8)** — тёплая реакция.
2. **Никита (7.6)** — живой юмор.

### Разбор по ключевым моментам группы

**Тип личности.** Смешанная группа.

**Эмоциональность.** Ровный тон.

**Финалы.** Мягкие.
"""
    g = parse_group_md(md)
    assert g["top_why"] == {"Максим Краснощеков": "тёплая реакция.", "Никита": "живой юмор."}
    assert [(c["key"], c["text"]) for c in g["criteria"]] == [("emotion", "Ровный тон."), ("finale", "Мягкие.")]


def test_group_ctx_stage1_top_types_and_criteria():
    from app.services.report_view import _group_ctx
    res = [{"ai_state": "done", "client_name": n, "ai_data": {"overall": o, "continuation_chance": c, "client_type": t,
                                                             "overall_note": "итог " + n, "scores": {"emotion": e}}}
           for n, o, c, t, e in [("Максим Краснощеков", 7.8, 7, "Контактный", 8), ("Иван", 6.0, 5, "Закрытый", 6),
                                 ("Пётр", 7.0, 6, "Контактный", 7), ("Олег", 5.0, 4, "Закрытый", 5)]]
    gv = _group_ctx(res, 1, "### Топ диалогов группы\n1. **Максим (7.8)** — тёплая реакция.\n")
    assert [t["name"] for t in gv["top"]] == ["Максим Краснощеков", "Пётр", "Иван"]
    assert gv["top"][0]["why"] == "тёплая реакция." and gv["top"][1]["why"] == "итог Пётр"
    assert gv["types"][0] == {"type": "Контактный", "n": 2, "overall": 7.4, "chance": 6.5}
    assert gv["crit_avg"]["emotion"] == 6.5 and gv["crit_avg"]["balance"] is None
    assert _group_ctx(res[:3], 1, "")["top"] == []  # из 3 диалогов «лучшие» не выделяем


def test_criteria_as_bullets_without_blank_lines():
    g = parse_group_md("### Разбор по ключевым моментам группы\n- **Переход к личности.** Легенда.\n"
                       "- **Эмоциональность.** Ровно,\nбез пиков.\n- **Баланс.** Норма.\n")
    assert [(c["key"], c["text"]) for c in g["criteria"]] == [
        ("human", "Легенда."), ("emotion", "Ровно,\nбез пиков."), ("balance", "Норма.")]


def test_criteria_operator_personality_and_top_formats():
    g = parse_group_md("### Разбор по ключевым моментам группы\n- **Тип личности.** Смешанные.\n"
                       "- **Личность оператора.** Легенда.\n\n### Топ диалогов группы\n"
                       "1. **Макс Данилин (7.2).** — ровно.\n2. **Никита Туболец (7.6, шанс 8/10)** — юмор.\n")
    assert [(c["key"], c["text"]) for c in g["criteria"]] == [("human", "Легенда.")]
    assert set(g["top_why"]) == {"Макс Данилин", "Никита Туболец"}


def test_report_keep_and_slips_without_rewrites():
    from app.web import templates
    tpl = templates.env.get_template("_ai_report.html")
    d = {"overall_note": "Итог.", "verdict": "Вердикт.", "keep_phrases": [{"quote": "хорошо сказал", "why": "живо"}],
         "legend_slips": [{"quote": "я менеджер", "note": "не та легенда"}], "recommendations": [], "scores": {}}
    html = tpl.render(r={"ai_data": d})
    assert html.count("Удачные фразы") == 1 and html.count("Ошибки в легенде") == 1 and "Вердикт." in html
    d["recommendations"] = [{"kind": "rewrite", "original": f"фраза {i}", "suggested": f"лучше {i}"} for i in range(3)]
    html = tpl.render(r={"ai_data": d})
    assert html.count("Удачные фразы") == 1 and html.count("Ошибки в легенде") == 1 and html.count("Оператор написал") == 3
    d["phases"] = {"f2": {"status": "achieved"}, "f3": {"status": "partial"}, "f4": {"status": "not_reached"}, "reached": 3}
    d["strengths"], d["weaknesses"] = ["тон"], ["простыни"]
    html = tpl.render(r={"ai_data": d})
    assert "Манера общения" in html and "тон" in html and "простыни" in html


def test_join_broken_quotes():
    from app.services.llm_analysis import _join_broken_quotes
    assert _join_broken_quotes(["Проверка: «да»", "Довод: «нельзя", "не успеть»", ""]) == [
        "Проверка: «да»", "Довод: «нельзя, не успеть»"]
    assert _join_broken_quotes(["Довод: «нельзя", "не успеть"]) == ["Довод: «нельзя, не успеть»"]


def test_drop_unverified_examples():
    from app.services.group_view import drop_unverified_examples
    tr = ["[08.10 16:04] Вася: Я 2 года назад все что было в нефтяные закинул\n[08.10 16:05] Вася: Пожалел уже немного\n"
          "[08.10 16:10] Оператор: Ну бывает, рынок такой\n[08.10 16:11] Оператор: женат?"]
    md = ("1. **Совет.** Пояснение.\n"
          "Пример (Вася): собеседник: «Я 2 года назад все что было в нефтяные закинул. Пожалел уже немного» → оператор: «Ну бывает…» → лучше: «Жаль»\n"
          "2. **Ещё.** Пояснение.\n"
          "Пример (Вася): собеседник: «Пожалел уже немного» → оператор: ушёл в тему заработка → лучше: «Да»\n"
          "Пример (Вася): собеседник: «закинул» → оператор: «женат?» (сразу после рассказа) → лучше: «Ок»")
    out, n = drop_unverified_examples(md, tr)
    assert n == 1 and "ушёл в тему" not in out and "нефтяные" in out and "женат?" in out and "**Ещё.**" in out


def test_no_dash_in_chat_phrases():
    from app.services.llm_analysis import _no_dash
    from app.services.group_view import no_dash_in_better
    assert _no_dash("Риск — это серьёзно, кто-то не выдержит - вот так") == "Риск, это серьёзно, кто-то не выдержит, вот так"
    assert _no_dash("— Да, согласен — .") == "Да, согласен."
    md = "Пример (Ия): собеседник: «а — б» → оператор: «в» → лучше: «Да — жёстко»"
    assert no_dash_in_better(md) == "Пример (Ия): собеседник: «а — б» → оператор: «в» → лучше: «Да, жёстко»"


def test_report_stage1_strengths_columns():
    from app.web import templates
    tpl = templates.env.get_template("_ai_report.html")
    html = tpl.render(r={"ai_data": {"scores": {}, "strengths": ["тепло"], "weaknesses": None}})
    assert "Сильные и слабые стороны" in html and "Манера общения" not in html
    assert "rp-win" in html and "тепло" in html and "Ничего не мешает." in html
    html = tpl.render(r={"ai_data": {"scores": {}, "strengths": "строка", "weaknesses": []}})
    assert "Сильные и слабые стороны" not in html


def test_clean_quote_punct_and_diff():
    from app.web import _clean_quote, _better_diff
    assert _clean_quote("из-за ковида .") == "из-за ковида."
    assert _clean_quote("Да ?!") == "Да?!" and _clean_quote("ну ... да") == "ну... да"
    reply = "Здравствуйте , подскажите что именно вас интересует ?"
    html = str(_better_diff(_clean_quote(reply + " Могу прислать прайс."), _clean_quote(reply)))
    assert html.count('class="dif"') == 1 and "Могу прислать прайс." in html


def test_better_diff_insert_in_middle():
    from app.web import _better_diff
    was = "Привет! Сына с прошедшим! Слушай, больше 20 лет в бизнесе это солидно, есть чему поучиться…"
    sug = ("Привет! Сына с прошедшим! Да уж, ответственность большая, не каждый такой груз потянет). "
           "Больше 20 лет в бизнесе это серьёзно, и про команду ты правильно говоришь.")
    out = str(_better_diff(sug, was))
    assert '<mark class="dif">Да уж, ответственность' in out and "серьёзно, и про команду" in out.split("dif")[-1]


def test_split_better_how_and_phrase():
    from app.services.group_view import _split_better
    assert _split_better("отозваться на его путь: «Ничего себе путь)»") == ("отозваться на его путь", "Ничего себе путь)")
    assert _split_better("Да уж, это жёстко)") == ("", "Да уж, это жёстко)")
    how, phrase = _split_better("после его рассказа написать «Ничего себе путь» и не спрашивать про планы.")
    assert phrase == "" and how.startswith("после его рассказа")


def test_better_diff_truncated_tail():
    from app.web import _better_diff
    out = str(_better_diff("Про канал идея интересная, есть что рассказать. Да работа работой, но…",
                           "Да работа работой, но всегда может что-то на глаза попасться…"))
    assert '<mark class="dif">Про канал' in out and '<span class="same">Да работа работой, но…</span>' in out


def test_better_diff_edge_cases():
    from app.web import _better_diff
    # многоточие в фразе с нуля — не обрезанная копия
    assert "<mark" not in str(_better_diff("Слушай, а у тебя как с этим…",
                                           "Слушай, а у тебя есть какие-то планы на лето или пока не думал об этом вообще?"))
    # отдельные знаки не подсвечиваются
    out = str(_better_diff("Привет , как дела у тебя сегодня? Рад слышать …", "Привет , как дела у тебя сегодня?"))
    assert out.count("<mark") == 1 and '<mark class="dif">,' not in out and "…</mark>" in out
    assert str(_better_diff("", "x")) == "" and str(_better_diff("… ,", "a b c d")) == "… ,"


def test_expand_signal_quotes_full_message():
    from app.services.llm_analysis import expand_signal_quotes
    tr = ("[25.10 22:30] Оператор: Привет!\n"
          "[25.10 22:37] Сергей: Любой бизнес, это зона риска. И большой личной ответственности. Почти всегда- коуглосуточно‍\n"
          "[25.10 22:38] Сергей: Надо искать варианты.\n")
    data = {"missed_signals": [
        {"quote": "Любой бизнес, это зона риска. И большой личной ответственности.", "note": "", "suggested": "x"},
        {"quote": "Надо искать варианты.", "note": "", "suggested": "x"},
        {"quote": "Привет!", "note": "", "suggested": "x"},  # реплика оператора — не подставляем
    ]}
    assert expand_signal_quotes(data, tr, "Сергей") == 1
    q = [s["quote"] for s in data["missed_signals"]]
    assert q[0].endswith("Почти всегда- коуглосуточно") and "‍" not in q[0]
    assert q[1] == "Надо искать варианты." and q[2] == "Привет!"


def test_expand_signal_quotes_ambiguous_and_glued():
    from app.services.llm_analysis import expand_signal_quotes
    tr = ("[01.01 10:00] Иван: Да, понял, но деньги где брать вообще непонятно\n"
          "[01.01 10:01] Иван: Да, понял, но\n"
          "[01.01 10:02] Иван: Боюсь развода сильно\n"
          "[01.01 10:03] Иван (переслал(а) от «https://t.me/x»): Мошенники снова активны\n"
          "[01.01 10:04] Иван: Тут строка\nвторая строка\n")
    data = {"missed_signals": [
        {"quote": "Да, понял, но", "suggested": "x"},       # целое сообщение — не трогаем
        {"quote": "Боюсь развода", "suggested": "x"},       # короче 3 слов — не трогаем
        {"quote": "Тут строка", "suggested": "x"},
        {"quote": "Боюсь развода сильно", "suggested": "x"},
    ]}
    data["missed_signals"][2]["quote"] = "Тут строка вторая"
    assert expand_signal_quotes(data, tr, "Иван") == 1
    q = [s["quote"] for s in data["missed_signals"]]
    assert q[:2] == ["Да, понял, но", "Боюсь развода"]
    assert q[2] == "Тут строка вторая строка"
    assert q[3] == "Боюсь развода сильно"


def test_drop_example_when_client_quote_follows_operator():
    from app.services.group_view import drop_unverified_examples
    tr = ("[02.10 12:50] Оператор: Рабочая рутина?\n"
          "[02.10 12:51] Владимир: Даа\n"
          "[02.10 12:53] Оператор: Жена жалуется А ты сам как, женат?\n"
          "[02.10 12:54] Владимир: Я бы не хотел обсуждать личные вопросы )\n")
    bad = "Пример (Владимир): собеседник: «Я бы не хотел обсуждать личные вопросы )» → оператор: «А ты сам как, женат?» → лучше: «Как работа?»"
    good = "Пример (Владимир): собеседник: «Даа» → оператор: «А ты сам как, женат?» → лучше: «Как работа?»"
    md, n = drop_unverified_examples("1. **Совет.** Текст.\n" + bad, [tr])
    assert n == 1 and "личные вопросы" not in md and "**Совет.**" in md
    md, n = drop_unverified_examples("1. **Совет.** Текст.\n" + good, [tr])
    assert n == 0 and "Даа" in md


def test_keep_reversed_example_operator_then_client():
    from app.services.group_view import drop_unverified_examples
    tr = ("[02.10 12:53] Оператор: А у тебя как, есть что в планах на жизнь?\n"
          "[02.10 12:54] Евгений: Не хочу делиться\n")
    ex = "Пример (Евгений): оператор: «А у тебя как, есть что в планах на жизнь?» → собеседник: «Не хочу делиться» → лучше: «Ничего себе путь)»"
    md, n = drop_unverified_examples(ex, [tr])
    assert n == 0


def test_parse_example_op_first_flag():
    from app.services.group_view import _parse_example
    ex = _parse_example("Евгений", "оператор: «А планы есть?» → собеседник: «Не хочу делиться» → лучше: «Ничего себе путь)»")
    assert ex["op_first"] and ex["client"] == "Не хочу делиться" and ex["was"] == "А планы есть?"
    ex = _parse_example("Евгений", "собеседник: «Привет» → оператор: «Здорово»")
    assert not ex["op_first"]


def test_drop_examples_order_edge_cases():
    from app.services.group_view import drop_unverified_examples
    tr = ("[02.10 12:50] Евгений: Расскажи про себя\n"
          "[02.10 12:53] Оператор: А у тебя какие планы?\n")
    # перевёрнутый формат, но в чате собеседник раньше — выбрасываем
    rev = "Пример (Евгений): оператор: «А у тебя какие планы?» → собеседник: «Расскажи про себя» → лучше: «Ок»"
    assert drop_unverified_examples(rev, [tr])[1] == 1
    # метки с заглавной и в жирном — разбираются так же
    caps = "Пример (Евгений): **Собеседник**: «Расскажи про себя» → **Оператор**: «А у тебя какие планы?» → лучше: «Ок»"
    assert drop_unverified_examples(caps, [tr])[1] == 0
    # пустые метки не роняют сборку
    empty = "Пример (Оля): оператор: → собеседник: → лучше: «Z»"
    assert drop_unverified_examples(empty, [tr])[0] == empty
