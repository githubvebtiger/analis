"""Единые названия в текстах ИИ при показе (app/terms.py)."""
from app.terms import human_terms


def test_score_and_chance_labels():
    assert human_terms("**Общая оценка: 7.6 / 10** — Живой диалог") == "**Оценка ИИ: 7.6 / 10** — Живой диалог"
    assert human_terms("**Шанс дойти до желания купить: 6/10**") == "**Готовность клиента купить: 6/10**"
    assert human_terms("**Шанс на продолжение: 7/10**") == "**Шанс продолжения: 7/10**"


def test_phase_status_becomes_passed():
    assert human_terms("**Ф3 · возражения — достигнута.** Сомнения") == "**Ф3 · возражения — пройдена.** Сомнения"
    assert human_terms("**Ф2 · потребности и доверие — достигнута.**") == "**Ф2 · доверие и цели — пройдена.**"
    assert human_terms("Контакт личный, Ф2 достигнута, Ф3 частично") == "Контакт личный, Ф2 пройдена, Ф3 частично"
    assert human_terms("Ф2 и Ф3 достигнуты, Ф4 в процессе") == "Ф2 и Ф3 пройдены, Ф4 в процессе"
    assert human_terms("Ф3 не достигнута") == "Ф3 не пройдена"
    assert human_terms("**Ф3 · возражения** — дошли 3 из 3, достигнута в 1.") == "**Ф3 · возражения** — дошли 3 из 3, пройдена в 1."
    assert human_terms("**Ф2 (потребности и доверие).** Дошли все 6, достигнута ни в одном") == \
        "**Ф2 (доверие и цели).** Дошли все 6, пройдена ни в одном"
    assert human_terms("у Дениса и Руслана достигнута частично") == "у Дениса и Руслана пройдена частично"


def test_ordinary_speech_untouched():
    for s in ("Финал мягкий, договорённость о связи достигнута",
              "Живое, спокойное ведение, цель сценария достигнута.",
              "в Ф2 цели достигнуты",
              "Шанс на продолжение хороший, хотя ответы редкие.",
              "**Общая картина:** Дошёл до Ф4",
              "Общая оценка диалога высокая"):
        assert human_terms(s) == s


def test_not_text_passthrough():
    assert human_terms(None) is None
    assert human_terms("") == ""
    assert human_terms(5) == 5


def test_render_and_filters_use_new_names():
    from app.sanitize import render_md_safe
    from app.web import templates
    assert "Оценка ИИ: 8" in render_md_safe("**Общая оценка: 8 / 10**")
    assert "пройдена" in str(templates.env.filters["md_inline"]("**Ф4 · желание купить** — дошли 2 из 3, достигнута в 1."))
    assert "</span> пройдена," in str(templates.env.filters["ai_text"]("Ф2 достигнута, Ф3 в работе"))


def test_review_cases_not_phase_status():
    for s in ("договорённость о связи достигнута в 7 из 8 диалогов",
              "цель достигнута частично",
              "На Ф3 достигнута договорённость о сделке",
              "в Ф2 достигнуты общие точки",
              "Ф4 — достигнута договорённость",
              "цели фазы достигнуты"):
        assert human_terms(s) == s, s


def test_capital_phase_line_and_markup():
    from markupsafe import Markup
    assert human_terms("Дошли 4 из 7 (Артем, Саша). Достигнута в 1 (Данил)") == "Дошли 4 из 7 (Артем, Саша). Пройдена в 1 (Данил)"
    assert human_terms("Ф2 достигнута у всех, Ф3 достигнута во всех") == "Ф2 пройдена у всех, Ф3 пройдена во всех"
    m = Markup("<b>Общая оценка: 7</b>")
    assert human_terms(m) is m


def test_dynamics_reads_new_and_old_words():
    from app.services import dynamics as D
    head = "## Сводка по группе (2 диалога)\n\n**Общий уровень группы: 7.5 / 10**\n\n### Таблица оценок\n\n" \
           "| № | Собеседник | Тип собеседника | Оценка | Дошли до фазы | Ф2 | Ф3 | Ф4 | Коротко |\n|---|---|---|---|---|---|---|---|---|\n"
    def md(word, chance):
        return (head + f"| 1 | А | Контактный | 8.0 | Ф4 | ✅ | ✅ | ◐ | Тепло, {chance} 6/10 |\n"
                f"| 2 | Б | Контактный | 7.0 | Ф3 | ✅ | ◐ | — | Сомнения, {chance} 4/10 |\n\n"
                f"### Фазы продажника\n\n**Ф2 · доверие и цели** — дошли 2 из 2, {word} в 2.\n\n"
                f"**Ф3 · возражения** — дошли 2 из 2, {word} в 1.\n\n**Ф4 · желание купить** — дошли 1 из 2, {word} в 0.\n")
    new, old = D.summary_metrics(md("пройдена", "готовность"), 2), D.summary_metrics(md("достигнута", "Шанс"), 2)
    assert new == old
    assert D._phase_counts(md("пройдена", "готовность"), 3) == (2, 1)
    assert D._avg_chance(md("пройдена", "готовность")) == 5.0


def test_analysis_md_uses_new_labels():
    from app.services.llm_analysis import _fmt_analysis_md, PHASE_STATUS
    assert PHASE_STATUS["achieved"] == "пройдена"
    md = _fmt_analysis_md({"overall": 7.5, "overall_note": "ок", "continuation_chance": 6, "verdict": "в"}, "Иван")
    assert "**Оценка ИИ: 7.5 / 10**" in md and "**Шанс продолжения: 6/10**" in md and "Общая оценка" not in md
