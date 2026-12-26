# Напоминания о себе — план работ

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** В отчёте по загрузке продажника (этап 2) показать, как часто продажник напоминал о себе без ответа собеседника. Слишком часто — показать как ошибку.

**Architecture:**
- Новый чистый модуль `src/reminders.py` считает напоминания по сохранённому тексту переписки. Он переиспользует `_dates`, `_is_operator` и `MAX_SPAN_DAYS` из `src/daily_rounds.py`.
- `report_view.attach_daily` кладёт результат в `r["reminders"]`, только если разбор — этап 2.
- `templates/dashboard.html` показывает блок «Напоминания о себе» рядом с «Ответами оператора по дням».
- Без ИИ и без новых таблиц.

**Tech Stack:** Python 3, FastAPI + Jinja2, pytest. Описание: `docs/superpowers/specs/2026-12-19-baza-prodazhnika-i-napominaniya-design.md`, часть 1.

**Правила проекта, которые действуют на всех шагах:**
- Проект не в git. Шагов «commit» нет. Перед правкой файла сохраните копию рядом: `cp файл файл.before_reminders`.
- Шаблоны (`templates/*.html`) на рабочем сайте подхватываются сразу при сохранении, Python — только после рестарта. Поэтому шаблон правится **последним** и должен работать со старым контекстом: если `r.reminders` нет, блок просто не показывается.
- Тексты для людей — по-русски, без кодов и английского.
- Тесты: `cd /root/analis && venv/bin/python -m pytest <файл> -q`. Тестовая БД и пустой ключ ИИ задаются в `tests/conftest.py`, платных вызовов нет.

---

## Файлы

| Файл | Что делаем |
|---|---|
| `src/reminders.py` | создать: функция `reminders(transcript, ref)` |
| `tests/test_reminders.py` | создать: тесты модуля, `attach_daily` и страницы |
| `app/services/report_view.py` | изменить `attach_daily` (строки ~199–230): добавить `r["reminders"]` |
| `templates/dashboard.html` | изменить: стили в `<style>` (рядом с `.rp-days-*`, строки ~480–492) и блок после «Ответов оператора по дням» (после строки ~808, перед закрывающим `{% endif %}` блока `daily_rows`) |

---

### Задача 1. Модуль `src/reminders.py`

**Files:**
- Create: `src/reminders.py`
- Test: `tests/test_reminders.py`

- [ ] **Шаг 1. Написать тесты модуля**

Создать `tests/test_reminders.py`:

```python
"""Напоминания о себе: сообщение продажника, когда собеседник не ответил, а с прошлого
сообщения продажника прошёл час и больше. Слишком часто — ошибка."""
from datetime import date

from src.reminders import reminders

HEAD = "Переписка: Оператор ↔ Иван\n\n"
REF = date(2026, 11, 24)


def _t(*lines):
    return HEAD + "\n".join(lines)


def test_no_timestamps_gives_none():
    assert reminders(None) is None and reminders("") is None
    assert reminders(HEAD + "Оператор: привет\nИван: привет") is None


def test_single_message_has_no_reminders():
    r = reminders(_t("[01.10 10:00] Оператор: привет"), REF)
    assert r["n"] == 0 and r["items"] == [] and r["errors"] == [] and r["freq"] == "" and r["max_streak"] == 0


def test_gap_59_is_same_round_60_is_reminder():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 10:59] Оператор: тут?"), REF)
    assert r["n"] == 0
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 11:00] Оператор: тут?"), REF)
    assert r["n"] == 1
    it = r["items"][0]
    assert (it["label"], it["gap_min"], it["gap_label"], it["text"], it["streak_pos"]) == ("01.10 11:00", 60, "1 ч", "тут?", 1)


def test_gap_counts_from_last_operator_message():
    # 10:00 → 10:30 (тот же заход) → 11:20: от 10:30 прошло 50 минут — не напоминание
    r = reminders(_t("[01.10 10:00] Оператор: а", "[01.10 10:30] Оператор: б", "[01.10 11:20] Оператор: в"), REF)
    assert r["n"] == 0


def test_client_reply_resets_streak_and_is_not_reminder():
    r = reminders(_t(
        "[01.10 10:00] Оператор: привет",
        "[02.10 10:00] Оператор: ау",          # напоминание 1, серия 1
        "[02.10 12:00] Иван: тут",
        "[03.10 12:00] Оператор: как ты",      # после ответа собеседника — не напоминание
        "[04.10 12:00] Оператор: ау?",         # напоминание, серия 1 заново
    ), REF)
    assert [i["streak_pos"] for i in r["items"]] == [1, 1]
    assert r["max_streak"] == 1 and r["errors"] == []


def test_two_reminders_same_day_is_day_burst():
    r = reminders(_t(
        "[16.10 08:00] Оператор: привет",
        "[16.10 11:02] Оператор: ау",
        "[16.10 18:40] Оператор: ну что",
    ), REF)
    assert r["n"] == 2
    codes = {e["code"]: e for e in r["errors"]}
    assert set(codes) == {"day_burst"}
    assert codes["day_burst"]["label"] == "Несколько напоминаний в один день"
    assert codes["day_burst"]["when"] == ["16.10 11:02", "16.10 18:40"]


def test_night_split_is_two_days_not_burst():
    r = reminders(_t(
        "[16.10 20:00] Оператор: привет",
        "[16.10 23:30] Оператор: ау",
        "[17.10 00:40] Оператор: спишь?",
    ), REF)
    assert r["n"] == 2 and [e["code"] for e in r["errors"]] == []


def test_three_in_a_row_is_streak_two_is_not():
    two = reminders(_t("[01.10 10:00] Оператор: а", "[02.10 10:00] Оператор: б", "[03.10 10:00] Оператор: в"), REF)
    assert two["n"] == 2 and two["errors"] == []
    three = reminders(_t("[01.10 10:00] Оператор: а", "[02.10 10:00] Оператор: б",
                         "[03.10 10:00] Оператор: в", "[04.10 10:00] Оператор: г"), REF)
    e = three["errors"][0]
    assert (e["code"], e["label"]) == ("streak", "3 и больше напоминаний подряд без ответа")
    assert e["when"] == ["02.10 10:00", "03.10 10:00", "04.10 10:00"]
    assert three["max_streak"] == 3


def test_year_boundary_gap():
    r = reminders(_t("[30.12 10:00] Оператор: с наступающим", "[02.01 10:00] Оператор: ау"), date(2027, 1, 5))
    assert r["items"][0]["gap_min"] == 3 * 24 * 60 and r["items"][0]["gap_label"] == "3 д"


def test_empty_mark_is_one_message():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 12:30] Оператор: [вложение без текста ×3]"), REF)
    assert r["n"] == 1 and r["items"][0]["text"] == "вложение" and r["items"][0]["gap_label"] == "2 ч"


def test_forwarded_by_operator_counts_as_operator():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор (переслал(а) от «Макс»): гляди"), REF)
    assert r["n"] == 1


def test_long_text_is_shortened():
    r = reminders(_t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: " + "слово " * 40), REF)
    assert r["items"][0]["text"].endswith("…") and len(r["items"][0]["text"]) <= 81


def test_garbage_dates_give_none():
    lines = [f"[01.{m:02d} 10:00] Оператор: x" for m in (12, 1, 12, 1, 12, 1)]
    assert reminders(_t(*lines), REF) is None


def test_frequency_classes_on_borders():
    def freq(gap_h):
        h1 = 10 + gap_h
        day, hour = 1 + h1 // 24, h1 % 24
        return reminders(_t("[01.10 10:00] Оператор: а", f"[{day:02d}.10 {hour:02d}:00] Оператор: б"), REF)
    assert freq(11)["freq"] == "many_per_day" and freq(11)["freq_label"] == "несколько раз в день"
    assert freq(12)["freq"] == "daily" and freq(12)["freq_label"] == "раз в день"
    assert freq(35)["freq"] == "daily"
    assert freq(36)["freq"] == "every_2_3" and freq(36)["freq_label"] == "раз в 2–3 дня"
    assert freq(83)["freq"] == "every_2_3"
    assert freq(84)["freq"] == "rare" and freq(84)["freq_label"] == "реже"
```

- [ ] **Шаг 2. Убедиться, что тесты падают**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_reminders.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.reminders'`.

- [ ] **Шаг 3. Написать модуль**

Создать `src/reminders.py`:

```python
"""Напоминания о себе: как часто продажник пишет, когда ему не отвечают.

Напоминание — сообщение оператора, перед которым последним было тоже его сообщение, отправленное
не меньше чем за GAP_MIN_MINUTES. Сообщения оператора с разрывом меньше часа — один заход.
Серия — напоминания подряд без ответа собеседника; ответ собеседника её обнуляет.
Считаем по сохранённому тексту («[ДД.ММ ЧЧ:ММ] Автор: текст») — работает и для старых переписок.
Строка «[вложение без текста ×N]» — одно сообщение: вложения за раз склеены в одну строку
с временем первого. Год — как в daily_rounds: по порядку месяцев и дню загрузки.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from statistics import median
from typing import Dict, List, Optional

from .daily_rounds import MAX_SPAN_DAYS, _dates, _is_operator
from .empty_mark import is_empty_mark
from .transcript_msgs import parse_messages

_TS = re.compile(r"^(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})$")
GAP_MIN_MINUTES = 60      # разрыв от прошлого сообщения оператора, с которого сообщение — напоминание
STREAK_ERR = 3            # столько напоминаний подряд без ответа — ошибка
TEXT_LEN = 80             # сколько символов текста напоминания показываем
# (верхняя граница медианы разрыва в минутах, код, подпись); больше последней — «реже»
FREQ = ((12 * 60, "many_per_day", "несколько раз в день"),
        (36 * 60, "daily", "раз в день"),
        (84 * 60, "every_2_3", "раз в 2–3 дня"))
RARE = ("rare", "реже")
ERR_LABELS = {"day_burst": "Несколько напоминаний в один день",
              "streak": f"{STREAK_ERR} и больше напоминаний подряд без ответа"}


def _gap_label(minutes: int) -> str:
    d, h = minutes // 1440, (minutes % 1440) // 60
    if d:
        return f"{d} д {h} ч" if h else f"{d} д"
    return f"{h} ч"


def _short(text: str) -> str:
    t = " ".join((text or "").split())
    if not t or is_empty_mark(t):
        return "вложение"
    return t if len(t) <= TEXT_LEN else t[:TEXT_LEN].rstrip() + "…"


def _freq(items: List[Dict]) -> tuple:
    if not items:
        return "", ""
    m = median(i["gap_min"] for i in items)
    for top, code, label in FREQ:
        if m < top:
            return code, label
    return RARE


def reminders(transcript: Optional[str], ref: Optional[date] = None) -> Optional[Dict]:
    """None — в тексте нет меток времени (или даты мусорные). Иначе:
    {items: [{at, label: '16.10 14:05', gap_min, gap_label: '1 д 3 ч', text, streak_pos}],
     n, freq: many_per_day|daily|every_2_3|rare|'', freq_label,
     errors: [{code: day_burst|streak, label, when: ['16.10 14:05', ...]}], max_streak}"""
    raw = []
    for ts, author, text in parse_messages(transcript or ""):
        m = _TS.match(ts.strip())
        if m:
            raw.append(((int(m.group(1)), int(m.group(2))), int(m.group(3)), int(m.group(4)),
                        _is_operator(author), text))
    if not raw:
        return None
    dates = _dates([x[0] for x in raw], ref or date.today())
    seq = []
    for (_, hh, mm, is_op, text), d in zip(raw, dates):
        if d is None:
            continue
        try:
            seq.append((datetime(d.year, d.month, d.day, hh, mm), is_op, text))
        except ValueError:          # 25:70 и прочий мусор — сообщение без времени
            continue
    if not seq:
        return None
    days = [at.date() for at, _, _ in seq]
    if (max(days) - min(days)).days >= MAX_SPAN_DAYS:
        return None

    items: List[Dict] = []
    streaks: List[List[Dict]] = []
    prev_at, prev_op, streak = None, None, 0
    for at, is_op, text in seq:
        if not is_op:
            prev_at, prev_op, streak = at, False, 0
            continue
        if prev_op and prev_at is not None:
            gap = int((at - prev_at).total_seconds() // 60)
            if gap >= GAP_MIN_MINUTES:
                streak += 1
                it = {"at": at, "label": at.strftime("%d.%m %H:%M"), "gap_min": gap,
                      "gap_label": _gap_label(gap), "text": _short(text), "streak_pos": streak}
                items.append(it)
                if streak == 1:
                    streaks.append([])
                streaks[-1].append(it)
        prev_at, prev_op = at, True

    errors = []
    by_day: Dict[date, List[Dict]] = {}
    for it in items:
        by_day.setdefault(it["at"].date(), []).append(it)
    burst = [it["label"] for d in sorted(by_day) if len(by_day[d]) >= 2 for it in by_day[d]]
    if burst:
        errors.append({"code": "day_burst", "label": ERR_LABELS["day_burst"], "when": burst})
    long_runs = [it["label"] for s in streaks if len(s) >= STREAK_ERR for it in s]
    if long_runs:
        errors.append({"code": "streak", "label": ERR_LABELS["streak"], "when": long_runs})
    code, label = _freq(items)
    return {"items": items, "n": len(items), "freq": code, "freq_label": label, "errors": errors,
            "max_streak": max((len(s) for s in streaks), default=0)}
```

- [ ] **Шаг 4. Убедиться, что тесты проходят**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_reminders.py -q`
Expected: все тесты PASS.

---

### Задача 2. `attach_daily` добавляет напоминания для этапа 2

**Files:**
- Modify: `app/services/report_view.py` (функция `attach_daily`, ~199–230; импорт вверху рядом с `from src.daily_rounds import daily_rounds`)
- Test: `tests/test_reminders.py`

- [ ] **Шаг 1. Дописать тест в `tests/test_reminders.py`**

```python
def test_attach_daily_adds_reminders_only_for_stage_2(monkeypatch):
    from app.services import report_view
    text = _t("[01.10 10:00] Оператор: привет", "[01.10 12:00] Оператор: ау")
    monkeypatch.setattr(report_view, "get_transcripts", lambda ids: {i: text for i in ids})
    rows = [{"id": 1, "stage": 2, "created_at": "2026-11-01T10:00:00"},
            {"id": 2, "stage": 1, "created_at": "2026-11-01T10:00:00"},
            {"id": 3, "stage": None, "created_at": "2026-11-01T10:00:00"}]   # старые строки без этапа — этап 2
    results = [{"analysis_id": 1}, {"analysis_id": 2}, {"analysis_id": 3}]
    report_view.attach_daily(results, rows)
    assert results[0]["reminders"]["n"] == 1
    assert results[1]["reminders"] is None
    assert results[2]["reminders"]["n"] == 1
    assert all(r["daily"] for r in results)   # дневные круги — как раньше, для обоих этапов
```

- [ ] **Шаг 2. Убедиться, что тест падает**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_reminders.py::test_attach_daily_adds_reminders_only_for_stage_2 -q`
Expected: FAIL — `KeyError: 'reminders'`.

- [ ] **Шаг 3. Изменить `attach_daily`**

В `app/services/report_view.py` рядом с импортом `from src.daily_rounds import daily_rounds` добавить:

```python
from src.reminders import reminders as reminders_of
```

В `attach_daily`:
- в первом цикле `for r in results: r["daily"] = None` добавить `r["reminders"] = None`;
- в цикле по `rows` рядом с `refs` собрать этапы: перед циклом `stages = {}`, внутри цикла `stages[a.get("id")] = int(a.get("stage") or 2)`;
- в последнем цикле после `r["daily"] = d` добавить отдельный `try`, чтобы сбой напоминаний не стирал дневные круги:

```python
        if stages.get(aid, 2) == 2:
            try:
                r["reminders"] = reminders_of(texts[aid], refs.get(aid))
            except Exception:
                logger.exception("reminders failed for analysis %s", aid)
```

В docstring функции дописать строку: `r["reminders"] — напоминания о себе (src/reminders), только этап 2; иначе None.`

Сопоставление — по `analysis_id`, как у `refs`, а не по индексу: на одну строку разбора бывает несколько переписок.

- [ ] **Шаг 4. Убедиться, что тесты проходят**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_reminders.py tests/test_daily_rounds.py -q`
Expected: все PASS.

---

### Задача 3. Блок «Напоминания о себе» в отчёте

**Files:**
- Modify: `templates/dashboard.html`
- Test: `tests/test_reminders.py`

- [ ] **Шаг 1. Дописать тест страницы в `tests/test_reminders.py`**

Образец — `test_report_page_shows_daily_rounds` в `tests/test_daily_rounds.py`.

```python
def _report_page(stage: int, text_lines):
    from tests.test_features_nov import _uniq, _user   # первым: импорт приложения создаёт тестовую БД
    from app.db import ensure_operator, get_conn, init_db, save_analysis, save_chat
    init_db()
    op = ensure_operator(_uniq("rem_op"))
    u = _user("operator", op)
    name = _uniq("Напом")
    text = f"Переписка: Оператор ↔ {name}\n\n" + "\n".join(l.replace("{name}", name) for l in text_lines)
    chat_id = save_chat(op, name, f"{name}.pdf", len(text_lines), 2, {"transcript": text})
    full = {"results": [{"chat": {"client_name": name}, "qualitative": {}, "original_filename": f"{name}.pdf",
                         "metrics": {"median_response_seconds": 60, "min_response_seconds": 10, "max_response_seconds": 90,
                                     "n_response": 1, "chars_operator": 30, "chars_client": 5,
                                     "ratio_operator_over_client": 6.0}}]}
    aid = save_analysis(chat_id, op, 8, 8, {}, {}, {}, full_analysis=full, stage=stage, uploaded_by=u["id"], batch_id=_uniq("b"))
    conn = get_conn()
    conn.execute("UPDATE analyses SET created_at = '2026-11-01T10:00:00' WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    return u["client"].get(f"/analysis/{aid}").text


def test_report_page_shows_reminders_for_seller():
    page = _report_page(2, ["[16.10 08:00] Оператор: привет", "[16.10 11:02] Оператор: ау",
                            "[16.10 18:40] Оператор: ну что", "[17.10 09:00] {name}: да"])
    assert "Напоминания о себе" in page
    assert "Напоминал 2 раза" in page and "чаще всего несколько раз в день" in page
    assert "Несколько напоминаний в один день" in page and "16.10 11:02" in page and "16.10 18:40" in page
    assert "<td>ну что</td>" in page          # строка таблицы (ловит rm.items вместо rm['items'])


def test_report_page_seller_without_reminders():
    page = _report_page(2, ["[16.10 08:00] Оператор: привет", "[16.10 08:05] {name}: да"])
    assert "Не напоминал о себе — собеседник отвечал" in page


def test_report_page_no_reminders_block_for_stage_1():
    page = _report_page(1, ["[16.10 08:00] Оператор: привет", "[16.10 11:02] Оператор: ау"])
    assert "Напоминания о себе" not in page
```

- [ ] **Шаг 2. Убедиться, что тесты страницы падают**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_reminders.py -q -k report_page`
Expected: FAIL в первых двух тестах — блока нет. Третий может проходить.

- [ ] **Шаг 3. Стили — в `<style>` `templates/dashboard.html` после строки `.rp-days-legend .rp-day { … }` (~492)**

```css
    .rp-rem { display: flex; flex-direction: column; gap: 14px; margin-top: 10px; }
    .rp-rem-row { display: grid; grid-template-columns: 180px 1fr; gap: 12px; align-items: start; }
    .rp-rem-name { font-size: 15px; font-weight: 600; padding-top: 2px; overflow-wrap: anywhere; }
    .rp-rem-body { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
    .rp-rem-sum { font-size: 15px; color: var(--ink); }
    .rp-rem-none { font-size: 15px; color: var(--muted); }
    .rp-rem-err { font-size: 15px; line-height: 1.5; color: var(--lose-ink); background: var(--lose-bg); border-radius: 10px; padding: 8px 12px; }
    .rp-rem-err b { font-weight: 600; }
    .rp-rem .rp-mini td { white-space: normal; }
    .rp-rem .rp-mini td:first-child { font-weight: 500; white-space: nowrap; }
```

- [ ] **Шаг 4. Разметка — после блока «Ответы оператора по дням»**

Блок «Ответы оператора по дням» начинается с `{% if daily_rows %}` и заканчивается своим `{% endif %}`. Сразу за ним идут `</div>`, `</details>`, `</section>`. Вставить новый блок между этим `{% endif %}` и `</div>`. Он не зависит от `daily_rows`: у него своя проверка `rem_rows`.

```jinja
                    {# Напоминания о себе — только продажник (этап 2), src/reminders.py #}
                    {% set rem_rows = results | selectattr('reminders') | list %}
                    {% if rem_rows %}
                    <div>
                        <h3 class="rp-h3" style="margin-bottom: 4px">Напоминания о себе</h3>
                        <div class="rp-mini-note">
                            <span>Напоминание — сообщение продажника, когда собеседник не ответил, а с прошлого его сообщения прошёл час и больше. Слишком часто — два напоминания и больше за один день или три подряд без ответа</span>
                        </div>
                        <div class="rp-rem">
                            {% for r in rem_rows %}
                            {% set rm = r.reminders %}
                            <div class="rp-rem-row">
                                <div class="rp-rem-name">{{ r.chat.client_name or '—' }}</div>
                                <div class="rp-rem-body">
                                    {% if rm.n %}
                                    <div class="rp-rem-sum">Напоминал {{ rm.n }} {{ fmt.plural(rm.n, 'раз', 'раза', 'раз') }}{% if rm.freq_label %} · чаще всего {{ rm.freq_label }}{% endif %}</div>
                                    {% for e in rm.errors %}
                                    <div class="rp-rem-err"><b>{{ e.label }}</b> — {{ e.when | join(', ') }}</div>
                                    {% endfor %}
                                    <div class="rp-mini">
                                        <table>
                                            <thead><tr><th>Когда</th><th title="Сколько прошло с прошлого сообщения продажника">Прошло</th><th>Начало сообщения</th></tr></thead>
                                            <tbody>
                                                {% for it in rm['items'] %}<tr><td>{{ it.label }}</td><td>{{ it.gap_label }}</td><td>{{ it.text }}</td></tr>{% endfor %}
                                            </tbody>
                                        </table>
                                    </div>
                                    {% else %}
                                    <div class="rp-rem-none">Не напоминал о себе — собеседник отвечал</div>
                                    {% endif %}
                                </div>
                            </div>
                            {% endfor %}
                        </div>
                    </div>
                    {% endif %}
```

Проверка места вставки: блок стоит после строки `{% endif %}`, которая закрывает `{% if daily_rows %}`, и перед `</div>` / `</details>` / `</section>`. `fmt.plural` уже используется в этом шаблоне.

Со старым контекстом, до рестарта, в `results` нет ключа `reminders`. `selectattr('reminders')` вернёт пусто, блок не покажется — шаблон безопасен.

- [ ] **Шаг 5. Убедиться, что тесты проходят**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_reminders.py tests/test_daily_rounds.py -q`
Expected: все PASS.

- [ ] **Шаг 6. Полный прогон**

Run: `cd /root/analis && timeout 600 venv/bin/python -m pytest tests -q -x`
Expected: все PASS. Прогон долгий: в фоне или с таймаутом.

---

### Задача 4. Проверка на тестовой копии и выкатка

- [ ] **Шаг 1. Тестовая копия сайта**

Порядок из памяти проекта — «Тестовая копия сайта»:

```bash
S=/tmp/claude-0/-root-analis/82cb3207-68c4-4f22-b56e-52e0b40c09a6/scratchpad
cd /root/analis && sqlite3 data/analis.db ".backup $S/test.db"
ANALIS_DB_PATH=$S/test.db ANTHROPIC_API_KEY= nohup venv/bin/gunicorn -k uvicorn.workers.UvicornWorker -w 1 -b 127.0.0.1:8097 --no-control-socket app.main:app > $S/g.log 2>&1 &
echo $! > $S/g.pid
ANALIS_DB_PATH=$S/test.db PYTHONPATH=/root/analis venv/bin/python -c "from app.db import create_user; create_user('shotadmin','shotpass123456',role='admin')"
```

- [ ] **Шаг 2. Скриншоты на 1512×950**

Playwright, скриншоты только в `/root/analis/.playwright-mcp`:
- войти как shotadmin;
- открыть отчёт любой загрузки продажника, например Dexter;
- раскрыть раздел с «Ответами оператора по дням».

Проверить:
- блок «Напоминания о себе» стоит под дневными кругами;
- ошибки — на розовом фоне тёмно-красным;
- таблица читается, текст не обрезан посреди строки;
- у переписки без напоминаний — «Не напоминал о себе — собеседник отвечал»;
- в отчёте этапа 1 блока нет.

Сверить на глаз с соседним блоком «Ответы оператора по дням»: те же отступы, тот же шрифт.

- [ ] **Шаг 3. Убрать тестовую копию**

```bash
kill $(cat $S/g.pid)
rm -f $S/test.db* $S/g.log $S/g.pid
rm -rf /root/analis/.playwright-mcp /root/analis/.pytest_cache
find /root/analis -name __pycache__ -not -path '*/venv/*' -prune -exec rm -rf {} +
```

Закрыть браузер.

- [ ] **Шаг 4. Ревью и рестарт**

1. Агент-ревьюер смотрит изменённые файлы: `src/reminders.py`, `app/services/report_view.py`, `templates/dashboard.html`, `tests/test_reminders.py`. Замечания исправляются, тесты прогоняются снова.
2. Бэкап БД: `S=/tmp/claude-0/-root-analis/82cb3207-68c4-4f22-b56e-52e0b40c09a6/scratchpad; sqlite3 data/analis.db ".backup $S/before_reminders.db"`. В каждом новом вызове оболочки `S` задавать заново.
3. Убедиться, что у пользователей не идёт работа ИИ:

```bash
sqlite3 -readonly data/analis.db "SELECT (SELECT COUNT(*) FROM analyses WHERE llm_qualitative_json LIKE '%\"status\": \"running\"%' OR outcome_status='running'), (SELECT COUNT(*) FROM llm_group_summaries WHERE status='running'), (SELECT COALESCE(MAX(running),0) FROM regen_jobs), (SELECT COUNT(*) FROM outcome_set_reports WHERE status='running');"
```

Ожидаемо `0|0|0|0`. Если не так — подождать.

4. `systemctl restart analis`, затем `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8012/login` → `200`.
