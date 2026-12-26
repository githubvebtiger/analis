"""Вид ответа ИИ на вопрос по группе (app/services/qa_answer.py)."""
import re
from html import unescape
from html.parser import HTMLParser

import pytest

from app.services.qa_answer import parse_answer, render_answer

FULL = """Прямой ответ на вопрос.

**Иван Петров** (12.12):

- собеседник: «а если нет?» → оператор: «да ладно» → лучше: «понимаю тебя»
- оператор (13.12): «как дела?»

**Анна** (14–15.12):

- оператор: «привет» → собеседник: «привет)»

Короткий вывод про Ф3."""


def _words(s):
    return re.findall(r"\w+", s.lower())


def _roles(block):
    return [[r[0] for r in it] if isinstance(it, list) else it for it in block["items"]]


def test_answer_by_pattern_becomes_cards():
    b = parse_answer(FULL)
    assert [x["kind"] for x in b] == ["md", "chat", "chat", "md"]
    assert (b[1]["name"], b[1]["meta"]) == ("Иван Петров", "12.12")
    assert _roles(b[1]) == [["client", "op", "better"], ["op"]]
    assert b[1]["items"][1][0] == ("op", "13.12", "«как дела?»")
    assert _roles(b[2]) == [["op", "client"]] and b[2]["meta"] == "14–15.12"
    html = render_answer(FULL, ["Иван Петров", "Анна Б"])
    assert html.count('class="qa-chat"') == 2 and '<p class="qa-lead">Прямой ответ' in html
    assert 'data-open-chat="Иван Петров"' in html and "→" not in html
    assert '<span class="ph-tag">Ф3</span>' in html


@pytest.mark.parametrize("md, name, meta, roles", [
    ("**Азат**: собеседник: «шутка» → оператор: «ответ»", "Азат", "", [["client", "op"]]),
    ("### **Азат** — 10.12\n- **Собеседник:** «а»\n- **Оператор:** «б»", "Азат", "10.12", [["client"], ["op"]]),
    ("**Азат (10.12):**\n\n* клиент: «а» -> продажник: «б»", "Азат", "10.12", [["client", "op"]]),
    ("1. **Азат** (10.12):\n   - собеседник: «а»\n   - оператор: «б»", "Азат", "10.12", [["client"], ["op"]]),
    ("**Азат** (10.12):\n- собеседник: «а»\n  → оператор: «б»\n  → лучше: «в»", "Азат", "10.12", [["client", "op", "better"]]),
    ("- собеседник: «а» → оператор: «б → в»", "", "", [["client", "op"]]),
])
def test_other_spellings(md, name, meta, roles):
    b = parse_answer(md)
    assert len(b) == 1 and (b[0]["name"], b[0]["meta"]) == (name, meta) and _roles(b[0]) == roles


@pytest.mark.parametrize("md", [
    FULL, "Просто ответ.", "", "Список:\n- **Азат**, 10.12: 15 сообщений\n- **Анна**: 3 сообщения\n\nИтог.",
    "**Важно:** оператор: молчал.", "| а | б |\n|---|---|\n| в | г |", "```\n- оператор: «а»\n```\nтекст",
    "**Азат** (10.12):\n- собеседник: «а»\n- потом пауза два дня\n- оператор: «б»\nи хвост без отступа",
    "1. первое\n2. второе\n   - вложенное\n\n- оператор:\n", "**Азат**\n\n\n**Анна**\n- нет реплик",
    "- оператор: «а»\n\n- **Анна** (1.12): собеседник: «б»\n\nконец",
])
def test_no_words_lost(md):
    text = unescape(re.sub(r"<[^>]+>", " ", render_answer(md, ["Азат", "Анна"])))
    rest = _words(text)
    for w in _words(re.sub(r"(?m)^\s*\d+\. ", "", md)):  # номера пунктов рисует браузер
        if w == "лучше":
            continue
        assert w in rest, w
        rest.remove(w)


@pytest.mark.parametrize("first", ["**Да**, в двух переписках из трёх.", "**Нет**, прямых отказов не было, вот примеры:",
                                   "**Да, два раза**", "**Сильнее всего** это видно у Ивана:"])
def test_bold_answer_is_not_a_name(first):
    b = parse_answer(first + "\n\n- оператор: «а»", ["Данила", "Иван"])
    assert [x["kind"] for x in b] == ["md", "chat"] and b[1]["name"] == ""
    assert "qa-lead" in render_answer(first + "\n\n- оператор: «а»", ["Данила"])


@pytest.mark.parametrize("meta, shown", [("(10.12, 14:05)", "10.12, 14:05"), ("(10.12 14:05–15:20)", "10.12 14:05–15:20"),
                                         ("— 10.12", "10.12"), (", 5 декабря", "5 декабря")])
def test_time_in_head(meta, shown):
    for tail in (":", ""):
        b = parse_answer(f"Ответ.\n\n**Иван** {meta}{tail}\n- оператор: «а»", ["Иван Петров"])
        assert (b[1]["name"], b[1]["meta"], _roles(b[1])) == ("Иван", shown, [["op"]])


@pytest.mark.parametrize("item, roles", [
    ("собеседник: «а» → оператор ответил: «б» → лучше: «в»", ["client", "op", "better"]),
    ("собеседник: «а» → оператор на следующий день: «б»", ["client", "op"]),
    ("собеседник: «а», оператор: «б»", ["client", "op"]),
    ("собеседник: «а» — оператор: «б»", ["client", "op"]),
    ("собеседник: «а» ⇒ оператор: «б»", ["client", "op"]),
    ("оператор: «а» → лучше было: «б»", ["op", "better"]),
    ("собеседник: «а» → ответа не было", ["client", "note"]),
    ("собеседник: «он пишет: оператор: да → нет»", ["client"]),
])
def test_words_get_right_speaker(item, roles):
    b = parse_answer("- " + item)
    assert _roles(b[0]) == [roles]


def test_unclear_speaker_has_no_label():
    b = parse_answer("- оператор: «а»\n- собеседник: «а» → оператор не ответил, лучше: «в»")
    assert _roles(b[0])[1].startswith("собеседник: «а»")


def test_text_after_card_not_code_and_numbers_go_on():
    html = render_answer("1. один\n2. два\n3. **Иван** (1.12):\n\n    - оператор: «б»\n\n    Вывод.\n4. четыре")
    assert "<pre>" not in html and "<p>Вывод.</p>" in html and '<ol start="4">' in html
    assert '<ol start="4">' in render_answer("1. **Иван** (1.12):\n   - оператор: «б»\n4. четыре")


def test_broken_long_runs_are_fast():
    import time
    t = time.time()
    for bad in ("оператор" + " " * 9000 + "x", "- «а» → оператор" + " " * 9000, "- " + "*" * 9000 + "оператор", "- " + "→ " * 5000,
                "**" + "а " * 5000, "- оператор: " + "«" * 5000 + "»" * 5000, "- оператор " + "а " * 5000, " " * 9000 + "- a",
                "- оператор: «а»" + ", " * 5000, "**а** (" * 2000):
        render_answer(bad)
    assert time.time() - t < 5


def test_plain_list_stays_list_with_links():
    html = render_answer("Ответ.\n\n- **Азат**, 10.12: 15 сообщений\n- **Чужой**: 3", ["Азат"])
    assert "qa-chat\"" not in html and html.count("<li>") == 2
    assert 'data-open-chat="Азат"' in html and "<strong>Чужой</strong>" in html


def test_html_is_escaped():
    bad = '**<img src=x onerror=1>"** (<b>1</b>):\n- оператор: «<script>alert(1)</script>» → лучше: «a" onclick="x»'
    html = render_answer(bad + "\n\n<script>1</script>текст <b onclick=1>x</b>", ['<img src=x onerror=1>"'])
    seen = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            seen.append((tag, [k for k, _ in attrs]))
    P().feed(html)
    assert {t for t, _ in seen} <= {"div", "p", "button", "span", "b", "strong"}
    assert not [a for _, a in seen if any(k.startswith("on") for k in a)]
