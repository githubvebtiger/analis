# Кэш и цены — план работ

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- исправить цену чтения кэша у Sonnet 5.5;
- на странице расходов показать, какая доля входных токенов каждого назначения прочитана из кэша.

**Architecture:**
- Правка таблицы цен в `app/services/llm_usage.py`.
- Три новых счётчика в «корзине» отчёта расходов `usage_report` и доля из кэша в `_finish`.
- Новый столбец «Из кэша» в таблице «По назначению» на `/admin/usage`.

**Tech Stack:** Python 3, Jinja2, pytest. Описание: `docs/superpowers/specs/2026-12-19-baza-prodazhnika-i-napominaniya-design.md`, план 3 в «Порядке работ».

**Правила проекта:**
- Проект не в git — перед правкой копия файла `файл.before_cache`.
- Шаблон правится последним и должен работать со старым контекстом.
- Тесты: `cd /root/analis && venv/bin/python -m pytest <файл> -q`.

**Решение по `group` и `compare` (из описания: «решить, оставлять ли отметку»):** оставляем как есть.

- **Сводка группы (`group`).** За всё время записала в кэш ≈ 239 тыс. токенов, прочитала ≈ 49 тыс. Если снять отметку, экономия ≈ 0,25 × 2 $ / млн × 0,24 млн ≈ 0,12 $ за всё время. При этом при пересоздании отчётов сводки идут подряд и читают кэш — снятие отметки сделает эти серии дороже.
- **Сравнение двух переписок (`compare`).** Всего 2 вызова, экономия меньше цента.

Новый столбец «Из кэша» покажет, если это изменится.

---

## Файлы

| Файл | Что делаем |
|---|---|
| `app/services/llm_usage.py` | цена `cache_read` у `claude-sonnet-5-5`; счётчики кэша в `_bucket`/`_add`/`_finish` |
| `templates/admin_usage.html` | столбец «Из кэша» в таблице «По назначению» (строки ~85–106) |
| `tests/test_usage_regen.py` | тесты цены и доли из кэша |

---

### Задача 1. Цена чтения кэша Sonnet 5.5

**Files:**
- Modify: `app/services/llm_usage.py` (`PRICES_PER_MTOK`, строки ~31–40)
- Test: `tests/test_usage_regen.py`

- [ ] **Шаг 1. Тест**

Дописать в `tests/test_usage_regen.py`:

```python
def test_sonnet_5_5_cache_read_price():
    # Скилл claude-api: Sonnet 5.5 — те же цены, что у Sonnet 5, кроме чтения кэша: 0.10 $ за 1 млн
    from app.services.llm_usage import PRICES_PER_MTOK
    assert PRICES_PER_MTOK["claude-sonnet-5-5"]["cache_read"] == pytest.approx(0.10)
    assert PRICES_PER_MTOK["claude-sonnet-5"]["cache_read"] == pytest.approx(0.20)
```

- [ ] **Шаг 2. Тест падает**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_usage_regen.py::test_sonnet_5_5_cache_read_price -q`
Expected: FAIL — `0.2 != 0.1`.

- [ ] **Шаг 3. Правка**

В `PRICES_PER_MTOK`:

```python
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
```

В комментарии над таблицей дописать строку:

```python
# 2026-12-19: чтение кэша Sonnet 5.5 — 0.10 (у Sonnet 5 остаётся 0.20), по скиллу claude-api.
```

- [ ] **Шаг 4. Тесты проходят**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_usage_regen.py -q`
Expected: все PASS. `test_cost_calc` берёт цены из таблицы и не ломается.

Следствие, о котором сказать владельцу: цена каждого вызова считается при показе (`row_cost`), не хранится. Поэтому уже записанные расходы Sonnet и расход месяца в лимите станут чуть меньше — на 0,10 $ за каждый млн прочитанных из кэша токенов. Сейчас это ≈ 0,38 $ за всё время: ≈ 3,76 млн токенов чтения Sonnet 5.5 — разборы, вопросы, исходы, сводки.

---

### Задача 2. Доля входных токенов из кэша по назначениям

**Files:**
- Modify: `app/services/llm_usage.py` (`_bucket`, `_add`, `_finish`, строки ~150–169)
- Modify: `templates/admin_usage.html` (таблица «По назначению»)
- Test: `tests/test_usage_regen.py`

- [ ] **Шаг 1. Тест**

```python
def test_usage_report_cache_share():
    from app.services.llm_usage import usage_report
    now = datetime(2026, 11, 20, 12, 0)
    base = {"model": "claude-sonnet-5-5", "operator_id": 1, "operator_name": "Аня", "output_tokens": 0, "ok": 1}
    rows = [
        {**base, "id": 1, "created_at": "2026-11-20T10:00:00", "purpose": "analysis", "run_id": "a",
         "input_tokens": 100, "cache_creation_tokens": 300, "cache_read_tokens": 600},
        {**base, "id": 2, "created_at": "2026-11-20T10:01:00", "purpose": "group", "run_id": "b",
         "input_tokens": 50, "cache_creation_tokens": 0, "cache_read_tokens": 0},
        {**base, "id": 3, "created_at": "2026-11-20T10:02:00", "purpose": "qa", "run_id": "c",
         "input_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0},
    ]
    by = {p["purpose"]: p for p in usage_report(rows, now)["by_purpose"]}
    assert by["analysis"]["cache_pct"] == 60     # 600 из 100 + 300 + 600
    assert by["group"]["cache_pct"] == 0
    assert by["qa"]["cache_pct"] is None         # входа не было — доли нет
```

- [ ] **Шаг 2. Тест падает**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_usage_regen.py::test_usage_report_cache_share -q`
Expected: FAIL — `KeyError: 'cache_pct'`.

- [ ] **Шаг 3. Правка `llm_usage.py`**

```python
def _bucket() -> dict:
    return {"calls": 0, "errors": 0, "tokens": 0, "cost": 0.0, "priced": 0, "in_plain": 0, "in_write": 0, "in_read": 0}


def _add(b: dict, r: dict) -> None:
    b["calls"] += 1
    b["errors"] += 0 if r.get("ok") else 1
    b["tokens"] += _tokens(r)
    b["in_plain"] += int(r.get("input_tokens") or 0)
    b["in_write"] += int(r.get("cache_creation_tokens") or 0)
    b["in_read"] += int(r.get("cache_read_tokens") or 0)
    c = row_cost(r)
    if c is not None:
        b["cost"] += c
        b["priced"] += 1


def _finish(b: dict) -> dict:
    # Ни одного вызова с известной ценой — цену не показываем («—»), токены остаются
    b["cost"] = round(b["cost"], 4) if b["priced"] else None
    b["unpriced"] = b["calls"] - b["priced"]
    # Доля входных токенов, прочитанных из кэша: видно, где кэш пишется впустую
    total_in = b["in_plain"] + b["in_write"] + b["in_read"]
    b["cache_pct"] = round(b["in_read"] / total_in * 100) if total_in else None
    return b
```

- [ ] **Шаг 4. Тесты проходят**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_usage_regen.py -q`
Expected: все PASS.

- [ ] **Шаг 5. Шаблон `templates/admin_usage.html`**

В таблице «По назначению»:

1. В шапке между «Токенов» и «Стоимость» добавить:

```html
<th class="py-2 pr-3 text-right" title="Какая часть входных токенов прочитана из кэша — такие токены в 10–20 раз дешевле. Низкая доля у частых вызовов значит, что кэш пишется впустую">Из кэша</th>
```

2. В строке `{% for p in r.by_purpose %}` между ячейкой токенов и ячейкой стоимости добавить ячейку. Проверка `is defined` нужна для старого контекста, до рестарта: тогда `p.cache_pct` нет, и ячейка показывает «—».

```html
<td class="py-2 pr-3 text-right num-col">{% if p.cache_pct is defined and p.cache_pct is not none %}{{ p.cache_pct }}%{% else %}—{% endif %}</td>
```

3. В пустой строке `colspan="4"` заменить на `colspan="5"`.

- [ ] **Шаг 6. Тест страницы**

В `test_admin_pages_render_and_forbidden_for_operator` после проверки `"Расходы ИИ" in r.text` добавить:

```python
    assert "Из кэша" in r.text
```

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_usage_regen.py -q`
Expected: все PASS.

---

### Задача 3. Проверка и выкатка

- [ ] **Шаг 1.** Полный прогон: `cd /root/analis && timeout 600 venv/bin/python -m pytest tests -q -x`. Expected: все PASS.
- [ ] **Шаг 2.** Тестовая копия сайта, как в плане 1, задача 4, шаги 1–3. Открыть `/admin/usage` под shotadmin на 1512×950 и проверить:
  - столбец «Из кэша» на месте;
  - доли совпадают с запросом ниже. Таблица считает только последние 30 дней. На 19.12 ожидалось: разбор ≈ 64%, сводка ≈ 14%, исход ≈ 9%, вопросы ≈ 75%, сравнение 0%. За всё время было бы 53% и 5%, это нормально.

```bash
sqlite3 $S/test.db "SELECT purpose, ROUND(100.0*SUM(cache_read_tokens)/NULLIF(SUM(input_tokens+cache_creation_tokens+cache_read_tokens),0)) FROM llm_usage WHERE ts >= datetime('now','-30 days') GROUP BY purpose;"
```

  Если формат `ts` в `llm_usage` другой, взять окно так же, как `usage_report` (переменная `d30`).

  Затем убрать копию.
- [ ] **Шаг 3.** Агент-ревьюер, бэкап БД, проверка, что работа ИИ не идёт, `systemctl restart analis`, `/login` → 200. Всё как в плане 1, задача 4, шаг 4. Ревьюеру дать `app/services/llm_usage.py`, `templates/admin_usage.html`, `tests/test_usage_regen.py`. В итоге сказать владельцу: кэш у сравнений оставлен как есть, без флага выключения. Это отступление от описания, причина — 2 вызова и экономия ≈ 0,12 $.
