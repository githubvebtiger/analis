# База продажника — план работ

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Отдельная страница на каждого продажника: что исправилось, что повторяется и что стало хуже от загрузки к загрузке.
- Отметки по каждой переписке ставит ИИ (Opus 5.5) двумя запросами: разметка и независимая проверка.
- Цифры и статусы считает код при открытии страницы.

**Architecture:**
- `seller_taxonomy.py` — список пунктов.
- `seller_tags.py` — разметка: запросы, проверка цитат, сведение двух ответов, очередь с захватом в БД, пульс.
- `seller_base.py` — чистые расчёты долей и статусов.
- `seller_notes.py` — вывод ИИ по загрузке.
- `routers/sellers.py` — страницы `/sellers` и `/sellers/{id}`.
- Хранение — три новые таблицы и столбец `users.seller_base`.
- Разметка запускается после разбора переписки — из обёртки, через которую сохраняются все разборы.

**Tech Stack:** Python 3, FastAPI + Jinja2, SQLite (WAL), httpx к API Anthropic, pytest.

**Описание:** `docs/superpowers/specs/2026-12-19-baza-prodazhnika-i-napominaniya-design.md`, часть 2. Читать целиком перед началом.

**Зависимость:** сначала выполнен план 1 (`docs/superpowers/plans/2026-12-19-napominaniya.md`) — нужен `src/reminders.py`.

---

## Правила проекта (на всех шагах)

- **Не git.** Шагов «commit» нет. Перед первой правкой каждого существующего файла — копия `файл.before_seller`.
- **Шаблоны.** `templates/*.html` на рабочем сайте подхватываются сразу при сохранении, Python — только после рестарта.
  - Новые шаблоны можно создавать когда угодно.
  - Правки **существующих** шаблонов (`base.html`, `dashboard.html`, `_admin_operator.html`, `admin_operators.html`) — в последней задаче, после рестарта.
  - В существующих шаблонах всё новое — через проверку `is defined`.
- **Платные вызовы.** В тестах ИИ всегда подменяется заглушкой: `ANTHROPIC_API_KEY` пуст в `tests/conftest.py`. Никаких платных запусков на рабочей базе — разовую сборку нажимает владелец.
- **Тексты для людей** — по-русски, без кодов и английского, в `app/errors.py`.
- **Тесты:** `cd /root/analis && venv/bin/python -m pytest <файл> -q`.
- **Дизайн новых страниц** — как «Внимание» (`templates/attention.html`) и «Все анализы» (`templates/analyses.html`):
  - шапка: заголовок и подпись слева, управление справа;
  - карточка таблицы: `bg-white border border-slate-200 rounded-2xl overflow-hidden`, `thead tr border-b bg-slate-50`, ячейки `px-5 py-4`;
  - текст 15–16px;
  - классов `border-y` в `static/app.css` нет. Новые Tailwind-классы требуют `deploy/build_css.sh`, поэтому стили новых страниц — во встроенном `<style>`.

---

## Файлы

| Файл | Ответственность |
|---|---|
| `app/services/ai_auto.py` (новый) | `auto_ai()` — включён ли автозапуск ИИ (переезжает из `routers/upload.py`) |
| `app/services/seller_taxonomy.py` (новый) | пункты справочника, версии, правило «повода не было» от кода |
| `app/services/seller_tags.py` (новый) | разметка одной переписки: запросы, проверка цитат, сведение; очередь, захват, пульс; `after_analysis` |
| `app/services/seller_base.py` (новый) | итог по пункту (ручная > код > ИИ), доли, статусы, данные страниц |
| `app/services/seller_notes.py` (новый) | вывод ИИ по загрузке: готовность, захват, запрос |
| `app/routers/sellers.py` (новый) | `/sellers`, `/sellers/{id}`, ручная правка, «Разметить», ход, разовая сборка, «Обновить вывод» |
| `templates/sellers.html`, `templates/seller_base.html` (новые) | страницы |
| `app/db.py` | таблицы, столбец `users.seller_base`, функции разметки и выводов, очистка в трёх `delete_*` |
| `app/services/llm_analysis.py` | `_call_json_output`: `user` списком блоков, параметр `effort` |
| `app/services/ai_jobs.py` | обёртка `_save_chat_analysis` → `after_analysis` |
| `app/services/llm_usage.py` | назначения `seller_tag`, `seller_check`, `seller_note` |
| `app/errors.py` | новые тексты |
| `app/web.py` | `can_see_seller_base(user)` и глобальная функция шаблонов |
| `app/routers/admin.py` | переключатель галочки |
| `app/main.py` | подключить роутер |
| `templates/base.html`, `dashboard.html`, `_admin_operator.html`, `admin_operators.html` | меню, ссылки, переключатель — **последними** |
| `tests/test_seller_taxonomy.py`, `test_seller_tags.py`, `test_seller_base.py`, `test_seller_notes.py`, `test_seller_pages.py` (новые) | тесты |

---

### Задача 1. Тексты ошибок, назначения расходов, `auto_ai`

**Files:**
- Modify: `app/errors.py` (в конец блока строк `OUTCOME_*`, ~строка 178)
- Modify: `app/services/llm_usage.py:18-29`
- Create: `app/services/ai_auto.py`
- Modify: `app/routers/upload.py:85-87`
- Test: `tests/test_seller_taxonomy.py`

- [ ] **Шаг 1. Тест**

Создать `tests/test_seller_taxonomy.py`:

```python
"""Справочник базы продажника и служебные мелочи вокруг него."""


def test_purposes_registered():
    from app.services.llm_usage import PURPOSES, PURPOSE_RU
    for p in ("seller_tag", "seller_check", "seller_note"):
        assert p in PURPOSES and PURPOSE_RU[p]


def test_auto_ai_moved_and_upload_uses_it(monkeypatch):
    from app.services import ai_auto
    from app.routers import upload
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert ai_auto.auto_ai() is True and upload._auto_ai() is True
    monkeypatch.setenv("AI_AUTO_BLOCKS", "off")
    assert ai_auto.auto_ai() is False and upload._auto_ai() is False
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert ai_auto.auto_ai() is False


def test_seller_errors_are_plain_russian():
    from app import errors
    for name in ("SELLER_TAG_INTERRUPTED", "SELLER_BUDGET_OVER", "SELLER_NO_MESSAGES", "SELLER_TAXONOMY_UPDATED",
                 "SELLER_NO_ACCESS", "SELLER_NOT_FOUND", "SELLER_BUSY", "SELLER_NOTHING", "SELLER_NOTE_NOTHING"):
        text = getattr(errors, name)
        assert text and not any(c.isascii() and c.isalpha() for c in text), name
```

- [ ] **Шаг 2. Тест падает**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_seller_taxonomy.py -q`
Expected: FAIL.

- [ ] **Шаг 3. Реализация**

`app/errors.py` — после `ONLY_MAIN_ADMIN`:

```python

# ── База продажника (services/seller_tags.py, seller_notes.py) ───────────────
SELLER_TAG_INTERRUPTED = "Разметка прервалась (сервис перезапускали) — нажмите «Повторить»."
SELLER_BUDGET_OVER = "Разметка не запущена: превышен лимит расходов на ИИ за месяц."
SELLER_NO_MESSAGES = "В переписке нет сообщений — размечать нечего."
SELLER_TAXONOMY_UPDATED = "Справочник ошибок и сильных сторон обновился — {n} можно разметить заново."
SELLER_NO_ACCESS = "Базу продажников видят главный администратор и администраторы, которым дали к ней доступ."
SELLER_NOT_FOUND = "Такого продажника нет: возможно, его удалили или у него нет переписок этапа 2."
SELLER_BUSY = "Разметка уже идёт — обновите страницу через пару минут."
SELLER_NOTHING = "Размечать нечего — все переписки с текстом уже размечены."
SELLER_NOTE_NOTHING = "Писать вывод пока не по чему — сначала нужны размеченные переписки."
```

`app/services/llm_usage.py`:

```python
PURPOSES = ("analysis", "block3", "group", "qa", "compare", "conclusions", "outcome", "outcome_set",
            "seller_tag", "seller_check", "seller_note", "other")
```

И в `PURPOSE_RU` перед `"other"`:

```python
    "seller_tag": "База продажника: разметка",
    "seller_check": "База продажника: проверка",
    "seller_note": "База продажника: вывод",
```

Создать `app/services/ai_auto.py`:

```python
"""Включён ли автоматический запуск ИИ после загрузки (AI_AUTO_BLOCKS и ключ API).

Отдельный модуль без зависимостей: его зовут и роутер загрузки, и фоновые сервисы
(разметка базы продажника) — импорт роутера из сервиса замкнул бы импорты по кругу."""
import os


def auto_ai() -> bool:
    auto = os.getenv("AI_AUTO_BLOCKS", "1").strip().lower() not in ("0", "false", "no", "off")
    return auto and bool(os.environ.get("ANTHROPIC_API_KEY"))
```

`app/routers/upload.py`: тело `_auto_ai` заменить на `return auto_ai()`, вверху добавить `from app.services.ai_auto import auto_ai`.

- [ ] **Шаг 4. Тесты проходят**

Run: `cd /root/analis && venv/bin/python -m pytest tests/test_seller_taxonomy.py tests/test_usage_regen.py -q`
Expected: PASS.

---

### Задача 2. Справочник `seller_taxonomy.py`

**Files:**
- Create: `app/services/seller_taxonomy.py`
- Test: `tests/test_seller_taxonomy.py`

- [ ] **Шаг 1. Тесты — дописать в `tests/test_seller_taxonomy.py`**

```python
from app.services import seller_taxonomy as T


def test_items_shape():
    codes = [i["code"] for i in T.ITEMS]
    assert len(codes) == len(set(codes)) == 22
    assert len(T.ERRORS) == 14 and len(T.STRENGTHS) == 8
    assert "e_reminders" in T.BY_CODE and "e_reminders" not in T.AI_CODES
    assert len(T.AI_CODES) == 21
    for i in T.ITEMS:
        assert i["kind"] in ("error", "strength") and i["section"] in T.SECTIONS
        assert i["title"] and isinstance(i["v"], int) and i["v"] >= 1
        assert i["code"] == "e_reminders" or i["desc"]


def test_code_na_by_phases_and_interim():
    # Дошли до Ф4 и проиграли её — Ф4-ошибки возможны
    assert T.code_na({"reached": 4, "f4": {"status": "failed"}}, interim=False) == set()
    # До Ф4 не дошли — Ф4-пункты и «оставил повод» без повода; «принял нет» — нет (бывает в Ф3)
    na = T.code_na({"reached": 3}, interim=False)
    assert na == {"e_direct_offer", "e_pushes", "e_devalues", "s_hook_back"}
    assert T.code_na(None, interim=False) == na                      # фаз нет — как не дошли
    # Переписка ещё идёт — финала не было
    na_i = T.code_na({"reached": 4}, interim=True)
    assert na_i == {"e_direct_offer", "e_pushes", "e_devalues", "e_dry_end", "s_accepts_no", "s_hook_back"}


def test_system_block_is_stable():
    a, b = T.taxonomy_text(), T.taxonomy_text()
    assert a == b and "e_goals" in a and "e_reminders" not in a
```

- [ ] **Шаг 2. Тесты падают** — `venv/bin/python -m pytest tests/test_seller_taxonomy.py -q` → FAIL, `ImportError`.

- [ ] **Шаг 3. Реализация — создать `app/services/seller_taxonomy.py`**

```python
"""Справочник базы продажника: ошибки и сильные стороны, по которым размечается каждая переписка.

Поменяли описание пункта — поднимите его v (и TAXONOMY_VERSION): отметки по старой версии
пункта остаются видны, но статус по нему между загрузками с разными версиями не ставится.
Описания сверены с PHASE_GOALS и поправками для продажника в qual_prompts.py (2026-12-19).
"""
from __future__ import annotations

from typing import Dict, List, Optional, Set

TAXONOMY_VERSION = 1
SECTIONS = ("f2", "f3", "f4", "talk", "strength")
SECTION_LABELS = {"f2": "Ф2 — доверие и цели", "f3": "Ф3 — возражения", "f4": "Ф4 — желание купить",
                  "talk": "Общение", "strength": "Сильные стороны"}

ITEMS: List[Dict] = [
    # ── Ошибки Ф2 ──
    {"code": "e_goals", "kind": "error", "section": "f2", "v": 1,
     "title": "Ни разу не спросил о целях и деньгах на жизнь",
     "desc": "За всю переписку оператор ни разу не спросил собеседника о целях, планах или деньгах на жизнь, "
             "и собеседник сам о них не рассказал.",
     "not": "Оператор спросил нативно, даже если собеседник не ответил; собеседник сам рассказал о деньгах "
            "или целях. Не пиши «так и не выяснил, зачем ему деньги» — ответ собеседника не условие."},
    {"code": "e_interrogation", "kind": "error", "section": "f2", "v": 1,
     "title": "Допрос: вопросы подряд, в лоб про работу и доход",
     "desc": "Несколько вопросов подряд без рассказа о себе и без отклика на ответы; вопросы о работе "
             "и доходе в лоб, как анкета.",
     "not": "Вопрос о зарплате вместе со своей цифрой в первых сообщениях; «сколько нужно для комфортной "
            "жизни» — вопрос сценария; вопросы, между которыми был рассказ о себе или ответ собеседника; "
            "уточнения по возражению и «глянь, что думаешь?» в Ф3."},
    {"code": "e_early_purchase", "kind": "error", "section": "f2", "v": 1,
     "title": "Рассказ о покупке при холодном контакте",
     "desc": "Оператор рассказывает о покупке инсайда, когда контакт ещё холодный: доверия нет, "
             "о себе почти ничего не рассказано.",
     "not": "Рассказ о своей покупке после того, как контакт завязался, — стандарт сценария. "
            "Осторожность в рассказе о своём результате — норма."},
    # ── Ошибки Ф3 ──
    {"code": "e_no_argument", "kind": "error", "section": "f3", "v": 1,
     "title": "Возражение без довода по сути",
     "desc": "Собеседник высказал сомнение или возражение, а оператор не привёл довода по сути: ушёл в сторону, "
             "ответил встречным вопросом, формально согласился.",
     "not": "Практический вопрос («сколько стоит», «как вывести», налоги) — интерес, а не возражение; "
            "на серию сомнений достаточно ответить на главное; довод был в следующих сообщениях по той же теме. "
            "«Не интересно» — возражение Ф3."},
    {"code": "e_argues", "kind": "error", "section": "f3", "v": 1,
     "title": "Не признал опасение, спорит в лоб",
     "desc": "Оператор не признал опасение собеседника и спорит с ним в лоб, переубеждает, обесценивает его страх.",
     "not": ""},
    {"code": "e_drops_topic", "kind": "error", "section": "f3", "v": 1,
     "title": "Ушёл от темы при первом сомнении",
     "desc": "При первом же сомнении собеседника оператор бросил тему инсайда и больше к ней не вернулся.",
     "not": "Оператор сменил тему, а позже нативно вернулся к ней."},
    # ── Ошибки Ф4 ──
    {"code": "e_direct_offer", "kind": "error", "section": "f4", "v": 1,
     "title": "Прямо предлагает купить, уговаривает",
     "desc": "Оператор прямо предлагает собеседнику купить, уговаривает, продаёт в лоб — вместо того чтобы "
             "собеседник сам захотел.",
     "not": "Ответ на прямой вопрос собеседника, как купить."},
    {"code": "e_pushes", "kind": "error", "section": "f4", "v": 1,
     "title": "Дожимает после отказа, давит в финале",
     "desc": "Собеседник отказался или сказал, что подумает, а оператор продолжает дожимать, торопит, давит.",
     "not": ""},
    {"code": "e_devalues", "kind": "error", "section": "f4", "v": 1,
     "title": "Сам обесценил тему покупки или свернул её",
     "desc": "Оператор сам обесценил тему покупки («да это всё ерунда», «мне и так норм») или сам её свернул.",
     "not": "Оператор свернул весь разговор — это «Сухо свернул или сам оборвал разговор»."},
    # ── Ошибки общения ──
    {"code": "e_missed_signal", "kind": "error", "section": "talk", "v": 1,
     "title": "Прошёл мимо сигнала или вопроса собеседника",
     "desc": "Собеседник задал вопрос, поделился важным (проблема, переживание, деньги), а оператор прошёл мимо.",
     "not": "Возражение по теме — это «Возражение без довода по сути»; «не спросил о деньгах» — это "
            "«Ни разу не спросил о целях»; мелочи («как дела», фото); ответ по теме хоть как-то."},
    {"code": "e_templates", "kind": "error", "section": "talk", "v": 1,
     "title": "Шлёт заготовки вместо своего текста",
     "desc": "Оператор отвечает шаблонными заготовками, которые не связаны с тем, что написал собеседник.",
     "not": "Вопросы сценария Ф2 и шаги скрипта — заготовки по замыслу, не ошибка."},
    {"code": "e_legend", "kind": "error", "section": "talk", "v": 1,
     "title": "Ломает легенду",
     "desc": "Оператор противоречит своей легенде: путает факты о себе, возрасте, работе, семье, своём опыте.",
     "not": "Осторожность в рассказе о своём результате — норма."},
    {"code": "e_dry_end", "kind": "error", "section": "talk", "v": 1,
     "title": "Сухо свернул или сам оборвал весь разговор",
     "desc": "Оператор сам сухо закончил весь разговор или оборвал его, не оставив тепла.",
     "not": "Свернул только тему покупки — это «Сам обесценил тему покупки или свернул её»."},
    {"code": "e_reminders", "kind": "error", "section": "talk", "v": 1,
     "title": "Слишком частые напоминания", "desc": "", "not": ""},   # без ИИ — из src/reminders.py
    # ── Сильные стороны ──
    {"code": "s_warm", "kind": "strength", "section": "strength", "v": 1,
     "title": "Тёплый живой тон, пишет своими словами",
     "desc": "Оператор пишет тепло, живо, своими словами, как человек, а не скрипт.", "not": ""},
    {"code": "s_goals_native", "kind": "strength", "section": "strength", "v": 1,
     "title": "Нативно вывел на цели через рассказ о себе",
     "desc": "Оператор рассказал о себе и через это нативно вывел собеседника на разговор о целях и деньгах.", "not": ""},
    {"code": "s_objection", "kind": "strength", "section": "strength", "v": 1,
     "title": "Отработал возражение доводом по сути",
     "desc": "На сомнение собеседника оператор признал опасение и привёл довод по сути из фактов переписки.", "not": ""},
    {"code": "s_story", "kind": "strength", "section": "strength", "v": 1,
     "title": "Живо рассказал свой опыт: покупка, переживания, результат",
     "desc": "Оператор живо, с деталями рассказал о своей покупке, сомнениях и результате.", "not": ""},
    {"code": "s_responsive", "kind": "strength", "section": "strength", "v": 1,
     "title": "Откликается на слова собеседника, помнит детали",
     "desc": "Оператор откликается на то, что написал собеседник, возвращается к его деталям.", "not": ""},
    {"code": "s_accepts_no", "kind": "strength", "section": "strength", "v": 1,
     "title": "Спокойно принял «нет», сохранил контакт",
     "desc": "На отказ или сомнение оператор спокойно принял позицию собеседника и сохранил тёплый контакт.", "not": ""},
    {"code": "s_hook_back", "kind": "strength", "section": "strength", "v": 1,
     "title": "Оставил повод вернуться к теме",
     "desc": "Оператор оставил естественный повод вернуться к теме покупки позже.", "not": ""},
    {"code": "s_legend", "kind": "strength", "section": "strength", "v": 1,
     "title": "Держит легенду цельно",
     "desc": "Оператор держит легенду цельно: факты о себе не противоречат друг другу по всей переписке.", "not": ""},
]

BY_CODE: Dict[str, Dict] = {i["code"]: i for i in ITEMS}
ERRORS = [i for i in ITEMS if i["kind"] == "error"]
STRENGTHS = [i for i in ITEMS if i["kind"] == "strength"]
AI_CODES = [i["code"] for i in ITEMS if i["code"] != "e_reminders"]
F4_ITEMS = {"e_direct_offer", "e_pushes", "e_devalues"}
NA_NOT_REACHED_F4 = F4_ITEMS | {"s_hook_back"}
NA_INTERIM = F4_ITEMS | {"e_dry_end", "s_accepts_no", "s_hook_back"}


def code_na(phases: Optional[dict], interim: bool) -> Set[str]:
    """Пункты, у которых «повода не было», — решает код, не ИИ.
    Смотрим «дошли до Ф4» (reached), а не «Ф4 выполнена»: при Ф4 failed ошибки Ф4 как раз возможны."""
    out: Set[str] = set()
    reached = (phases or {}).get("reached") if isinstance(phases, dict) else None
    if not isinstance(reached, int) or reached < 4:
        out |= NA_NOT_REACHED_F4
    if interim:
        out |= NA_INTERIM
    return out


def taxonomy_text() -> str:
    """Справочник для системного промпта: фиксированный порядок, без дат — кэш не сбивается."""
    lines = []
    for sec in SECTIONS:
        items = [i for i in ITEMS if i["section"] == sec and i["code"] in AI_CODES]
        lines.append(f"\n## {SECTION_LABELS[sec]}")
        for i in items:
            lines.append(f"- {i['code']} — {i['title']}. {i['desc']}" + (f" Не считается: {i['not']}" if i["not"] else ""))
    return "\n".join(lines).strip()
```

- [ ] **Шаг 4. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_taxonomy.py -q` → PASS.

- [ ] **Шаг 5. Сверка с правилами продажника (ручной шаг, отдельный агент-проверяющий)**

Прочитать в `app/services/qual_prompts.py` весь блок `PHASE_GOALS` (с ~486) и `PHASES_STAGE2` (с ~610), включая поправки для продажника. Отдельно — `_seller_rules` (~403): у продажника нет замечаний к балансу «вопросы ↔ рассказ о себе» (`_BALANCE_SOFT` → «замечаний к balance нет»). Ни один пункт справочника не должен ставить ошибку за этот баланс. Если такой есть, поправить его `desc`/`not` и добавить строку об этом в `SYSTEM` (задача 5). Рубрику 0–10 (`_RUBRIC_SELLER`) в `SYSTEM` разметки не добавлять — она про оценки, а не про пункты. Сравнить с `desc` и `not` каждого пункта. Найденные противоречия исправить в описаниях — в этой версии справочника `v` остаётся 1, потому что разметки ещё не было. Записать, что сверено, в docstring модуля.

---

### Задача 3. Хранение: таблицы, столбец, функции `db`

**Files:**
- Modify: `app/db.py` — схема в `init_db` (рядом с `outcome_set_reports`, ~строка 290), миграция `users` (~401), новые функции в конец файла, очистка в `delete_analysis` (~1344), `delete_batch` (~1373), `delete_operator` (~1402)
- Test: `tests/test_seller_tags.py`

- [ ] **Шаг 1. Тесты — создать `tests/test_seller_tags.py`**

```python
"""Разметка базы продажника: хранение, захват, сведение ответов ИИ (ИИ — заглушка, платных вызовов нет)."""
import json

import pytest


def _seller_chat(text=None, stage=2, uploaded_by=None, batch=None, interim=0, phases=None, operator_id=None,
                 created_at=None):
    """Переписка продажника с разбором ИИ (фазы — в llm_qualitative_json). → analysis_id.
    operator_id — тот же продажник, что у другой переписки; created_at — порядок загрузок в ленте."""
    from tests.test_features_nov import _uniq   # первым: импорт приложения создаёт тестовую БД
    from app.db import ensure_operator, get_conn, init_db, save_analysis, save_chat, save_llm_qualitative
    init_db()
    op = operator_id or ensure_operator(_uniq("sb_op"))
    name = _uniq("Клиент")
    text = text or f"Переписка: Оператор ↔ {name}\n\n[01.10 10:00] Оператор: привет\n[01.10 10:05] {name}: привет"
    chat_id = save_chat(op, name, f"{name}.pdf", 2, 2, {"transcript": text})
    aid = save_analysis(chat_id, op, 2, 2, {}, {}, {}, full_analysis={"results": [{"chat": {"client_name": name}}]},
                        stage=stage, uploaded_by=uploaded_by, batch_id=batch or _uniq("b"), interim=interim)
    save_llm_qualitative(aid, "md", "m", data={"phases": phases or {"reached": 3}, "scale": 2, "overall": 7.0})
    if created_at:
        conn = get_conn()
        conn.execute("UPDATE analyses SET created_at = ? WHERE id = ?", (created_at, aid))
        conn.commit()
        conn.close()
    return aid


def test_migration_sets_seller_base_for_admins_with_own_stage2_uploads():
    """Галочка при миграции: у админа со своими загрузками этапа 2 — есть; у админа без них и у оператора — нет."""
    from tests.test_features_nov import _uniq
    from app.db import create_user, ensure_operator, get_conn, get_user_by_id, init_db, save_analysis, save_chat
    init_db()
    op = ensure_operator(_uniq("mig_op"))
    a_with = create_user(_uniq("mig_a1"), "user-pass-12345", role="admin", operator_id=op)
    a_without = create_user(_uniq("mig_a2"), "user-pass-12345", role="admin", operator_id=op)
    a_stage1 = create_user(_uniq("mig_a3"), "user-pass-12345", role="admin", operator_id=op)
    oper = create_user(_uniq("mig_o"), "user-pass-12345", role="operator", operator_id=op)
    for uid, stage in ((a_with, 2), (a_stage1, 1), (oper, 2)):
        chat = save_chat(op, _uniq("К"), "k.pdf", 2, 2, {"transcript": "x"})
        save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=stage, uploaded_by=uid)
    conn = get_conn()
    conn.execute("ALTER TABLE users DROP COLUMN seller_base")        # как на рабочей БД до выкатки (SQLite 3.40)
    conn.commit()
    conn.close()
    init_db()
    got = {uid: get_user_by_id(uid)["seller_base"] for uid in (a_with, a_without, a_stage1, oper)}
    assert got == {a_with: 1, a_without: 0, a_stage1: 0, oper: 0}


def test_tables_and_user_column_exist():
    from app.db import get_conn, init_db
    init_db()
    conn = get_conn()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    conn.close()
    assert {"seller_tags", "seller_tag_overrides", "seller_base_notes"} <= tables
    assert "seller_base" in cols


def test_claim_is_exclusive_and_save_clears_status():
    from app import db
    aid = _seller_chat()
    t1 = db.claim_seller_tag(aid)
    assert t1 and db.claim_seller_tag(aid) is None                 # второй захват живого — нельзя
    assert db.touch_seller_tag(aid, t1) is not None
    db.save_seller_tag(aid, t1, {"src": "s", "result": {"s_warm": {"state": "yes"}}, "raw": {}, "phases": {"reached": 3},
                                 "model": "claude-opus-5-5"})
    row = db.get_seller_tags([aid])[aid]
    assert row["status"] == "done" and json.loads(row["result_json"])["s_warm"]["state"] == "yes"
    assert db.touch_seller_tag(aid, t1) is None                     # захват снят — чужой метки нет


def test_dead_claim_is_taken_over(monkeypatch):
    from app import db
    aid = _seller_chat()
    t1 = db.claim_seller_tag(aid)
    conn = db.get_conn()
    conn.execute("UPDATE seller_tags SET pulse_at = '2000-01-01T00:00:00' WHERE analysis_id = ?", (aid,))
    conn.commit()
    conn.close()
    t2 = db.claim_seller_tag(aid)
    assert t2 and t2 != t1 and db.touch_seller_tag(aid, t1) is None


def test_overrides_roundtrip():
    from app import db
    aid = _seller_chat()
    db.set_seller_override(aid, "e_goals", "yes", 1)
    db.set_seller_override(aid, "s_warm", "na", 1)
    assert db.get_seller_overrides([aid])[aid] == {"e_goals": "yes", "s_warm": "na"}
    db.set_seller_override(aid, "e_goals", None, 1)                # None — вернуть «как решил ИИ»
    assert db.get_seller_overrides([aid])[aid] == {"s_warm": "na"}


def test_deletes_clean_all_three_tables():
    from app import db
    a1 = _seller_chat()
    a = db.get_analysis_by_id(a1)
    db.save_seller_tag(a1, None, {"src": "s", "result": {}, "raw": {}, "phases": {}, "model": "m"})
    db.set_seller_override(a1, "e_goals", "yes", 1)
    db.claim_seller_note(a["operator_id"], a["batch_id"])
    db.delete_batch(a1)
    conn = db.get_conn()
    n = [conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} = ?", (v,)).fetchone()[0]
         for t, c, v in (("seller_tags", "analysis_id", a1), ("seller_tag_overrides", "analysis_id", a1),
                         ("seller_base_notes", "batch_id", a["batch_id"]))]
    conn.close()
    assert n == [0, 0, 0]
    a2 = _seller_chat()
    db.save_seller_tag(a2, None, {"src": "s", "result": {}, "raw": {}, "phases": {}, "model": "m"})
    db.delete_analysis(a2)
    assert a2 not in db.get_seller_tags([a2])
    a3 = _seller_chat()
    op3 = db.get_analysis_by_id(a3)["operator_id"]
    db.save_seller_tag(a3, None, {"src": "s", "result": {}, "raw": {}, "phases": {}, "model": "m"})
    db.claim_seller_note(op3, "x")
    db.delete_operator(op3)
    assert a3 not in db.get_seller_tags([a3]) and db.get_seller_notes(op3) == {}
```

- [ ] **Шаг 2. Тесты падают** — `venv/bin/python -m pytest tests/test_seller_tags.py -q` → FAIL.

- [ ] **Шаг 3. Схема в `init_db`**

В большой `executescript` рядом с `outcome_set_reports` добавить три `CREATE TABLE IF NOT EXISTS` из описания (раздел «Хранение»). Столбцы:
- `seller_tags`: `analysis_id INTEGER PRIMARY KEY`, `status`, `src`, `phases_json`, `result_json`, `raw_json`, `model`, `error`, `tries INTEGER DEFAULT 0`, `owner`, `claim`, `pulse_at`, `started_at`, `finished_at`. Метка захвата — `claim`, как `outcome_claim`;
- `seller_tag_overrides`: `analysis_id`, `code`, `state`, `user_id`, `at`, `PRIMARY KEY (analysis_id, code)`;
- `seller_base_notes`: `operator_id`, `batch_id`, `status`, `src`, `prev_batch_id`, `result_json`, `model`, `error`, `owner`, `claim`, `pulse_at`, `created_at`, `PRIMARY KEY (operator_id, batch_id)`.

Миграция `users` — там, где `PRAGMA table_info(users)` (~401). Код `{r[1] for r in cur.fetchall()}` уже есть, ниже дописать:

```python
        if "seller_base" not in user_cols:
            try:
                cur.execute("ALTER TABLE users ADD COLUMN seller_base INTEGER DEFAULT 0")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
            else:
                # Доступ к базе продажника сразу у админов, которые сами загружали переписки продажников
                cur.execute("UPDATE users SET seller_base = 1 WHERE role = 'admin' AND operator_id IS NOT NULL "
                            "AND id IN (SELECT DISTINCT uploaded_by FROM analyses "
                            "WHERE COALESCE(stage, 2) = 2 AND uploaded_by IS NOT NULL)")
```

Имя множества столбцов сверить с кодом на месте: если оно не `user_cols`, взять существующее.

- [ ] **Шаг 4. Функции в конец `app/db.py`**

```python
# ---------------------------------------------------------------------------
# База продажника (services/seller_tags.py, seller_notes.py)
# ---------------------------------------------------------------------------

def _seller_dead(owner: Optional[str], pulse_at: Optional[str]) -> bool:
    """'running', который никто не ведёт: процесс-владелец умер или пульса нет дольше LLM_STALE_MINUTES."""
    if owner_alive(owner) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (pulse_at or "") < stale


def claim_seller_tag(analysis_id: int) -> Optional[str]:
    """Занять разметку переписки → метка захвата или None (уже идёт живая разметка).
    Мёртвый захват перехватывается с новой меткой: у прежнего владельца touch вернёт None."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM seller_tags WHERE analysis_id = ?",
                           (int(analysis_id),)).fetchone()
        if row and row["status"] in ("running", "queued") and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        conn.execute("""INSERT INTO seller_tags (analysis_id, status, owner, claim, pulse_at, started_at, error, tries)
                        VALUES (?, 'queued', ?, ?, ?, ?, NULL, 0)
                        ON CONFLICT(analysis_id) DO UPDATE SET status = 'queued', owner = excluded.owner,
                          claim = excluded.claim, pulse_at = excluded.pulse_at, started_at = excluded.started_at,
                          error = NULL""",
                     (int(analysis_id), PROCESS_OWNER, token, now, now))
        return token


def touch_seller_tag(analysis_id: int, token: str) -> Optional[str]:
    """Пульс и переход queued → running. → отметка текста (text_stamp) или None: захват не наш."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT t.status, t.claim, a.created_at, a.text_updated_at FROM seller_tags t "
                           "JOIN analyses a ON a.id = t.analysis_id WHERE t.analysis_id = ?",
                           (int(analysis_id),)).fetchone()
        if not row or row["status"] not in ("queued", "running") or not token or row["claim"] != token:
            return None
        conn.execute("UPDATE seller_tags SET status = 'running', pulse_at = ?, tries = tries + 1 WHERE analysis_id = ?",
                     (datetime.now().isoformat(), int(analysis_id)))
        return text_stamp(dict(row))


def pulse_seller_tag(analysis_id: int, token: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET pulse_at = ? WHERE analysis_id = ? AND claim = ?",
                     (datetime.now().isoformat(), int(analysis_id), token))


def save_seller_tag(analysis_id: int, token: Optional[str], data: dict) -> None:
    """Результат разметки (оплачен — пишем всегда). data: src, result, raw, phases, model.
    Статус снимается, только если захват наш (или token не дан)."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("""INSERT INTO seller_tags (analysis_id, status, src, phases_json, result_json, raw_json, model,
                          error, finished_at) VALUES (?, 'done', ?, ?, ?, ?, ?, NULL, ?)
                        ON CONFLICT(analysis_id) DO UPDATE SET src = excluded.src, phases_json = excluded.phases_json,
                          result_json = excluded.result_json, raw_json = excluded.raw_json, model = excluded.model,
                          finished_at = excluded.finished_at""",
                     (int(analysis_id), data.get("src"), json.dumps(data.get("phases"), ensure_ascii=False),
                      json.dumps(data.get("result"), ensure_ascii=False), json.dumps(data.get("raw"), ensure_ascii=False),
                      data.get("model"), now))
        conn.execute("UPDATE seller_tags SET status = 'done', error = NULL, owner = NULL, claim = NULL "
                     "WHERE analysis_id = ? AND (? IS NULL OR claim = ?)", (int(analysis_id), token, token))


def fail_seller_tag(analysis_id: int, error: str, token: Optional[str]) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET status = 'error', error = ?, owner = NULL, claim = NULL, finished_at = ? "
                     "WHERE analysis_id = ? AND (? IS NULL OR claim = ?)",
                     (error, datetime.now().isoformat(), int(analysis_id), token, token))


def release_seller_tag(analysis_id: int, token: str) -> None:
    """Снять свой захват без результата (задача не стартовала, лимит): прежний результат, если был, остаётся."""
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET status = CASE WHEN result_json IS NULL THEN NULL ELSE 'done' END, "
                     "owner = NULL, claim = NULL WHERE analysis_id = ? AND claim = ?", (int(analysis_id), token))


def get_seller_tags(analysis_ids: List[int]) -> Dict[int, Dict]:
    ids = [int(i) for i in analysis_ids]
    if not ids:
        return {}
    with _db() as conn:
        rows = conn.execute(f"SELECT * FROM seller_tags WHERE analysis_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        d["dead"] = d.get("status") in ("queued", "running") and _seller_dead(d.get("owner"), d.get("pulse_at"))
        out[d["analysis_id"]] = d
    return out


def set_seller_override(analysis_id: int, code: str, state: Optional[str], user_id: Optional[int]) -> None:
    """Ручная отметка пункта (yes|no|na) — главнее ИИ и кода; None — снять."""
    with _db() as conn:
        if state is None:
            conn.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ? AND code = ?", (int(analysis_id), code))
        else:
            conn.execute("""INSERT INTO seller_tag_overrides (analysis_id, code, state, user_id, at) VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(analysis_id, code) DO UPDATE SET state = excluded.state,
                              user_id = excluded.user_id, at = excluded.at""",
                         (int(analysis_id), code, state, user_id, datetime.now().isoformat()))


def get_seller_overrides(analysis_ids: List[int]) -> Dict[int, Dict[str, str]]:
    ids = [int(i) for i in analysis_ids]
    if not ids:
        return {}
    with _db() as conn:
        rows = conn.execute(f"SELECT analysis_id, code, state FROM seller_tag_overrides "
                            f"WHERE analysis_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    out: Dict[int, Dict[str, str]] = {}
    for r in rows:
        out.setdefault(r["analysis_id"], {})[r["code"]] = r["state"]
    return out


def claim_seller_note(operator_id: int, batch_id: str, only_if_absent: bool = False) -> Optional[str]:
    """Занять запись вывода по загрузке → метка или None.
    None: пишется живым процессом; при only_if_absent — ещё и когда вывод уже есть (done / error).
    Мёртвая запись running (рестарт во время записи) считается отсутствующей и захватывается заново.
    Проверка и захват — в одной транзакции BEGIN IMMEDIATE: два процесса не напишут вывод дважды."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM seller_base_notes WHERE operator_id = ? AND batch_id = ?",
                           (int(operator_id), batch_id)).fetchone()
        if row and row["status"] == "running" and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        if row and only_if_absent and row["status"] in ("done", "error"):
            return None
        conn.execute("""INSERT INTO seller_base_notes (operator_id, batch_id, status, owner, claim, pulse_at, error)
                        VALUES (?, ?, 'running', ?, ?, ?, NULL)
                        ON CONFLICT(operator_id, batch_id) DO UPDATE SET status = 'running', owner = excluded.owner,
                          claim = excluded.claim, pulse_at = excluded.pulse_at, error = NULL""",
                     (int(operator_id), batch_id, PROCESS_OWNER, token, now))
        return token


def save_seller_note(operator_id: int, batch_id: str, token: str, src: str, prev_batch_id: Optional[str],
                     result: dict, model: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_base_notes SET status = 'done', src = ?, prev_batch_id = ?, result_json = ?, model = ?, "
                     "error = NULL, owner = NULL, claim = NULL, created_at = ? "
                     "WHERE operator_id = ? AND batch_id = ? AND claim = ?",
                     (src, prev_batch_id, json.dumps(result, ensure_ascii=False), model, datetime.now().isoformat(),
                      int(operator_id), batch_id, token))


def fail_seller_note(operator_id: int, batch_id: str, token: str, error: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_base_notes SET status = 'error', error = ?, owner = NULL, claim = NULL "
                     "WHERE operator_id = ? AND batch_id = ? AND claim = ?", (error, int(operator_id), batch_id, token))


def get_seller_notes(operator_id: int) -> Dict[str, Dict]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM seller_base_notes WHERE operator_id = ?", (int(operator_id),)).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        d["dead"] = d.get("status") == "running" and _seller_dead(d.get("owner"), d.get("pulse_at"))
        out[d["batch_id"]] = d
    return out


def set_user_seller_base(user_id: int, on: bool) -> None:
    with _db() as conn:
        conn.execute("UPDATE users SET seller_base = ? WHERE id = ?", (1 if on else 0, int(user_id)))


def get_seller_rows(operator_id: Optional[int] = None) -> List[Dict]:
    """Переписки продажников (этап 2) с полями для базы: разбор ИИ, метрики, исход, текст есть ли."""
    sql = f"""
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.batch_id, a.created_at,
               a.text_updated_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim, a.llm_qualitative_json,
               a.full_analysis_json, a.outcome_ai, a.outcome_user, a.outcome_status, a.outcome_owner,
               a.outcome_started_at, a.outcome_error, {HAS_TEXT_SQL} AS has_text
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE COALESCE(a.stage, 2) = 2"""
    args: list = []
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(int(operator_id))
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at, a.id", args).fetchall()
    return [dict(r) for r in rows]
```

Проверить импорты вверху `app/db.py`: `uuid`, `json`, `timedelta`, `Optional`, `Dict`, `List`. `uuid` уже используется в `claim_outcome_running`.

- [ ] **Шаг 5. Очистка в трёх `delete_*`**

- `delete_analysis` — рядом с `DELETE FROM outcome_set_items WHERE analysis_id = ?`:

```python
        cur.execute("DELETE FROM seller_tags WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ?", (analysis_id,))
```

- `delete_batch` — то же в цикле по `aid`. После цикла, если `batch_id`:

```python
        if batch_id:
            cur.execute("DELETE FROM seller_base_notes WHERE batch_id = ?", (batch_id,))
```

- `delete_operator` — перед `DELETE FROM analyses WHERE operator_id = ?`:

```python
        cur.execute("DELETE FROM seller_tags WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_base_notes WHERE operator_id = ?", (operator_id,))
```

- [ ] **Шаг 6. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_tags.py -q` → PASS. Затем `venv/bin/python -m pytest tests/test_outcomes.py tests/test_web.py -q` → PASS: старое удаление не сломано.

### Задача 4. `_call_json_output`: сообщение блоками и свой effort

**Files:**
- Modify: `app/services/llm_analysis.py:831-858` (`_call_json_output`)
- Test: `tests/test_seller_tags.py`

- [ ] **Шаг 1. Тест**

```python
def test_call_json_output_accepts_blocks_and_effort(monkeypatch):
    from app.services import llm_analysis as L
    sent = []

    class R:
        status_code = 200
        def json(self):
            return {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"items": [], "added": []}'}]}

    monkeypatch.setattr(L, "_send", lambda payload, timeout, **kw: sent.append(payload) or R())
    blocks = [{"type": "text", "text": "a", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "b"}]
    assert L._call_json_output("sys", blocks, {"type": "object"}, 100, model="claude-opus-5-5", effort="high") == {"items": [], "added": []}
    assert sent[0]["messages"][0]["content"] == blocks and sent[0]["output_config"]["effort"] == "high"
    L._call_json_output("sys", "text", {"type": "object"}, 100, model="claude-opus-5-5")   # прежний вызов
    assert sent[1]["messages"][0]["content"] == "text" and sent[1]["output_config"]["effort"] == L.STRUCTURED_EFFORT
```

- [ ] **Шаг 2. Тест падает** — `TypeError: unexpected keyword 'effort'`.

- [ ] **Шаг 3. Правка**

Сигнатура: `def _call_json_output(system: str, user, schema: dict, max_tokens: int, model: str = None, timeout: httpx.Timeout = None, effort: str = None, **send_kw) -> dict:`.
- В docstring: «user — строка или список блоков сообщения (с cache_control на блоке); effort — своя глубина раздумий вместо STRUCTURED_EFFORT».
- В payload: `"effort": effort or STRUCTURED_EFFORT`. `"messages": [{"role": "user", "content": user}]` — без изменений: список блоков API принимает как есть.

- [ ] **Шаг 4. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_tags.py tests/test_ai_robustness.py -q` → PASS.

---

### Задача 5. Разметка одной переписки: запросы, цитаты, сведение

**Files:**
- Create: `app/services/seller_tags.py` (часть: промпт, схема, `quote_found`, `merge`, `build_requests`)
- Test: `tests/test_seller_tags.py`

- [ ] **Шаг 1. Тесты**

```python
from app.services import seller_tags as S

TX = ("Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: привет, как ты\n"
      "[01.10 10:05] Маша: да боюсь я этих инсайдов, развод это всё\n"
      "[01.10 10:07] Оператор: ну как знаешь\n[01.10 10:09] Маша: а ты сам покупал?")


def test_quote_found_variants():
    assert S.quote_found("боюсь я этих инсайдов", TX, "Маша")
    assert S.quote_found("Маша: «да боюсь я этих инсайдов»", TX, "Маша")          # подпись автора и кавычки
    assert S.quote_found("[01.10 10:05] Собеседник: боюсь я этих инсайдов", TX, "Маша")
    assert S.quote_found("да боюсь… развод это всё", TX, "Маша")                    # куски через многоточие
    assert not S.quote_found("боюсь я этих акций", TX, "Маша")
    assert not S.quote_found("ну", TX, "Маша")                                       # короче трёх слов — не доказательство
    assert not S.quote_found("", TX, "Маша")


def _tag(*items, added=()):
    return {"items": [dict({"quote": "", "why": "", "verdict": "", "verdict_why": ""}, **i) for i in items],
            "added": list(added)}


def test_merge_rules():
    tag = _tag({"code": "e_no_argument", "state": "yes", "quote": "ну как знаешь", "why": "нет довода"},
               {"code": "e_argues", "state": "yes", "quote": "выдуманная цитата из воздуха", "why": "x"},
               {"code": "e_legend", "state": "yes", "quote": "привет, как ты", "why": "x"},
               {"code": "s_warm", "state": "no"},
               {"code": "e_pushes", "state": "yes", "quote": "ну как знаешь", "why": "x"},     # Ф4 не было — na от кода
               {"code": "bogus", "state": "yes", "quote": "привет"})                          # чужой код отбрасываем
    check = _tag({"code": "e_no_argument", "verdict": "confirm"},
                 {"code": "e_argues", "verdict": "confirm"},
                 {"code": "e_legend", "verdict": "reject", "verdict_why": "легенда не нарушена"},
                 added=[{"code": "e_missed_signal", "quote": "а ты сам покупал?", "why": "вопрос без ответа"},
                        {"code": "s_story", "quote": "этого нет в тексте вообще", "why": "x"}])
    res = S.merge(tag, check, TX, "Маша", na={"e_pushes", "e_direct_offer", "e_devalues", "s_hook_back"})
    assert res["e_no_argument"]["state"] == "yes"
    assert res["e_argues"]["state"] == "disputed" and "цитата не найдена" in res["e_argues"]["check_note"]
    assert res["e_legend"]["state"] == "disputed" and "легенда не нарушена" in res["e_legend"]["check_note"]
    assert res["s_warm"]["state"] == "no"
    assert res["e_pushes"]["state"] == "na" and res["e_pushes"]["by"] == "code"
    assert res["e_missed_signal"]["state"] == "disputed" and res["e_missed_signal"]["check_note"] == "добавлено при проверке"
    assert "s_story" not in res and "bogus" not in res
    assert all(r["v"] == 1 for r in res.values())


def test_merge_one_event_one_item():
    # Одна цитата у двух ошибок — остаётся более узкая (раздел фазы раньше «Общения» в справочнике)
    tag = _tag({"code": "e_no_argument", "state": "yes", "quote": "ну как знаешь"},
               {"code": "e_missed_signal", "state": "yes", "quote": "ну как знаешь"})
    check = _tag({"code": "e_no_argument", "verdict": "confirm"}, {"code": "e_missed_signal", "verdict": "confirm"})
    res = S.merge(tag, check, TX, "Маша", na=set())
    assert res["e_no_argument"]["state"] == "yes"
    assert res["e_missed_signal"]["state"] == "no" and "уже засчитано" in res["e_missed_signal"]["check_note"]


def test_requests_share_prefix_byte_for_byte():
    p1, p2 = S.build_requests(TX, {"reached": 3, "f2": {"status": "achieved"}}, False, tag_answer=_tag())
    assert p1["system"] == p2["system"] and p1["output_config"] == p2["output_config"]
    assert p1["messages"][0]["content"][0] == p2["messages"][0]["content"][0]
    assert p1["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert p1["messages"][0]["content"][1] != p2["messages"][0]["content"][1]
    other, _ = S.build_requests(TX.replace("Маша", "Даша"), None, True, tag_answer=_tag())
    assert other["system"] == p1["system"]                       # системный блок не зависит от переписки
```

- [ ] **Шаг 2. Тесты падают** — модуля нет.

- [ ] **Шаг 3. Реализация — начало `app/services/seller_tags.py`**

```python
"""Разметка переписки продажника по справочнику (seller_taxonomy) для базы продажника.

Два запроса к Opus на переписку: разметка и независимая проверка. Цитаты сверяет код.
У обоих запросов один и тот же префикс (system + блок переписки) и один output_config:
проверка читает переписку из кэша. Смена схемы между запросами кэш сбрасывает.
Итог по пункту — merge(); главнее ИИ — «повода не было» от кода (code_na) и ручные отметки
(они накладываются при показе, в seller_base).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from app import errors, jobs
from app.services import seller_taxonomy as T
from app.services.llm_analysis import (LLMCallError, LLMConfigError, _TIMEOUT_LONG, _call_json_output, _norm_words,
                                       _strict_schema, has_messages)
from app.services.llm_usage import llm_context, llm_purpose
from app.services.qual_prompts import PHASE_GOALS
from src.empty_mark import strip_marks

logger = logging.getLogger("analis.seller_tags")

MAX_TOKENS = 32000                 # раздумья при effort high входят в лимит
EFFORT = "high"
MIN_QUOTE_WORDS = 3
_PHASE_RU = {"achieved": "достигнута", "partial": "частично", "failed": "провал", "not_reached": "не дошли"}


def tag_model() -> str:
    """Модель разметки (Opus): ANTHROPIC_SELLER_MODEL, по умолчанию claude-opus-5-5."""
    return (os.environ.get("ANTHROPIC_SELLER_MODEL") or "").strip() or "claude-opus-5-5"


def _methodology() -> str:
    try:
        return (Path(__file__).resolve().parents[2] / "Методичка_этап2.md").read_text(encoding="utf-8").strip()
    except OSError:
        logger.exception("Методичка_этап2.md не прочитана — разметка без неё")
        return ""


SYSTEM = f"""\
Ты проверяешь переписку продажника («Оператор») с собеседником в VK/Telegram для базы продажника.
Оператор нативно подводит собеседника к желанию купить инсайд. По каждому пункту справочника реши:
yes — в переписке это есть, и ты можешь показать дословную цитату; no — этого нет;
na — повода не было (например, до этой фазы разговор не дошёл).
Одно место переписки — один пункт: не ставь одну и ту же реплику двум ошибкам.
Не противоречь фазам из разбора без цитаты: если Ф2 по разбору достигнута, «Ни разу не спросил о целях»
возможно только с цитатой, где видно, что вопроса не было.

=== МЕТОДИЧКА ЭТАПА 2 ===
{_methodology()}

=== ПРАВИЛА ФАЗ ===
{PHASE_GOALS.strip()}

=== СПРАВОЧНИК ===
{T.taxonomy_text()}

=== КАК ОТВЕЧАТЬ ===
Ответ — JSON по схеме: items — по одному элементу на каждый код справочника; added — пропущенные пункты.
quote — дословная реплика из переписки без метки времени и имени автора, не пересказ.
why — одна фраза обычным языком. Поля, которые в этом задании не нужны, оставляй пустыми строками.
"""

_ITEM = {"type": "object", "additionalProperties": False,
         "properties": {"code": {"type": "string", "enum": T.AI_CODES},
                        "state": {"type": "string", "enum": ["yes", "no", "na"]},
                        "quote": {"type": "string"}, "why": {"type": "string"},
                        "verdict": {"type": "string", "enum": ["confirm", "reject", ""]},
                        "verdict_why": {"type": "string"}},
         "required": ["code", "state", "quote", "why", "verdict", "verdict_why"]}
_ADDED = {"type": "object", "additionalProperties": False,
          "properties": {"code": {"type": "string", "enum": T.AI_CODES}, "quote": {"type": "string"},
                         "why": {"type": "string"}},
          "required": ["code", "quote", "why"]}
SCHEMA = _strict_schema({"type": "object", "additionalProperties": False,
                         "properties": {"items": {"type": "array", "items": _ITEM},
                                        "added": {"type": "array", "items": _ADDED}},
                         "required": ["items", "added"]})

TASK_TAG = ("Задание: разметка. Для КАЖДОГО кода справочника дай элемент items с state yes/no/na; "
            "для yes — quote и why. verdict и verdict_why — пустые строки, added — пустой список.")
TASK_CHECK = ("Задание: независимая проверка. Ниже — отметки yes, которые поставил другой проверяющий. "
              "Перечитай переписку сам. Для каждой отметки дай элемент items с тем же code, state yes, "
              "verdict confirm (есть, цитата подтверждает) или reject (нет) и verdict_why — почему. "
              "Если видишь пункт, который пропущен, добавь его в added с дословной цитатой. "
              "Остальные поля — пустые строки.\n\nОтметки:\n")


def _phases_line(phases: Optional[dict]) -> str:
    if not isinstance(phases, dict) or not phases.get("reached"):
        return "Фазы по разбору: не определены."
    parts = [f"Дошли до Ф{phases['reached']}"]
    for k in ("f2", "f3", "f4"):
        st = (phases.get(k) or {}).get("status") if isinstance(phases.get(k), dict) else None
        if st:
            parts.append(f"Ф{k[1]}: {_PHASE_RU.get(st, st)}")
    return "Фазы по разбору: " + "; ".join(parts) + "."


def transcript_block(transcript: str, phases: Optional[dict], interim: bool) -> dict:
    text = (_phases_line(phases) + "\n" + ("Переписка ещё идёт — финала пока не было.\n" if interim else "")
            + "\n=== ТЕКСТ ПЕРЕПИСКИ ===\n" + (transcript or ""))
    return {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}


def _payload(block: dict, task: str, model: str) -> dict:
    """Ровно то, что уйдёт в API (для теста префикса): system, messages, output_config."""
    return {"model": model, "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [block, {"type": "text", "text": task}]}],
            "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": EFFORT}}


def yes_items(tag: dict, na: Set[str]) -> List[dict]:
    out = []
    for it in _items(tag):
        if it["state"] == "yes" and it["code"] not in na:
            out.append({"code": it["code"], "quote": it.get("quote") or "", "why": it.get("why") or ""})
    return sorted(out, key=lambda x: T.AI_CODES.index(x["code"]))


def _check_task(tag: dict, na: Set[str]) -> str:
    return TASK_CHECK + json.dumps(yes_items(tag, na), ensure_ascii=False, sort_keys=True)


def build_requests(transcript: str, phases: Optional[dict], interim: bool, tag_answer: dict,
                   model: str = None) -> Tuple[dict, dict]:
    """(запрос разметки, запрос проверки) — для тестов и для _ask_*. Префикс у них один."""
    m = model or tag_model()
    block = transcript_block(transcript, phases, interim)
    na = T.code_na(phases, interim)
    return _payload(block, TASK_TAG, m), _payload(block, _check_task(tag_answer, na), m)


# ── Цитаты и сведение ─────────────────────────────────────────────────────────

def _strip_author(q: str, client_name: str) -> str:
    q = re.sub(r"^\s*\[[^\]\n]*\]\s*", "", q or "")
    names = ["Оператор(?: \\([^)]*\\))?", "Собеседник"] + ([re.escape(client_name)] if client_name else [])
    q = re.sub(rf"^\s*(?:{'|'.join(names)})\s*:\s*", "", q, flags=re.I)
    return q.strip().strip("«»\"'“”„ ")


def quote_found(quote: str, transcript: str, client_name: str = "") -> bool:
    """Цитата есть в переписке: после снятия подписи автора и кавычек, по кускам между многоточиями,
    с границами слов (как expand_signal_quotes). Меньше MIN_QUOTE_WORDS слов — не доказательство."""
    q = _strip_author(quote, client_name)
    parts = [_norm_words(p) for p in re.split(r"\.{3}|…", q)]
    parts = [p for p in parts if p]
    if not parts or sum(len(p.split()) for p in parts) < MIN_QUOTE_WORDS:
        return False
    hay = f" {_norm_words(strip_marks(transcript or ''))} "
    return all(f" {p} " in hay for p in parts)


def _items(raw) -> List[dict]:
    """Элементы ответа с известными кодами, по первому вхождению кода."""
    out, seen = [], set()
    for it in (raw or {}).get("items") or [] if isinstance(raw, dict) else []:
        if isinstance(it, dict) and it.get("code") in T.AI_CODES and it["code"] not in seen \
                and it.get("state") in ("yes", "no", "na"):
            seen.add(it["code"])
            out.append(it)
    return out


def merge(tag: dict, check: dict, transcript: str, client_name: str, na: Set[str]) -> Dict[str, dict]:
    """Итог разметки по пунктам: yes | no | na | disputed («под вопросом»). Пункта, который ИИ пропустил,
    в итоге нет — на странице он «не размечен». См. таблицу «Итог по пункту» в описании."""
    res: Dict[str, dict] = {}
    checks = {it["code"]: it for it in ((check or {}).get("items") or [] if isinstance(check, dict) else [])
              if isinstance(it, dict) and it.get("code") in T.AI_CODES}   # у проверки state не обязателен — важен verdict
    for it in _items(tag):
        code, v = it["code"], T.BY_CODE[it["code"]]["v"]
        if code in na:
            res[code] = {"state": "na", "v": v, "by": "code"}
            continue
        if it["state"] != "yes":
            res[code] = {"state": it["state"], "v": v}
            continue
        q, why = str(it.get("quote") or "")[:400], str(it.get("why") or "")[:300]
        c = checks.get(code) or {}
        if not quote_found(q, transcript, client_name):
            state, note = "disputed", "цитата не найдена в переписке"
        elif c.get("verdict") == "confirm":
            state, note = "yes", ""
        elif c.get("verdict") == "reject":
            state, note = "disputed", "проверка не подтвердила: " + str(c.get("verdict_why") or "без причины")[:200]
        else:
            state, note = "disputed", "проверка не ответила по этому пункту"
        res[code] = {"state": state, "v": v, "quote": q, "why": why, "check_note": note}
    for code in na:                      # пункты, которые ИИ пропустил, но у которых повода не было
        if code in T.AI_CODES and code not in res:
            res[code] = {"state": "na", "v": T.BY_CODE[code]["v"], "by": "code"}
    for a in (check or {}).get("added") or [] if isinstance(check, dict) else []:
        code = a.get("code") if isinstance(a, dict) else None
        if code in T.AI_CODES and code not in na and res.get(code, {}).get("state") in (None, "no") \
                and quote_found(a.get("quote") or "", transcript, client_name):
            res[code] = {"state": "disputed", "v": T.BY_CODE[code]["v"], "quote": str(a.get("quote"))[:400],
                         "why": str(a.get("why") or "")[:300], "check_note": "добавлено при проверке"}
    _one_event_one_item(res)
    return res


def _one_event_one_item(res: Dict[str, dict]) -> None:
    """Одна цитата у двух ошибок — остаётся та, что раньше в справочнике (пункты фаз раньше «Общения»)."""
    taken: List[Tuple[str, str]] = []           # (нормализованная цитата, код)
    for code in [i["code"] for i in T.ERRORS if i["code"] in res]:
        r = res[code]
        if r["state"] not in ("yes", "disputed"):
            continue
        q = _norm_words(_strip_author(r.get("quote") or "", ""))
        hit = next((c for tq, c in taken if q and (q == tq or (len(q.split()) >= MIN_QUOTE_WORDS
                                                             and (q in tq or tq in q)))), None)
        if hit:
            r.update(state="no", check_note=f"то же место уже засчитано как «{T.BY_CODE[hit]['title']}»")
        else:
            taken.append((q, code))
```

- [ ] **Шаг 4. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_tags.py -q` → PASS.

Если `test_requests_share_prefix_byte_for_byte` падает на `system`, проверить, что `SYSTEM` собирается один раз при импорте и не содержит ничего изменчивого.

---

### Задача 6. Запуск разметки: исполнитель, очередь, `after_analysis`, обёртка в `ai_jobs`

**Files:**
- Modify: `app/services/seller_tags.py` (продолжение)
- Modify: `app/services/ai_jobs.py:85-90` и `:238-255`
- Test: `tests/test_seller_tags.py`

- [ ] **Шаг 1. Тесты**

```python
def _fake_ai(monkeypatch, tag=None, check=None, calls=None):
    from app.services import seller_tags as S
    calls = calls if calls is not None else []
    def fake(system, user, schema, max_tokens, model=None, timeout=None, effort=None, **kw):
        calls.append({"system": system, "user": user, "effort": effort, "model": model})
        return (check if len(calls) % 2 == 0 else tag) or {"items": [], "added": []}
    monkeypatch.setattr(S, "_call_json_output", fake)
    return calls


def test_run_tag_saves_result_and_uses_two_calls(monkeypatch):
    from app import db
    from app.services import seller_tags as S
    tx = "Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: привет, как ты сегодня\n[01.10 10:05] Маша: норм"
    aid = _seller_chat(text=tx, phases={"reached": 4, "f4": {"status": "failed"}})
    tag = {"items": [{"code": "s_warm", "state": "yes", "quote": "привет, как ты сегодня", "why": "тепло",
                      "verdict": "", "verdict_why": ""}], "added": []}
    check = {"items": [{"code": "s_warm", "state": "yes", "quote": "", "why": "", "verdict": "confirm",
                        "verdict_why": ""}], "added": []}
    calls = _fake_ai(monkeypatch, tag, check)
    token = db.claim_seller_tag(aid)
    S.run_tag(aid, token)
    row = db.get_seller_tags([aid])[aid]
    assert row["status"] == "done" and json.loads(row["result_json"])["s_warm"]["state"] == "yes"
    assert len(calls) == 2 and all(c["effort"] == "high" for c in calls)
    assert calls[0]["user"][0] == calls[1]["user"][0]          # общий блок переписки
    assert row["src"] == db.text_stamp(db.get_analysis_by_id(aid))


def test_run_tag_no_messages_is_error(monkeypatch):
    from app import db, errors
    from app.services import seller_tags as S
    aid = _seller_chat(text="Переписка: Оператор ↔ Маша\n\n[01.10 10:00] Оператор: [вложение без текста]")
    calls = _fake_ai(monkeypatch)
    S.run_tag(aid, db.claim_seller_tag(aid))
    row = db.get_seller_tags([aid])[aid]
    assert row["status"] == "error" and row["error"] == errors.SELLER_NO_MESSAGES and calls == []


def test_after_analysis_conditions(monkeypatch):
    from app import db
    from app.services import seller_tags as S
    started = []
    monkeypatch.setattr(S, "start_tags", lambda ids, **kw: started.append(list(ids)) or len(ids))
    aid = _seller_chat()
    monkeypatch.setattr(S, "auto_ai", lambda: False)
    S.after_analysis(aid)
    assert started == []                                         # автозапуск выключен
    monkeypatch.setattr(S, "auto_ai", lambda: True)
    monkeypatch.setattr(S.budget, "status", lambda: {"level": "over"})
    S.after_analysis(aid)
    assert started == []                                         # лимит превышен
    monkeypatch.setattr(S.budget, "status", lambda: None)
    S.after_analysis(aid)
    assert started == [[aid]]
    a = db.get_analysis_by_id(aid)
    db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": {}, "raw": {}, "phases": {}, "model": "m"})
    S.after_analysis(aid)
    assert started == [[aid]]                                    # разметка по этому тексту уже есть
    conn = db.get_conn()
    conn.execute("UPDATE analyses SET text_updated_at = '2099-01-01T00:00:00' WHERE id = ?", (aid,))
    conn.commit()
    conn.close()
    S.after_analysis(aid)                                        # пересоздали разбор после нового текста
    assert started == [[aid], [aid]]
    stage1 = _seller_chat(stage=1)
    S.after_analysis(stage1)
    assert started == [[aid], [aid]]                             # набивщику базы нет


def test_both_analysis_save_paths_call_after_analysis(monkeypatch):
    from app.services import ai_jobs, seller_tags as S
    seen = []
    monkeypatch.setattr(S, "after_analysis", lambda aid: seen.append(aid))
    monkeypatch.setattr(ai_jobs, "save_llm_qualitative", lambda *a, **k: None)
    monkeypatch.setattr(ai_jobs, "analyze_single", lambda *a, **k: ("md", {}))
    monkeypatch.setattr(ai_jobs, "get_chat_transcript", lambda rid: "[01.10 10:00] Оператор: x")
    for f in ("_chat_volume", "_chat_script"):
        monkeypatch.setattr(ai_jobs, f, lambda *a, **k: None)
    monkeypatch.setattr(ai_jobs, "_interim_kw", lambda aid: {})
    ai_jobs._run_analyze_single(11, "t", "n", "m", 2)
    ai_jobs._make_chat_md(12, "n", 2, "m")
    assert seen == [11, 12]


def test_reupload_text_does_not_retag(monkeypatch):
    # Повторная загрузка с новым текстом разбор не пересоздаёт — и разметку сама не запускает
    from app.services import seller_tags as S
    import app.routers.upload as up
    import inspect
    assert "after_analysis" not in inspect.getsource(up._refresh_duplicates)


def test_start_tags_busy_and_release(monkeypatch):
    from app import db
    from app.services import seller_tags as S
    aid = _seller_chat()
    monkeypatch.setattr(S.jobs, "start", lambda *a, **k: False)   # задача не стартовала
    assert S.start_tags([aid]) == 0
    assert db.get_seller_tags([aid]).get(aid, {}).get("status") in (None, "")   # захват снят
```

- [ ] **Шаг 2. Тесты падают.**

- [ ] **Шаг 3. Продолжение `app/services/seller_tags.py`**

```python
# ── Вызовы ИИ ────────────────────────────────────────────────────────────────

@llm_purpose("seller_tag")
def _ask_tag(block: dict, model: str) -> dict:
    return _call_json_output(SYSTEM, [block, {"type": "text", "text": TASK_TAG}], SCHEMA, MAX_TOKENS,
                             model=model, timeout=_TIMEOUT_LONG, effort=EFFORT, retry_unsent_only=True)


@llm_purpose("seller_check")
def _ask_check(block: dict, task: str, model: str) -> dict:
    return _call_json_output(SYSTEM, [block, {"type": "text", "text": task}], SCHEMA, MAX_TOKENS,
                             model=model, timeout=_TIMEOUT_LONG, effort=EFFORT, retry_unsent_only=True)
```

`_call_json_output` сам ставит `cache_control` на system через `_cached_system`. В `_payload` (тест префикса) system описан так же. Если `_cached_system` поменяется, тест префикса нужно поправить вместе с ним.

```python
# ── Исполнитель ──────────────────────────────────────────────────────────────

from app.db import (claim_seller_tag, fail_seller_tag, get_analysis_by_id, get_chat_transcript, get_seller_tags,
                    pulse_seller_tag, release_seller_tag, save_seller_tag, text_stamp, touch_seller_tag)
from app.services import budget
from app.services.ai_auto import auto_ai

SELLER_CONCURRENCY = 4
WARM_SECONDS = 240          # кэш живёт 5 минут: после паузы первый запрос идёт один
_sem = threading.BoundedSemaphore(SELLER_CONCURRENCY)
_warm_lock = threading.Lock()
_warm_until = 0.0


def _phases_of(a: dict) -> Optional[dict]:
    try:
        q = json.loads(a.get("llm_qualitative_json") or "null")
    except (TypeError, ValueError):
        return None
    ph = ((q or {}).get("data") or {}).get("phases") if isinstance(q, dict) else None
    return ph if isinstance(ph, dict) else None


def _analysis_ready(a: dict) -> bool:
    try:
        q = json.loads(a.get("llm_qualitative_json") or "null")
    except (TypeError, ValueError):
        return False
    return isinstance(q, dict) and bool(q.get("md")) and isinstance(q.get("data"), dict)


def run_tag(aid: int, token: str) -> None:
    """Разметить одну переписку, занятую claim_seller_tag(token). Ошибка — в строку seller_tags."""
    try:
        src = touch_seller_tag(aid, token)
        if src is None:
            return
        a = get_analysis_by_id(aid)
        if not a:
            fail_seller_tag(aid, errors.NOT_FOUND, token)
            return
        transcript = get_chat_transcript(aid) or ""
        if not has_messages(transcript):
            fail_seller_tag(aid, errors.SELLER_NO_MESSAGES, token)
            return
        phases, interim = _phases_of(a), bool(a.get("interim"))
        na = T.code_na(phases, interim)
        block, model = transcript_block(transcript, phases, interim), tag_model()
        with llm_context(analysis_id=aid, operator_id=a.get("operator_id"), stage=2):
            tag = _ask_tag(block, model)
            pulse_seller_tag(aid, token)
            check = _ask_check(block, _check_task(tag, na), model)
        if not _items(tag):                       # пункты na от кода есть всегда — проверяем сам ответ ИИ
            raise LLMCallError(errors.AI_BAD_ANSWER)
        result = merge(tag, check, transcript, a.get("client_name") or "", na)
        save_seller_tag(aid, token, {"src": src, "result": result, "raw": {"tag": tag, "check": check},
                                     "phases": phases, "model": model})
    except (LLMConfigError, LLMCallError) as e:
        fail_seller_tag(aid, str(e), token)
    except Exception:
        logger.exception("seller tag %s failed", aid)
        fail_seller_tag(aid, errors.AI_INTERNAL, token)
    finally:
        _after_tag(aid)


def _after_tag(aid: int) -> None:
    """Конец разметки переписки (успех или ошибка) — будим вывод по её загрузке и по следующей (seller_notes.wake)."""
    try:
        from app.services import seller_notes      # поздний импорт; модуль появится в задаче 8 — до неё тихо пропускаем
        seller_notes.wake(aid)
    except Exception:
        logger.exception("seller note after tag %s failed", aid)


def _run_one(aid: int, token: str) -> None:
    global _warm_until
    with _sem:
        if time.monotonic() > _warm_until:
            with _warm_lock:
                if time.monotonic() > _warm_until:       # первый после паузы — один, остальные ждут его конца
                    run_tag(aid, token)
                    _warm_until = time.monotonic() + WARM_SECONDS
                    return
        run_tag(aid, token)
        _warm_until = max(_warm_until, time.monotonic() + WARM_SECONDS)


def _run_claimed(pairs: List[Tuple[int, str]]) -> None:
    """Очередь занятых переписок; хвост очереди получает пульс, чтобы не выглядеть зависшим."""
    threads = []
    for i, (aid, token) in enumerate(pairs):
        t = threading.Thread(target=_run_one, args=(aid, token), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        while t.is_alive():
            t.join(timeout=60)
            for aid, token in pairs:
                pulse_seller_tag(aid, token)      # чужие (уже готовые) метки не совпадут — UPDATE ничего не сделает
```

Потоков ровно столько, сколько переписок в очереди. Одновременно идут не больше `SELLER_CONCURRENCY` — ограничивает `_sem`. Для разовой сборки на 47 переписок это 47 спящих потоков, что допустимо.

```python
def start_tags(ids: List[int]) -> int:
    """Занять и разметить переписки в фоне. → сколько поставлено в очередь (0 — все уже размечаются)."""
    pairs: List[Tuple[int, str]] = []
    try:
        for aid in ids:
            token = claim_seller_tag(int(aid))
            if token is not None:
                pairs.append((int(aid), token))
        if pairs and not jobs.start(f"seller-tag-{uuid.uuid4().hex[:8]}", _run_claimed, pairs):
            raise RuntimeError("seller tag job not started")
    except Exception:
        for aid, token in pairs:
            release_seller_tag(aid, token)
        logger.exception("seller tags not started")
        return 0
    return len(pairs)


def after_analysis(aid: int) -> None:
    """Готов новый разбор переписки — поставить её разметку, если нужно (см. «Когда запускается» в описании)."""
    if not auto_ai():
        return
    a = get_analysis_by_id(aid)
    if not a or int(a.get("stage") or 2) != 2 or not _analysis_ready(a):
        return
    tag = get_seller_tags([aid]).get(aid)
    if tag and tag.get("result_json") and tag.get("src") == text_stamp(a):
        return
    st = budget.status()
    if st and st.get("level") == "over":
        return
    start_tags([aid])
```

Импорты из `app.db` и `budget` перенести в шапку модуля. Порядок в шапке: `from app import errors, jobs`, затем `from app.db import (...)`, затем `from app.services import budget, seller_taxonomy as T`. Проверить, что `app/services/budget.py` не импортирует `seller_tags`, — цикла нет.

- [ ] **Шаг 4. Обёртка в `app/services/ai_jobs.py`**

Добавить функцию рядом с `_run_analyze_single`:

```python
def _save_chat_analysis(aid: int, md: str, model: str, data: dict) -> None:
    """Сохранить готовый разбор переписки и поставить её разметку для базы продажника.
    Через эту функцию идут ВСЕ сохранения разбора одной переписки (_run_analyze_single, _make_chat_md)."""
    save_llm_qualitative(aid, md, model, data=data)
    try:
        from app.services import seller_tags     # поздний импорт: seller_tags сам зовёт ai_jobs-соседей
        seller_tags.after_analysis(aid)
    except Exception:
        logger.exception("seller tags after analysis %s failed", aid)
```

Строку `save_llm_qualitative(aid, md, model, data=data)` в `_run_analyze_single` и строку `save_llm_qualitative(rid, md, model, data=data)` в `_make_chat_md` заменить на вызов `_save_chat_analysis(...)`. Проверить: `grep -n "save_llm_qualitative(" app -r` — вне обёртки вызовов не осталось.

- [ ] **Шаг 5. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_tags.py tests/test_qualitative.py tests/test_interim.py -q` → PASS.

---

### Задача 7. Расчёты базы `seller_base.py`

**Files:**
- Create: `app/services/seller_base.py`
- Test: `tests/test_seller_base.py`

- [ ] **Шаг 1. Тесты — создать `tests/test_seller_base.py`**

```python
"""База продажника: итог по пункту, доли среди «был повод», статусы. Без БД — на готовых словарях."""
import json

from app.services import seller_base as B


def _row(phases=None, interim=0, scale=2, overall=7.0, chance=5):
    return {"interim": interim, "llm_qualitative_json": json.dumps(
        {"md": "x", "data": {"phases": phases or {"reached": 4}, "scale": scale, "overall": overall,
                             "continuation_chance": chance, "scores": {"emotion": 7}}})}


def _tag(**states):
    return {"status": "done", "result_json": json.dumps({c: {"state": s, "v": 1, "quote": "q"} for c, s in states.items()})}


def test_chat_items_priority():
    items = B.chat_items(_row(phases={"reached": 3}), _tag(e_pushes="yes", e_goals="yes", s_warm="disputed"),
                         {"s_warm": "yes"}, rem={"errors": [{"label": "x", "when": ["01.10 10:00"]}]})
    assert items["e_pushes"]["state"] == "na" and items["e_pushes"]["source"] == "code"   # Ф4 не было — код главнее ИИ
    assert items["e_goals"]["state"] == "yes" and items["e_goals"]["source"] == "ai"
    assert items["s_warm"]["state"] == "yes" and items["s_warm"]["source"] == "user"     # ручная главнее
    assert items["e_reminders"]["state"] == "yes"
    assert items["s_story"]["state"] == "untagged"
    assert B.chat_items(_row(), None, {}, rem=None)["e_reminders"]["state"] == "na"       # нет меток времени


def _upload(states):
    """states — список словарей {code: state} по перепискам загрузки."""
    chats = [{"items": {c: {"state": "untagged", "source": "", "v": None} for c in B.T.BY_CODE}, "data": {}, "metrics": {},
              "outcome": {}, "interim": False, "script": None} for _ in states]
    for ch, st in zip(chats, states):
        for c, s in st.items():
            ch["items"][c] = {"state": s, "source": "ai", "v": 1}
    return B.upload_stats(chats)


def _series(*pcts_and_n):
    """(доля «есть» в %, переписок с поводом) → статистика пункта e_goals по загрузкам."""
    out = []
    for pct, n in pcts_and_n:
        yes = round(pct * n / 100)
        out.append(_upload([{"e_goals": "yes"}] * yes + [{"e_goals": "no"}] * (n - yes))["items"]["e_goals"])
    return out


def test_share_counts_only_applicable():
    st = _upload([{"e_goals": "yes"}, {"e_goals": "no"}, {"e_goals": "na"}, {"e_goals": "disputed"}, {}])
    g = st["items"]["e_goals"]
    assert (g["yes"], g["applicable"], g["pct"], g["disputed"], g["untagged"]) == (1, 2, 50, 1, 1)


def test_error_statuses_on_borders():
    s = lambda *x: B.item_status("error", _series(*x), 0, len(x) - 1)
    assert s((30, 10), (10, 10))["code"] == "fixed"
    assert s((0, 10), (20, 10))["code"] == "new"
    assert s((20, 10), (40, 10))["code"] == "worse"
    assert s((60, 10), (40, 10))["code"] == "improving"
    assert s((40, 10), (40, 10))["code"] == "repeats" and s((40, 10), (40, 10))["n"] == 2
    assert s((40, 10), (50, 10), (40, 10))["n"] == 3                     # по всей ленте, заканчивая Б
    assert s((40, 2), (40, 10))["code"] == "few"                         # мало переписок с поводом
    assert s((20, 10), (30, 10)) is None                                 # ниже порогов «новая» и «повторяется»
    # «повторяется» требует минимум и в каждой загрузке серии
    assert B.item_status("error", _series((40, 2), (40, 10), (40, 10)), 1, 2)["n"] == 2


def test_strength_statuses():
    s = lambda *x: B.item_status("strength", _series(*x), 0, len(x) - 1)
    assert s((10, 10), (30, 10))["code"] == "appeared"
    assert s((30, 10), (0, 10))["code"] == "gone"
    assert s((40, 10), (60, 10))["code"] == "better"
    assert s((60, 10), (40, 10))["code"] == "dropped"
    assert s((50, 10), (50, 10))["code"] == "holds"


def test_mixed_versions_no_status():
    a = _series((40, 10))[0]
    b = dict(_series((10, 10))[0], versions=[1, 2])
    assert B.item_status("error", [a, b], 0, 1)["code"] == "old"


def test_score_delta_scales():
    new = {"scale": "new", "overall": 7.0}
    old = {"scale": "old", "overall": 8.0}
    assert B.score_delta(new, dict(new, overall=7.5), "overall") == {"delta": 0.5, "note": ""}
    assert B.score_delta(old, new, "overall")["delta"] is None
    assert "шкал" in B.score_delta(old, new, "overall")["note"]
```

- [ ] **Шаг 2. Тесты падают.**

- [ ] **Шаг 3. Реализация — `app/services/seller_base.py`**

```python
"""База продажника: итог по пункту (ручная > код > ИИ), доли среди «был повод», статусы, данные страниц.
Здесь ИИ не зовётся — всё считается при открытии страницы."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from statistics import median
from typing import Dict, List, Optional

from app import errors
from app.services import outcomes as O
from app.services import seller_taxonomy as T

MIN_APPLICABLE = 3
ERR_FIXED_FROM, ERR_FIXED_TO, ERR_NEW_TO, ERR_REPEAT = 30, 10, 20, 30
STR_APPEAR_FROM, STR_APPEAR_TO, STR_GONE_FROM, STR_HOLD = 10, 30, 30, 50
DELTA = 20
SCORE_KEYS = ("emotion", "human", "reactions", "balance", "finale", "sale")
SCORE_RU = {"emotion": "Эмоции", "human": "Человечность", "reactions": "Реакции", "balance": "Баланс",
            "finale": "Финал", "sale": "Продажа"}
COST_PER_CHAT, COST_PER_NOTE = 0.18, 0.05     # оценка для подтверждений, $ (описание, раздел «Цена»)


def _j(raw):
    try:
        v = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return v


def ai_data(row: dict) -> dict:
    q = _j(row.get("llm_qualitative_json"))
    d = q.get("data") if isinstance(q, dict) else None
    return d if isinstance(d, dict) else {}


def chat_items(row: dict, tag: Optional[dict], overrides: Optional[dict], rem: Optional[dict]) -> Dict[str, dict]:
    """Итог по каждому пункту справочника для одной переписки.
    state: yes | no | na | disputed | untagged; source: user | code | ai | ''."""
    data = ai_data(row)
    na = T.code_na(data.get("phases"), bool(row.get("interim")))
    res = _j((tag or {}).get("result_json"))
    res = res if isinstance(res, dict) else {}
    out: Dict[str, dict] = {}
    for it in T.ITEMS:
        c = it["code"]
        r = res.get(c) if isinstance(res.get(c), dict) else {}
        if c == "e_reminders":
            errs = (rem or {}).get("errors") or []
            e = {"state": "na" if rem is None else ("yes" if errs else "no"), "source": "code", "v": it["v"],
                 "quote": "; ".join(f"{x['label']} — {', '.join(x['when'])}" for x in errs)}
        elif c in na:
            e = {"state": "na", "source": "code", "v": it["v"]}
        elif r.get("state") in ("yes", "no", "na", "disputed"):
            e = {"state": r["state"], "source": "ai", "v": r.get("v") or 1, "quote": r.get("quote") or "",
                 "why": r.get("why") or "", "check_note": r.get("check_note") or ""}
        else:
            e = {"state": "untagged", "source": "", "v": None}
        ov = (overrides or {}).get(c)
        if ov in ("yes", "no", "na"):
            e = dict(e, state=ov, source="user", ai_state=e["state"])
        out[c] = e
    return out


def _avg(xs):
    xs = [float(x) for x in xs if isinstance(x, (int, float))]
    return round(sum(xs) / len(xs), 1) if xs else None


def upload_stats(chats: List[dict]) -> dict:
    """chats — [{items, data, metrics, outcome (effective), interim, script}] одной загрузки."""
    items = {}
    for it in T.ITEMS:
        c = it["code"]
        sts = [ch["items"][c] for ch in chats]
        yes = sum(1 for s in sts if s["state"] == "yes")
        app = sum(1 for s in sts if s["state"] in ("yes", "no"))
        vs = sorted({s["v"] for s in sts if s["state"] in ("yes", "no") and s["source"] == "ai" and s.get("v")})
        items[c] = {"yes": yes, "applicable": app, "pct": round(yes * 100 / app) if app else None,
                    "disputed": sum(1 for s in sts if s["state"] == "disputed"),
                    "untagged": sum(1 for s in sts if s["state"] == "untagged"),
                    "versions": vs, "old": bool(vs) and vs != [it["v"]]}
    datas = [ch["data"] for ch in chats]
    scored = [d for d in datas if isinstance(d.get("scores"), dict)]
    scales = {"new" if d.get("scale") else "old" for d in scored}
    ph = [d.get("phases") if isinstance(d.get("phases"), dict) else {} for d in datas]
    reached = [p.get("reached") if isinstance(p.get("reached"), int) else 0 for p in ph]
    n = len(chats)
    oc = [ch["outcome"] for ch in chats]
    metrics = [ch["metrics"] or {} for ch in chats]
    return {
        "n": n, "interim": sum(1 for ch in chats if ch["interim"]), "items": items,
        "scale": scales.pop() if len(scales) == 1 else ("mixed" if scales else "none"),
        "overall": _avg(d.get("overall") for d in scored),
        "chance": _avg(d.get("continuation_chance") for d in scored),
        "scores": {k: _avg((d.get("scores") or {}).get(k) for d in scored) for k in SCORE_KEYS},
        "reach": {k: sum(1 for r in reached if r >= k) for k in (2, 3, 4)},
        "achieved": {k: sum(1 for p in ph if isinstance(p.get(f"f{k}"), dict) and p[f"f{k}"].get("status") == "achieved")
                     for k in (2, 3, 4)},
        "reach_f4_pct": round(sum(1 for r in reached if r >= 4) * 100 / n) if n else None,
        "outcomes": {k: sum(1 for e in oc if e.get("state") == "ok" and e.get("outcome") == k) for k in O.OUTCOMES},
        "reminders_pct": items["e_reminders"]["pct"],
        "median_response": median([m["median_response_seconds"] for m in metrics
                                   if isinstance(m.get("median_response_seconds"), (int, float))] or [None]) if any(
            isinstance(m.get("median_response_seconds"), (int, float)) for m in metrics) else None,
        "ratio": _avg(m.get("ratio_operator_over_client") for m in metrics),
        "script": _avg((ch["script"] or {}).get("copied") for ch in chats if ch.get("script")),
    }


def _streak(series: List[dict], j: int, thr: int) -> int:
    n = 0
    for k in range(j, -1, -1):
        s = series[k]
        if s["applicable"] >= MIN_APPLICABLE and s["pct"] is not None and s["pct"] >= thr:
            n += 1
        else:
            break
    return n


def item_status(kind: str, series: List[dict], i: int, j: int) -> Optional[dict]:
    """Статус пункта для пары «А = series[i] ↔ Б = series[j]» (описание: таблицы статусов). None — без статуса."""
    a, b = series[i], series[j]
    if a["applicable"] < MIN_APPLICABLE or b["applicable"] < MIN_APPLICABLE:
        return {"code": "few", "label": "Мало данных", "tone": "muted"}
    if len(a["versions"]) > 1 or len(b["versions"]) > 1 or (a["versions"] and b["versions"] and a["versions"] != b["versions"]):
        return {"code": "old", "label": "Размечено по разным описаниям", "tone": "muted"}
    pa, pb = a["pct"], b["pct"]
    if kind == "error":
        if pa >= ERR_FIXED_FROM and pb <= ERR_FIXED_TO:
            return {"code": "fixed", "label": "Исправлено", "tone": "win"}
        if pa == 0 and pb >= ERR_NEW_TO:
            return {"code": "new", "label": "Новая ошибка", "tone": "lose"}
        if pb - pa >= DELTA:
            return {"code": "worse", "label": "Стало хуже", "tone": "lose"}
        if pa - pb >= DELTA:
            return {"code": "improving", "label": "Исправляется", "tone": "win"}
        n = _streak(series, j, ERR_REPEAT)
        if n >= 2:
            return {"code": "repeats", "label": f"Повторяется {n} загрузки подряд" if n < 5 else f"Повторяется {n} загрузок подряд",
                    "tone": "lose", "n": n}
        return None
    if pa <= STR_APPEAR_FROM and pb >= STR_APPEAR_TO:
        return {"code": "appeared", "label": "Появилось", "tone": "win"}
    if pa >= STR_GONE_FROM and pb == 0:
        return {"code": "gone", "label": "Пропало", "tone": "lose"}
    if pb - pa >= DELTA:
        return {"code": "better", "label": "Стало лучше", "tone": "win"}
    if pa - pb >= DELTA:
        return {"code": "dropped", "label": "Просело", "tone": "lose"}
    n = _streak(series, j, STR_HOLD)
    if n >= 2:
        return {"code": "holds", "label": f"Держится {n} загрузки" if n < 5 else f"Держится {n} загрузок",
                "tone": "win", "n": n}
    return None


def score_delta(a: dict, b: dict, key: str) -> dict:
    """Изменение средней оценки А → Б; разные шкалы — без числа, с пометкой."""
    if a.get("scale") != b.get("scale") or a.get("scale") in ("mixed", "none"):
        return {"delta": None, "note": "разные шкалы оценок — пересоздайте разборы старой загрузки"}
    va, vb = a.get(key), b.get(key)
    if va is None or vb is None:
        return {"delta": None, "note": ""}
    return {"delta": round(vb - va, 1), "note": ""}


def note_src(chats_b: List[dict], chats_a: List[dict]) -> str:
    """Отметка входа вывода ИИ: итоговые отметки двух загрузок. Исходы не входят (их правят вручную)."""
    def part(chats):
        return sorted((ch["id"], c, e["state"]) for ch in chats for c, e in ch["items"].items()
                      if e["state"] in ("yes", "no", "na", "disputed"))
    raw = json.dumps([part(chats_b), part(chats_a)], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
```

Строку `median_response` в `upload_stats` переписать проще при реализации, логику сохранить. Так, например:

```python
    resp = [m["median_response_seconds"] for m in metrics if isinstance(m.get("median_response_seconds"), (int, float))]
    ... "median_response": median(resp) if resp else None,
```

Тест не завязан на её вид.

- [ ] **Шаг 4. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_base.py -q` → PASS.

- [ ] **Шаг 5. Сборка данных страниц (тот же модуль)**

Тесты дописать в `tests/test_seller_base.py`. Переиспользовать `_seller_chat` из `tests/test_seller_tags.py` (`from tests.test_seller_tags import _seller_chat`).

```python
def test_build_page_and_list():
    from app import db
    from tests.test_seller_tags import _seller_chat
    b1, b2 = "bb1_" + str(id(object())), "bb2_" + str(id(object()))
    a1 = _seller_chat(batch=b1)
    op = db.get_analysis_by_id(a1)["operator_id"]
    conn = db.get_conn()
    conn.execute("UPDATE analyses SET created_at = '2026-10-01T10:00:00' WHERE id = ?", (a1,))
    conn.commit()
    conn.close()
    # Вторая загрузка того же оператора
    from app.db import save_analysis, save_chat, save_llm_qualitative
    chat = save_chat(op, "Вася", "v.pdf", 2, 2, {"transcript": "Переписка: Оператор ↔ Вася\n\n[02.10 10:00] Оператор: привет"})
    a2 = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{"chat": {"client_name": "Вася"}}]},
                       stage=2, batch_id=b2)
    save_llm_qualitative(a2, "md", "m", data={"phases": {"reached": 2}, "scale": 2, "overall": 8.0})
    db.save_seller_tag(a1, None, {"src": "s", "result": {"e_goals": {"state": "yes", "v": 1, "quote": "q"}}, "raw": {},
                                  "phases": {}, "model": "m"})
    page = B.build_page(op, viewer={"role": "admin", "operator_id": None, "id": 1})
    assert [u["batch_id"] for u in page["uploads"]] == [b1, b2]
    assert page["sel_b"] == 1 and page["sel_a"] == 0
    goals = next(r for r in page["error_rows"] if r["code"] == "e_goals")
    assert goals["cells"][0]["text"] == "1/1"
    assert B.build_page(op, a_batch=b2, b_batch=b1, viewer={"role": "admin", "operator_id": None, "id": 1})["sel_b"] == 0
    lst = B.build_list()
    assert any(s["operator_id"] == op and s["uploads"] == 2 for s in lst)
```

Функции в `seller_base.py`:

```python
def _load(operator_id: Optional[int]) -> List[dict]:
    """Переписки продажника(ов) с итогом по пунктам и всем нужным для страницы."""
    from datetime import date
    from app.db import get_seller_overrides, get_seller_rows, get_seller_tags, get_transcripts, list_scripts, text_stamp
    from src.reminders import reminders as reminders_of
    from src.script_match import script_usage
    rows = get_seller_rows(operator_id)
    ids = [r["id"] for r in rows]
    tags, ovs, texts = get_seller_tags(ids), get_seller_overrides(ids), get_transcripts(ids)
    scripts = [x["text"] for x in list_scripts(2)]
    out = []
    for r in rows:
        text = texts.get(r["id"])
        stamp = max(str(r.get("created_at") or ""), str(r.get("text_updated_at") or ""))[:10]
        try:
            ref = date.fromisoformat(stamp)
        except ValueError:
            ref = None
        rem = reminders_of(text, ref) if text else None
        fa = _j(r.get("full_analysis_json")) or {}
        res = fa.get("results") if isinstance(fa, dict) else None
        metrics = (res[0].get("metrics") or {}) if isinstance(res, list) and len(res) == 1 and isinstance(res[0], dict) else {}
        tag = tags.get(r["id"])
        out.append({
            "id": r["id"], "row": r, "batch_id": r["batch_id"], "operator_id": r["operator_id"],
            "operator_name": r.get("operator_name") or "Без имени", "client_name": r.get("client_name") or "Без имени",
            "created_at": r.get("created_at"), "interim": bool(r.get("interim")), "data": ai_data(r), "metrics": metrics,
            "outcome": O.effective(r), "script": script_usage(text, scripts) if (text and scripts) else None,
            "items": chat_items(r, tag, ovs.get(r["id"]), rem), "tag": tag, "tag_state": tag_state(r, tag),
        })
    return out


def tag_state(row: dict, tag: Optional[dict]) -> dict:
    """Состояние разметки переписки для страницы: code и подпись."""
    from app.db import text_stamp
    if not row.get("has_text", 1):
        return {"code": "no_text", "label": "Нет текста"}
    if not tag or (not tag.get("status") and not tag.get("result_json")):
        return {"code": "none", "label": "Не размечено"}
    if tag.get("status") in ("queued", "running"):
        return {"code": "interrupted", "label": errors.SELLER_TAG_INTERRUPTED} if tag.get("dead") else \
               {"code": "running", "label": "Размечается"}
    if tag.get("status") == "error":
        if tag.get("error") == errors.SELLER_NO_MESSAGES:
            return {"code": "no_messages", "label": errors.SELLER_NO_MESSAGES}
        return {"code": "error", "label": tag.get("error") or errors.AI_INTERNAL}
    if tag.get("src") != text_stamp(row):
        return {"code": "stale_text", "label": "Текст обновлён после разметки"}
    if (_j(tag.get("phases_json")) or {}) != (ai_data(row).get("phases") or {}):
        return {"code": "analysis_newer", "label": "Разбор пересоздан после разметки"}
    return {"code": "done", "label": "Размечено"}


def _uploads(chats: List[dict]) -> List[dict]:
    by: Dict[str, dict] = {}
    for ch in chats:
        u = by.setdefault(ch["batch_id"], {"batch_id": ch["batch_id"], "at": ch["created_at"], "chats": []})
        u["at"] = min(u["at"] or "", ch["created_at"] or "") or ch["created_at"]
        u["chats"].append(ch)
    ups = sorted(by.values(), key=lambda u: (u["at"] or "", min(c["id"] for c in u["chats"])))
    for k, u in enumerate(ups, 1):
        u["num"], u["first_id"] = k, min(c["id"] for c in u["chats"])
        u["label"] = f"Загрузка {k} · {(u['at'] or '')[8:10]}.{(u['at'] or '')[5:7]}"
        u["stats"] = upload_stats(u["chats"])
        u["tagging"] = {s: sum(1 for c in u["chats"] if c["tag_state"]["code"] == s)
                        for s in ("done", "running", "error", "none", "stale_text", "interrupted", "analysis_newer")}
    return ups


def build_page(operator_id: int, a_batch: str = None, b_batch: str = None, code: str = None,
               cell_batch: str = None, viewer: dict = None) -> Optional[dict]:
    """Всё для /sellers/{id}. sel_b — выбранная загрузка (по умолчанию последняя), sel_a — с чем сравниваем."""
    from app.db import get_seller_notes
    chats = _load(operator_id)
    if not chats:
        return None
    ups = _uploads(chats)
    idx = {u["batch_id"]: k for k, u in enumerate(ups)}
    j = idx.get(b_batch, len(ups) - 1)
    i = idx.get(a_batch, max(j - 1, 0))
    if i >= j and j > 0:
        i = j - 1
    rows = {"error": [], "strength": []}
    for it in T.ITEMS:
        series = [u["stats"]["items"][it["code"]] for u in ups]
        cells = [{"batch_id": u["batch_id"], "text": f"{s['yes']}/{s['applicable']}" if s["applicable"] else "—",
                  "pct": s["pct"], "disputed": s["disputed"], "old": s["old"]} for u, s in zip(ups, series)]
        status = item_status(it["kind"], series, i, j) if len(ups) > 1 and i != j else None
        rows[it["kind"]].append({"code": it["code"], "title": it["title"], "section": it["section"],
                                 "cells": cells, "status": status})
    drill = None
    if code in T.BY_CODE and cell_batch in idx:
        from app.web import _can_access_analysis
        drill = {"code": code, "title": T.BY_CODE[code]["title"], "label": ups[idx[cell_batch]]["label"],
                 "batch_id": cell_batch, "chats": [
                     {"id": c["id"], "client_name": c["client_name"], **c["items"][code],
                      "can_open": bool(viewer) and _can_access_analysis(viewer, c["row"])}
                     for c in ups[idx[cell_batch]]["chats"] if c["items"][code]["state"] in ("yes", "disputed", "no", "na")]}
    a, b = ups[i]["stats"], ups[j]["stats"]
    notes = get_seller_notes(operator_id)
    note = notes.get(ups[j]["batch_id"])
    prev_batch = ups[j - 1]["batch_id"] if j > 0 else None
    if note:
        note = dict(note, result=_j(note.get("result_json")) or {},
                    stale=note.get("src") != note_src(ups[j]["chats"], ups[j - 1]["chats"] if j > 0 else []),
                    other_pair=(j > 0 and i != j - 1),
                    untagged=sum(1 for c in ups[j]["chats"] if c["tag_state"]["code"] != "done"))
    return {
        "operator_id": operator_id, "operator_name": chats[0]["operator_name"], "uploads": ups,
        "sel_a": i, "sel_b": j, "n_chats": len(chats), "first_at": ups[0]["at"],
        "error_rows": rows["error"], "strength_rows": rows["strength"], "drill": drill,
        "kpi": {k: {"a": a.get(k), "b": b.get(k), **score_delta(a, b, k)} for k in ("overall", "chance")},
        "kpi_f4": {"a": a["reach_f4_pct"], "b": b["reach_f4_pct"]},
        "kpi_rem": {"a": a["reminders_pct"], "b": b["reminders_pct"]},
        "note": note, "prev_batch": prev_batch,
        "running": sum(1 for c in chats if c["tag_state"]["code"] == "running"),
        "need_tag": [c["id"] for c in chats if c["tag_state"]["code"] in ("none", "error", "interrupted", "stale_text")
                     and c["data"]],
        "cost_per_chat": COST_PER_CHAT,
        # размечены по старому описанию пункта — баннер «Справочник обновился» (сами не перезапускаются)
        "retag_old": [c["id"] for c in chats if c["tag_state"]["code"] == "done" and any(
            it.get("source") == "ai" and it.get("v") and it["v"] != T.BY_CODE[code]["v"] for code, it in c["items"].items())],
    }


def build_list() -> List[dict]:
    """Все продажники для /sellers: загрузки, тренд, главная проблема, состояние разметки."""
    chats = _load(None)
    by: Dict[int, List[dict]] = {}
    for c in chats:
        by.setdefault(c["operator_id"], []).append(c)
    out = []
    for op, cs in by.items():
        ups = _uploads(cs)
        last, prev = ups[-1]["stats"], (ups[-2]["stats"] if len(ups) > 1 else None)
        top = max((dict(code=it["code"], title=it["title"], **last["items"][it["code"]]) for it in T.ERRORS
                   if last["items"][it["code"]]["applicable"] >= MIN_APPLICABLE and last["items"][it["code"]]["pct"]),
                  key=lambda x: x["pct"], default=None)
        st = {s: sum(1 for c in cs if c["tag_state"]["code"] == s) for s in ("done", "running", "error", "none", "interrupted", "stale_text")}
        out.append({"operator_id": op, "name": cs[0]["operator_name"], "uploads": len(ups), "chats": len(cs),
                    "last_at": ups[-1]["at"], "trend": score_delta(prev, last, "overall") if prev else None,
                    "overall": last["overall"], "top": top, "tagging": st})
    out.sort(key=lambda x: x["name"].lower())
    return out
```

`from app.web import _can_access_analysis` внутри функции — поздний импорт: `app.web` тянет шаблоны и не должен грузиться при импорте сервиса.

- [ ] **Шаг 6. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_base.py -q` → PASS.

---

### Задача 8. Вывод ИИ по загрузке `seller_notes.py`

**Files:**
- Create: `app/services/seller_notes.py`
- Test: `tests/test_seller_notes.py`

- [ ] **Шаг 1. Тесты — создать `tests/test_seller_notes.py`**

```python
"""Вывод ИИ по загрузке продажника: когда писать, один раз, коды — только из справочника."""
import json
import threading

from tests.test_seller_tags import _seller_chat


def _done_tag(db, aid, phases=None, **states):
    """Готовая разметка. phases — как в разборе переписки (у _seller_chat по умолчанию {"reached": 3}),
    иначе состояние будет «разбор пересоздан после разметки», а не «размечено»."""
    a = db.get_analysis_by_id(aid)
    db.save_seller_tag(aid, None, {"src": db.text_stamp(a), "result": {c: {"state": s, "v": 1} for c, s in states.items()},
                                   "raw": {}, "phases": phases or {"reached": 3}, "model": "m"})


def _sync_jobs(monkeypatch, N):
    monkeypatch.setattr(N.jobs, "start", lambda key, fn, *a, **k: fn(*a, **k) or True)


def test_waits_for_running_then_writes_once(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda payload: calls.append(payload) or
                        {"summary": "Стало лучше.", "work_on": [{"code": "e_goals", "text": "спрашивать о целях"},
                                                                {"code": "bogus", "text": "x"}], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    batch = "nb_" + str(id(object()))
    a1, a2 = _seller_chat(batch=batch), None
    op = db.get_analysis_by_id(a1)["operator_id"]
    from app.db import save_analysis, save_chat, save_llm_qualitative
    chat = save_chat(op, "Вася", "v.pdf", 2, 2, {"transcript": "Переписка: Оператор ↔ Вася\n\n[02.10 10:00] Оператор: привет"})
    a2 = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=2, batch_id=batch)
    save_llm_qualitative(a2, "md", "m", data={"phases": {"reached": 2}})
    _done_tag(db, a1, e_goals="yes")
    db.claim_seller_tag(a2)                                  # вторая ещё размечается — ждём
    N.maybe_start(op, batch)
    assert calls == []
    _done_tag(db, a2, phases={"reached": 2}, e_goals="no")
    N.maybe_start(op, batch)
    N.maybe_start(op, batch)                                 # второй вызов — вывод уже есть
    assert len(calls) == 1
    note = db.get_seller_notes(op)[batch]
    res = json.loads(note["result_json"])
    assert note["status"] == "done" and [w["code"] for w in res["work_on"]] == ["e_goals"]


def test_failed_analysis_does_not_block(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    batch = "nf_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    from app.db import save_analysis, save_chat, save_llm_status
    chat = save_chat(op, "Петя", "p.pdf", 2, 2, {"transcript": "x"})
    a2 = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{}]}, stage=2, batch_id=batch)
    save_llm_status(a2, "error", "сбой")                     # разбор упал — разметки нет и не будет
    _done_tag(db, a1, s_warm="yes")
    N.maybe_start(op, batch)
    assert len(calls) == 1 and "1 переписка не размечена" in calls[0]["messages"][0]["content"]


def test_budget_over_no_note(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    monkeypatch.setattr(N.budget, "status", lambda: {"level": "over"})
    monkeypatch.setattr(N, "_ask_note", lambda p: (_ for _ in ()).throw(AssertionError("не должен звать ИИ")))
    batch = "no_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    _done_tag(db, a1, s_warm="yes")
    N.maybe_start(db.get_analysis_by_id(a1)["operator_id"], batch)
```

- [ ] **Шаг 2. Тесты падают.**

- [ ] **Шаг 3. Реализация — `app/services/seller_notes.py`**

```python
"""Вывод ИИ «что изменилось и над чем работать» по загрузке продажника.

maybe_start зовут в конце каждого исполнителя (разметка, разбор, исход). Пишем, когда ждать нечего
(таблица готовности в описании) и вывода ещё нет. Повторно — только кнопкой «Обновить вывод» (force)."""
from __future__ import annotations

import json
import logging
import uuid
from typing import Optional

from app import errors, jobs
from app.db import claim_seller_note, fail_seller_note, get_seller_notes, outcome_dead, save_seller_note
from app.services import budget
from app.services import seller_base as B
from app.services import outcomes as O
from app.services import seller_taxonomy as T
from app.services.llm_analysis import LLMCallError, LLMConfigError, _TIMEOUT_LONG, _call_json_output
from app.services.llm_usage import llm_context, llm_purpose

logger = logging.getLogger("analis.seller_notes")

NOTE_SCHEMA = {"type": "object", "additionalProperties": False,
               "properties": {"summary": {"type": "string"},
                              "work_on": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                          "properties": {"code": {"type": "string"}, "text": {"type": "string"}},
                                          "required": ["code", "text"]}},
                              "praise": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                         "properties": {"code": {"type": "string"}, "text": {"type": "string"}},
                                         "required": ["code", "text"]}}},
               "required": ["summary", "work_on", "praise"]}
NOTE_SYSTEM = """\
Ты наставник продажника. Тебе дают уже посчитанные цифры по двум загрузкам переписок одного продажника
(прошлая и новая) и цитаты. Цифры не пересчитывай и не придумывай новых — объясни их.
summary — 2–4 предложения: что изменилось. work_on — 1–3 пункта «над чем работать», у каждого code —
код пункта справочника из входа. praise — 0–2 пункта о том, что стало лучше, тоже с code.
Пиши просто, по-русски, без канцелярита и без тире-перечислений.
"""


def _analysis_running(ch: dict) -> bool:
    q = B._j(ch["row"].get("llm_qualitative_json"))
    if not isinstance(q, dict) or q.get("status") != "running":
        return False
    from app.db import llm_running_stale
    return not llm_running_stale(q)


def _waiting(chats) -> bool:
    for ch in chats:
        if _analysis_running(ch) or ch["tag_state"]["code"] == "running":
            return True
        r = ch["row"]
        if r.get("outcome_status") == "running" and not outcome_dead(r):
            return True
    return False


def _payload(b: dict, a: Optional[dict]) -> dict:
    def line(u, code):
        s = u["stats"]["items"][code]
        return f"{s['yes']} из {s['applicable']}" if s["applicable"] else "повода не было"
    rows = []
    for it in T.ITEMS:
        c = it["code"]
        st = B.item_status(it["kind"], [a["stats"]["items"][c], b["stats"]["items"][c]], 0, 1) if a else None
        quotes = [ch["items"][c].get("quote") for ch in b["chats"] if ch["items"][c]["state"] == "yes"
                  and ch["items"][c].get("quote")][:2]
        rows.append(f"- {c} «{it['title']}»: было {line(a, c) if a else '—'}, стало {line(b, c)}"
                    + (f", статус: {st['label']}" if st else "") + (f"; цитаты: {' | '.join(quotes)}" if quotes else ""))
    untagged = sum(1 for ch in b["chats"] if ch["tag_state"]["code"] != "done")
    sb, sa = b["stats"], (a["stats"] if a else {})
    head = [f"Новая загрузка: {b['label']}, переписок {sb['n']}" + (f", ещё идут {sb['interim']}" if sb["interim"] else ""),
            f"Прошлая загрузка: {a['label']}" if a else "Прошлой загрузки нет — это первая.",
            f"Средняя оценка ИИ: было {sa.get('overall', '—')}, стало {sb['overall']}",
            f"Шанс купить: было {sa.get('chance', '—')}, стало {sb['chance']}",
            f"Дошли до Ф4: было {sa.get('reach_f4_pct', '—')}%, стало {sb['reach_f4_pct']}%",
            "Критерии (среднее 0–10): " + "; ".join(
                f"{B.SCORE_RU[k]} {(sa.get('scores') or {}).get(k, '—')} → {sb['scores'].get(k, '—')}" for k in B.SCORE_KEYS),
            "Исходы: " + "; ".join(
                f"{lbl} {(sa.get('outcomes') or {}).get(k, '—')} → {sb['outcomes'].get(k, 0)}" for k, lbl in O.OUTCOMES.items())]
    if untagged:
        head.append(f"{untagged} {'переписка не размечена' if untagged == 1 else 'переписки не размечены' if untagged < 5 else 'переписок не размечено'} — вывод без них.")
    content = "\n".join(head) + "\n\nПункты:\n" + "\n".join(rows)
    return {"system": NOTE_SYSTEM, "messages": [{"role": "user", "content": content}]}


@llm_purpose("seller_note")
def _ask_note(payload: dict) -> dict:
    from app.services.seller_tags import tag_model
    return _call_json_output(payload["system"], payload["messages"][0]["content"], NOTE_SCHEMA, 6000,
                             model=tag_model(), timeout=_TIMEOUT_LONG, effort="medium")


def _clean(raw: dict) -> dict:
    def pts(key, lim):
        return [{"code": p["code"], "text": str(p.get("text") or "")[:300]} for p in (raw.get(key) or [])
                if isinstance(p, dict) and p.get("code") in T.BY_CODE and p.get("text")][:lim]
    out = {"summary": str(raw.get("summary") or "").strip()[:1200], "work_on": pts("work_on", 3), "praise": pts("praise", 2)}
    if not out["summary"]:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return out


def _run(operator_id: int, batch_id: str, token: str) -> None:
    try:
        ups = B._uploads(B._load(operator_id))
        idx = {u["batch_id"]: k for k, u in enumerate(ups)}
        if batch_id not in idx:
            fail_seller_note(operator_id, batch_id, token, errors.NOT_FOUND)
            return
        j = idx[batch_id]
        b, a = ups[j], (ups[j - 1] if j > 0 else None)
        with llm_context(operator_id=operator_id, stage=2):
            raw = _ask_note(_payload(b, a))
        src = B.note_src(b["chats"], a["chats"] if a else [])
        save_seller_note(operator_id, batch_id, token, src, a["batch_id"] if a else None, _clean(raw),
                         __import__("app.services.seller_tags", fromlist=["tag_model"]).tag_model())
    except (LLMConfigError, LLMCallError) as e:
        fail_seller_note(operator_id, batch_id, token, str(e))
    except Exception:
        logger.exception("seller note %s/%s failed", operator_id, batch_id)
        fail_seller_note(operator_id, batch_id, token, errors.AI_INTERNAL)


def maybe_start(operator_id: int, batch_id: str, force: bool = False) -> str:
    """→ started | waiting | exists | nothing | budget | busy. force — «Обновить вывод» (кнопка).
    Быстрая проверка «уже есть» — до тяжёлой загрузки данных; окончательная — в claim_seller_note (only_if_absent)."""
    n = get_seller_notes(operator_id).get(batch_id)
    if not force and n and not n["dead"]:
        return "exists" if n["status"] in ("done", "error") else "busy"
    ups = B._uploads(B._load(operator_id))
    idx = {u["batch_id"]: k for k, u in enumerate(ups)}
    if batch_id not in idx:
        return "nothing"
    j = idx[batch_id]
    if _waiting(ups[j]["chats"]) or (j > 0 and _waiting(ups[j - 1]["chats"])):
        return "waiting"
    if not any(ch["tag_state"]["code"] == "done" for ch in ups[j]["chats"]):
        return "nothing"
    st = budget.status()
    if st and st.get("level") == "over":
        return "budget"
    token = claim_seller_note(operator_id, batch_id, only_if_absent=not force)
    if token is None:
        n = get_seller_notes(operator_id).get(batch_id)
        return "exists" if (not force and n and n["status"] in ("done", "error")) else "busy"
    if not jobs.start(f"seller-note-{operator_id}-{uuid.uuid4().hex[:6]}", _run, operator_id, batch_id, token):
        fail_seller_note(operator_id, batch_id, token, errors.AI_INTERNAL)
        return "busy"
    return "started"


def wake(aid: int) -> None:
    """Конец любого исполнителя по переписке (разметка, разбор, исход — успех или ошибка).
    Будим вывод по её загрузке и по следующей загрузке продажника: следующая ждёт и свою, и прошлую загрузку
    (_waiting в maybe_start), поэтому иначе её никто не разбудит — например, при разовой сборке."""
    try:
        from app.db import get_analysis_by_id
        a = get_analysis_by_id(aid)
        if not a or not a.get("batch_id") or int(a.get("stage") or 2) != 2:
            return
        op = a["operator_id"]
        ups = B._uploads(B._load(op))
        idx = {u["batch_id"]: k for k, u in enumerate(ups)}
        j = idx.get(a["batch_id"])
        if j is None:
            return
        for u in ups[j:j + 2]:
            maybe_start(op, u["batch_id"])
    except Exception:
        logger.exception("seller note wake %s failed", aid)
```

При реализации `__import__(...)` заменить обычным импортом `tag_model` в шапке, если `seller_tags` не импортирует `seller_notes` на уровне модуля. В `seller_tags` импорт `seller_notes` поздний, внутри `_after_tag`, поэтому цикла нет.

В `maybe_start` вывод, захваченный с ошибкой (`status = error`), лежит в `get_seller_notes` — автоматом не переписывается. Повтор только кнопкой (force).

- [ ] **Шаг 4. Вызовы из других исполнителей**

`seller_notes.wake(aid)` зовётся в конце **каждого** исполнителя по переписке — и при успехе, и при ошибке. Иначе, если последним, кого ждали, была ошибка, вывод не напишется:
- **разметка** — уже есть: `_after_tag` в `finally` у `run_tag` (задача 6);
- **разбор переписки** — в `finally` двух исполнителей в `app/services/ai_jobs.py`:
  - `_gen_single_worker` (~строка 92): обернуть существующий `try/except` во внешний `try: … finally: _wake_note(aid)`;
  - `_make_chat_md` (~строка 238): там ранние `return` (нет текста, успех, ошибка) — тоже внешний `try/finally` с `_wake_note(rid)`.

  В `_save_chat_analysis` вызова `wake` нет. `after_analysis` там уже поставил разметку в очередь (`queued` = «ждём»), а `finally` сработает после него;
- **исход** — в `app/services/outcomes.py`, в `_run_claimed` и `_run_lazy`: после каждого `run_outcome(aid, token)` в `finally` — `_wake_note(aid)`. Самого `run_outcome` не трогать: там ранние `return` и рекурсивный повтор (`retry=False`). Других вызовов `run_outcome` нет — проверено `grep -rn "run_outcome(" app/`.

Помощник в обоих файлах (поздний импорт — без циклов):

```python
def _wake_note(aid: int) -> None:
    try:
        from app.services import seller_notes
        seller_notes.wake(aid)
    except Exception:
        logger.exception("seller note wake %s failed", aid)
```

Добавить тесты в `tests/test_seller_notes.py`:

```python
def test_note_claim_is_atomic_between_threads(monkeypatch):
    """Два процесса одновременно — вывод пишется один раз (проверка и захват в одной транзакции)."""
    import threading
    from app import db
    batch = "nt_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    got, bar = [], threading.Barrier(2)

    def go():
        bar.wait()
        got.append(db.claim_seller_note(op, batch, only_if_absent=True))
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(1 for t in got if t) == 1
    tok = next(t for t in got if t)
    db.save_seller_note(op, batch, tok, "src", None, {"summary": "x", "work_on": [], "praise": []}, "m")
    assert db.claim_seller_note(op, batch, only_if_absent=True) is None        # уже есть — второй раз не платим


def test_dead_running_note_is_reclaimed(monkeypatch):
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    batch = "nd_" + str(id(object()))
    a1 = _seller_chat(batch=batch)
    op = db.get_analysis_by_id(a1)["operator_id"]
    _done_tag(db, a1, s_warm="yes")
    assert db.claim_seller_note(op, batch)
    monkeypatch.setattr(db, "_seller_dead", lambda owner, pulse: True)       # процесс умер во время записи
    assert N.maybe_start(op, batch) == "started" and len(calls) == 1


def test_wake_starts_next_upload(monkeypatch):
    """Разметка прошлой загрузки закончилась — вывод по следующей, ждавшей её, тоже пишется."""
    from app import db
    from app.services import seller_notes as N
    calls = []
    monkeypatch.setattr(N, "_ask_note", lambda p: calls.append(p) or {"summary": "x", "work_on": [], "praise": []})
    monkeypatch.setattr(N.budget, "status", lambda: None)
    _sync_jobs(monkeypatch, N)
    b1, b2 = "nw1_" + str(id(object())), "nw2_" + str(id(object()))
    a1 = _seller_chat(batch=b1, created_at="2026-10-01T10:00:00")
    op = db.get_analysis_by_id(a1)["operator_id"]
    a2 = _seller_chat(batch=b2, operator_id=op, created_at="2026-11-01T10:00:00")
    _done_tag(db, a2, s_warm="yes")
    db.claim_seller_tag(a1)                                  # прошлая загрузка ещё размечается
    assert N.maybe_start(op, b2) == "waiting"
    _done_tag(db, a1, s_warm="no")
    N.wake(a1)
    assert {n for n, d in db.get_seller_notes(op).items() if d["status"] == "done"} == {b1, b2}
```

`_seller_chat` (задача 3) принимает `operator_id=` и `created_at=`. Порядок загрузок в `_uploads` — по времени их первой переписки; если в задаче 7 он берётся из другого поля, поправить тест. Проверить, что `_seller_dead` вызывается из `claim_seller_note` и `get_seller_notes` по имени модуля: только тогда подмена `db._seller_dead` в тесте сработает.

В `test_both_analysis_save_paths_call_after_analysis` (задача 6) подменить и `seller_notes.wake` — `monkeypatch.setattr(seller_notes, "wake", lambda aid: None)`. Иначе по реальным id в тестовой БД запустятся фоновые задачи вывода.

- [ ] **Шаг 5. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_notes.py tests/test_seller_tags.py tests/test_outcomes.py -q` → PASS.

---

### Задача 9. Доступ, роутер `/sellers`, новые страницы

**Files:**
- Modify: `app/web.py` (после `_sees_all_reports`, ~строка 167)
- Create: `app/routers/sellers.py`
- Modify: `app/main.py:139` (список роутеров)
- Create: `templates/sellers.html`, `templates/seller_base.html`
- Test: `tests/test_seller_pages.py`

- [ ] **Шаг 1. Тесты — создать `tests/test_seller_pages.py`**

```python
"""Страницы базы продажника: доступ, ручная правка, кнопки (ИИ не зовётся)."""
from tests.test_features_nov import _uniq, _user      # первым: импорт приложения создаёт тестовую БД
from tests.test_seller_tags import _seller_chat
from tests.conftest import extract_csrf


def _admin(operator_id=None, seller_base=0):
    from app.db import ensure_operator, get_conn
    op = operator_id if operator_id is not None else None
    u = _user("admin", op)
    if seller_base:
        conn = get_conn()
        conn.execute("UPDATE users SET seller_base = 1 WHERE id = ?", (u["id"],))
        conn.commit()
        conn.close()
    return u


def test_access_matrix():
    from app.db import ensure_operator, get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    main = _admin()
    bound = _admin(ensure_operator(_uniq("bound")))
    bound_on = _admin(ensure_operator(_uniq("bound_on")), seller_base=1)
    operator = _user("operator", ensure_operator(_uniq("opx")))
    for u, ok in ((main, True), (bound, False), (bound_on, True), (operator, False)):
        for url in ("/sellers", f"/sellers/{op}"):
            r = u["client"].get(url)
            assert (r.status_code == 200) == ok, (url, ok, r.status_code)
            if not ok:
                assert r.status_code == 403


def test_override_and_backfill_rights(monkeypatch):
    from app.db import ensure_operator, get_analysis_by_id, get_seller_overrides
    from app.services import seller_tags as S
    monkeypatch.setattr(S, "start_tags", lambda ids, **k: len(ids))
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    bound_on = _admin(ensure_operator(_uniq("bo")), seller_base=1)
    c = bound_on["client"]
    tok = extract_csrf(c.get(f"/sellers/{op}").text)
    r = c.post(f"/sellers/tag/{aid}/override", data={"code": "e_goals", "state": "yes", "back": f"/sellers/{op}",
                                                       "csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303 and get_seller_overrides([aid])[aid] == {"e_goals": "yes"}
    r = c.post("/sellers/backfill", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 403                                  # разовая сборка — только главный админ
    main = _admin()
    tok = extract_csrf(main["client"].get("/sellers").text)
    r = main["client"].post("/sellers/backfill", data={"csrf_token": tok}, follow_redirects=False)
    assert r.status_code == 303


def test_status_json():
    from app.db import get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    d = _admin()["client"].get(f"/sellers/{op}/status").json()
    assert set(d) >= {"state", "total", "done", "failed", "left", "pct"}
```

Проверить по `tests/test_features_nov.py`, как `_user` создаёт клиента и возвращает `id` и `client`. Если сигнатура другая, подстроить `_admin`.

- [ ] **Шаг 2. Тесты падают** — 404.

- [ ] **Шаг 3. `app/web.py`**

После `_sees_all_reports`:

```python
def can_see_seller_base(user: Optional[dict]) -> bool:
    """База продажника: главный админ и админы с галочкой «База продажников» (users.seller_base)."""
    return bool(user) and (_sees_all_reports(user) or (user.get("role") == "admin" and bool(user.get("seller_base"))))


templates.env.globals["can_see_seller_base"] = can_see_seller_base
```

- [ ] **Шаг 4. `app/routers/sellers.py`**

```python
"""База продажника: список продажников и страница каждого (services/seller_base.py)."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import errors
from app.db import get_analysis_by_id, get_seller_rows, set_seller_override
from app.services import budget
from app.services import seller_base as B
from app.services import seller_notes as N
from app.services import seller_tags as S
from app.services import seller_taxonomy as T
from app.web import _budget_note, _error_page, _render, _sees_all_reports, can_see_seller_base, get_current_user

router = APIRouter()


def _gate(request: Request, as_json: bool = False):
    user = get_current_user(request)
    if not user:
        return None, (JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401) if as_json
                      else RedirectResponse(url="/login", status_code=302))
    if not can_see_seller_base(user):
        return None, (JSONResponse({"error": errors.SELLER_NO_ACCESS}, status_code=403) if as_json
                      else _error_page(request, 403, errors.SELLER_NO_ACCESS))
    return user, None


def _back(raw: str, default: str = "/sellers") -> str:
    raw = str(raw or "")
    return raw if raw.startswith("/sellers") and "//" not in raw and "\\" not in raw else default


def _with(url: str, **kw) -> str:
    return url + ("&" if "?" in url else "?") + urlencode(kw)


@router.get("/sellers", response_class=HTMLResponse)
async def sellers_page(request: Request, bf: str = ""):
    user, deny = _gate(request)
    if deny:
        return deny
    sees_all = _sees_all_reports(user)
    need = _backfill_ids() if sees_all else []
    return _render("sellers.html", {
        "request": request, "current_user": user, "sellers": B.build_list(), "sees_all": sees_all,
        "need_n": len(need), "cost": round(len(need) * B.COST_PER_CHAT + _batches(need) * B.COST_PER_NOTE, 1),
        "budget_note": _budget_note(sees_all),
        "bf_note": {"started": "Запущено — переписки размечаются по очереди, страница обновится сама.",
                    "nothing": errors.SELLER_NOTHING, "busy": errors.SELLER_BUSY}.get(bf, ""),
    })


def _backfill_ids():
    """Переписки этапа 2 с готовым разбором и текстом, но без актуальной разметки."""
    chats = B._load(None)
    return [c["id"] for c in chats if c["data"] and c["tag_state"]["code"] in ("none", "error", "interrupted", "stale_text")]


def _batches(ids):
    return len({(get_analysis_by_id(i) or {}).get("batch_id") for i in ids}) if ids else 0


@router.post("/sellers/backfill")
async def sellers_backfill(request: Request):
    user, deny = _gate(request)
    if deny:
        return deny
    if not _sees_all_reports(user):
        return _error_page(request, 403, errors.ONLY_MAIN_ADMIN)
    ids = _backfill_ids()
    if not ids:
        return RedirectResponse(url="/sellers?bf=nothing", status_code=303)
    n = S.start_tags(ids)
    return RedirectResponse(url=f"/sellers?bf={'started' if n else 'busy'}", status_code=303)


def _progress(operator_id: int) -> dict:
    """Ход разметки продажника — для окна хода на странице и для опроса /status (поля как у bf-card в reasons.html)."""
    chats = [c for c in B._load(operator_id) if c["data"]]
    codes = [c["tag_state"]["code"] for c in chats]
    running = codes.count("running")
    done, failed = codes.count("done"), codes.count("error") + codes.count("interrupted")
    total = running + done + failed
    return {"state": "running" if running else "done", "total": total, "done": done, "failed": failed,
            "left": running, "pct": round(100 * (total - running) / total) if total else 100, "current": "",
            "recent": [], "eta_sec": None}


def _n_chats(n: int) -> str:
    return f"{n} " + ("переписку" if n % 10 == 1 and n % 100 != 11 else
                      "переписки" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "переписок")


def _budget_over() -> bool:
    try:
        st = budget.status()
    except Exception:
        return False
    return bool(st) and st.get("level") == "over"


@router.get("/sellers/{operator_id}", response_class=HTMLResponse)
async def seller_page(request: Request, operator_id: int, a: str = "", b: str = "", code: str = "", cell: str = "",
                      tg: str = "", nt: str = ""):
    user, deny = _gate(request)
    if deny:
        return deny
    page = B.build_page(operator_id, a_batch=a or None, b_batch=b or None, code=code or None,
                        cell_batch=cell or None, viewer=user)
    if not page:
        return _error_page(request, 404, errors.SELLER_NOT_FOUND, "Продажник не найден")
    ups = page["uploads"]
    q = {"a": ups[page["sel_a"]]["batch_id"], "b": ups[page["sel_b"]]["batch_id"]}
    return _render("seller_base.html", {
        "request": request, "current_user": user, "p": page, "T": T, "sees_all": _sees_all_reports(user),
        "SCORE_RU": B.SCORE_RU, "SCORE_KEYS": B.SCORE_KEYS,
        "base_q": urlencode(q), "back": f"/sellers/{operator_id}?{urlencode(q)}",
        "prog": _progress(operator_id) if page["running"] else None,
        "budget_over": errors.SELLER_BUDGET_OVER if _budget_over() else "",
        "taxonomy_note": errors.SELLER_TAXONOMY_UPDATED.format(n=_n_chats(len(page["retag_old"]))) if page["retag_old"] else "",
        "budget_note": _budget_note(_sees_all_reports(user)),
        "tg_note": {"started": "Разметка запущена — страница обновится сама.", "busy": errors.SELLER_BUSY,
                    "nothing": errors.SELLER_NOTHING}.get(tg, ""),
        "nt_note": {"started": "Вывод пишется — обновите страницу через минуту.", "busy": errors.SELLER_BUSY,
                    "nothing": errors.SELLER_NOTE_NOTHING, "budget": errors.SELLER_BUDGET_OVER,
                    "waiting": "Ещё идёт разметка или разбор — вывод напишется сам, когда они закончатся."}.get(nt, ""),
    })


@router.get("/sellers/{operator_id}/status")
async def seller_status(request: Request, operator_id: int):
    user, deny = _gate(request, as_json=True)
    if deny:
        return deny
    return JSONResponse(_progress(operator_id))


@router.post("/sellers/tag/{aid}/override")
async def tag_override(request: Request, aid: int, code: str = Form(""), state: str = Form(""), back: str = Form("")):
    user, deny = _gate(request)
    if deny:
        return deny
    a = get_analysis_by_id(aid)
    if not a or int(a.get("stage") or 2) != 2 or code not in T.BY_CODE or state not in ("yes", "no", "na", "ai"):
        return _error_page(request, 404, errors.NOT_FOUND)
    set_seller_override(aid, code, None if state == "ai" else state, user.get("id"))
    return RedirectResponse(url=_back(back), status_code=303)


@router.post("/sellers/{operator_id}/tag")
async def tag_run(request: Request, operator_id: int, ids: str = Form(""), back: str = Form("")):
    """«Разметить N» (ids пуст — все, кому нужно) и «Разметить заново» / «Повторить» у одной переписки."""
    user, deny = _gate(request)
    if deny:
        return deny
    page = B.build_page(operator_id, viewer=user)
    if not page:
        return _error_page(request, 404, errors.SELLER_NOT_FOUND)
    own = {c["id"] for u in page["uploads"] for c in u["chats"] if c["data"]}
    want = [int(x) for x in ids.split(",") if x.strip().isdigit()] if ids else page["need_tag"]
    todo = [i for i in want if i in own]
    if not todo:
        return RedirectResponse(url=_with(_back(back), tg="nothing"), status_code=303)
    n = S.start_tags(todo)
    return RedirectResponse(url=_with(_back(back), tg="started" if n else "busy"), status_code=303)


@router.post("/sellers/{operator_id}/note/{batch_id}")
async def note_refresh(request: Request, operator_id: int, batch_id: str, back: str = Form("")):
    user, deny = _gate(request)
    if deny:
        return deny
    res = N.maybe_start(operator_id, batch_id, force=True)
    return RedirectResponse(url=_with(_back(back), nt=res if res != "exists" else "busy"), status_code=303)
```

`app/main.py`: в импорт роутеров добавить `sellers`, в кортеж `for _r in (...)` — `sellers` после `reasons`.

- [ ] **Шаг 5. `templates/sellers.html`**

Образец шапки и таблицы — `templates/attention.html`, строки 1–80. Структура:

```jinja
{% extends "base.html" %}
{% block title %}Продажники — Analis{% endblock %}
{% block content %}
{% import "_macros.html" as fmt %}
<style>
    .sl-table td { font-size: 16px; }
    .sl-trend.win { color: var(--win-ink); } .sl-trend.lose { color: var(--lose-ink); }
    .sl-top { font-size: 15px; color: #33373F; } .sl-top b { color: var(--lose-ink); font-weight: 600; }
    .sl-muted { color: var(--muted); font-size: 15px; }
</style>
<div class="py-8">
    <div class="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between mb-6">
        <div class="min-w-0 max-w-3xl">
            <h1 class="page-title">Продажники</h1>
            <p class="page-lede">База каждого продажника пополняется с каждой загрузкой: видно, что исправилось, что повторяется и что стало хуже.</p>
        </div>
        {% if sees_all and need_n %}
        <form method="post" action="/sellers/backfill" class="lg:shrink-0" data-confirm-title="Запустить?" data-confirm-ok="Запустить"
              data-confirm="Разметить {{ need_n }} {{ fmt.plural(need_n, 'переписку', 'переписки', 'переписок') }} по базе продажника и написать выводы по загрузкам? Это платно: около {{ cost }} $.{% if budget_note %}&#10;&#10;{{ budget_note }}{% endif %}">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
            <button type="submit" class="btn-primary"><i data-lucide="layers" class="w-4 h-4"></i><span>Собрать базу по старым перепискам</span></button>
        </form>
        {% endif %}
    </div>
    {% if bf_note %}<div class="cmp-note mb-4">{{ bf_note }}</div>{% endif %}
    {% if sellers %}
    <div class="bg-white border border-slate-200 rounded-2xl overflow-hidden">
        <div class="overflow-x-auto">
        <table class="w-full text-sm data-table sl-table">
            <thead><tr class="border-b bg-slate-50">
                <th class="px-5 py-3 text-left">Продажник</th><th class="px-5 py-3 text-left">Загрузок · переписок</th>
                <th class="px-5 py-3 text-left">Последняя загрузка</th><th class="px-5 py-3 text-left">Оценка ИИ</th>
                <th class="px-5 py-3 text-left">Главная проблема сейчас</th><th class="px-5 py-3 text-left">Разметка</th><th class="px-5 py-3"></th>
            </tr></thead>
            <tbody class="divide-y">
            {% for s in sellers %}
            <tr class="align-top">
                <td class="px-5 py-4 font-semibold">{{ s.name }}</td>
                <td class="px-5 py-4 whitespace-nowrap">{{ s.uploads }} · {{ s.chats }}</td>
                <td class="px-5 py-4 whitespace-nowrap text-slate-600">{{ fmt.dt(s.last_at) }}</td>
                <td class="px-5 py-4 whitespace-nowrap">{{ s.overall if s.overall is not none else '—' }}
                    {% if s.trend and s.trend.delta %}<span class="sl-trend {{ 'win' if s.trend.delta > 0 else 'lose' }}">{{ '▲' if s.trend.delta > 0 else '▼' }} {{ s.trend.delta | abs }}</span>{% endif %}</td>
                <td class="px-5 py-4 sl-top">{% if s.top %}<b>{{ s.top.pct }}%</b> · {{ s.top.title }}{% else %}<span class="sl-muted">—</span>{% endif %}</td>
                <td class="px-5 py-4 sl-muted whitespace-nowrap">
                    {% set t = s.tagging %}
                    {% if t.running %}идёт: {{ t.running }}{% elif t.none or t.stale_text %}не размечено: {{ t.none + t.stale_text }}{% elif t.error or t.interrupted %}ошибки: {{ t.error + t.interrupted }}{% else %}готово{% endif %}
                </td>
                <td class="px-5 py-4 text-right"><a href="/sellers/{{ s.operator_id }}" class="btn-secondary text-xs py-1.5"><span>Открыть базу</span><i data-lucide="arrow-right" class="w-3.5 h-3.5"></i></a></td>
            </tr>
            {% endfor %}
            </tbody>
        </table>
        </div>
    </div>
    {% else %}
    <p class="sl-muted">Пока нет загрузок продажников.</p>
    {% endif %}
</div>
{# Подтверждение data-confirm — общий обработчик в base.html; своих скриптов не добавлять, иначе спросит дважды #}
{% endblock %}
```

Проверить, что `btn-primary` существует: `grep -n "btn-primary" static/app.css | head`. `cmp-note`, `cmp-card`, `spin` объявлены в `templates/_outcome_styles.html` — подключить его в начале блока `content`: `{% include "_outcome_styles.html" %}` (так же, как в `reasons.html`).

- [ ] **Шаг 6. `templates/seller_base.html`**

Порядок блоков — из описания, раздел «Страницы». Стили во встроенном `<style>`, токены `--win*`/`--lose*`.

```jinja
{% extends "base.html" %}
{% block title %}База продажника · {{ p.operator_name }} — Analis{% endblock %}
{% block content %}
{% import "_macros.html" as fmt %}
{% set A = p.uploads[p.sel_a] %}{% set Bu = p.uploads[p.sel_b] %}
<style>
    .sb-crumbs { font-size: 15px; color: var(--muted); margin-bottom: 8px; } .sb-crumbs a { color: var(--muted); }
    .sb-delta { font-size: 15px; font-weight: 600; margin-left: 6px; }
    .sb-delta.win { color: var(--win-ink); } .sb-delta.lose { color: var(--lose-ink); } .sb-delta.muted { color: var(--muted); font-weight: 400; }
    .sb-card { background: var(--surface); border: 1px solid var(--line); border-radius: 16px; padding: 22px 26px; }
    .sb-card h2 { font-size: 18px; font-weight: 700; margin: 0 0 8px; }
    .sb-card p, .sb-card li { font-size: 16px; line-height: 1.55; color: #33373F; }
    .sb-flag { font-size: 14px; color: var(--muted); margin-left: 8px; }
    .sb-table td, .sb-table th { font-size: 15px; }
    .sb-table td.sb-sec { background: #F7F6F2; font-weight: 600; color: var(--muted); font-size: 14px; }
    .sb-cell { text-decoration: none; color: var(--ink); font-variant-numeric: tabular-nums; padding: 2px 6px; border-radius: 6px; }
    .sb-cell:hover { background: #EFEDE7; } .sb-cell.sel { outline: 2px solid var(--primary); }
    .sb-cell .q { color: var(--muted); font-size: 13px; }
    .sb-pill { display: inline-block; padding: 3px 10px; border-radius: 9999px; font-size: 14px; font-weight: 500; white-space: nowrap; }
    .sb-pill.win { background: var(--win-bg); color: var(--win-ink); } .sb-pill.lose { background: var(--lose-bg); color: var(--lose-ink); }
    .sb-pill.muted { background: #EFEDE7; color: var(--muted); }
    .sb-drill li { padding: 12px 0; border-top: 1px solid #F0EEE9; list-style: none; }
    .sb-quote { margin-top: 6px; padding: 10px 14px; border-left: 3px solid #D9D5CC; border-radius: 0 10px 10px 0; background: #FAF9F6; font-size: 16px; line-height: 1.5; }
    .sb-note-src { font-size: 14px; color: var(--muted); }
    .sb-link { color: var(--primary); font-size: 15px; text-decoration: none; } .sb-link:hover { text-decoration: underline; }
    .sb-banner { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 20px; justify-content: space-between; }
</style>
{% include "_outcome_styles.html" %}
<div class="py-8">
    <div class="sb-crumbs"><a href="/sellers">Продажники</a> › {{ p.operator_name }}</div>
    <div class="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between mb-6">
        <div class="min-w-0 max-w-3xl">
            <h1 class="page-title">{{ p.operator_name }}</h1>
            <p class="page-lede">{{ p.uploads | length }} {{ fmt.plural(p.uploads | length, 'загрузка', 'загрузки', 'загрузок') }} · {{ p.n_chats }} {{ fmt.plural(p.n_chats, 'переписка', 'переписки', 'переписок') }} · с {{ fmt.dt(p.first_at) }}</p>
        </div>
        {% if p.uploads | length > 1 %}
        <form method="get" action="/sellers/{{ p.operator_id }}" class="flex flex-wrap items-end gap-2 lg:shrink-0">
            <div><label class="field-label" for="sb-b">Сравнить</label>
                <select id="sb-b" name="b" class="field field-sm" onchange="this.form.submit()">
                    {% for u in p.uploads %}<option value="{{ u.batch_id }}"{% if loop.index0 == p.sel_b %} selected{% endif %}>{{ u.label }}</option>{% endfor %}
                </select></div>
            <div><label class="field-label" for="sb-a">с</label>
                <select id="sb-a" name="a" class="field field-sm" onchange="this.form.submit()">
                    {% for u in p.uploads %}<option value="{{ u.batch_id }}"{% if loop.index0 == p.sel_a %} selected{% endif %}>{{ u.label }}</option>{% endfor %}
                </select></div>
            <noscript><button type="submit" class="btn-secondary">Показать</button></noscript>
        </form>
        {% endif %}
    </div>

    {% if tg_note %}<div class="cmp-note mb-4">{{ tg_note }}</div>{% endif %}
    {% if nt_note %}<div class="cmp-note mb-4">{{ nt_note }}</div>{% endif %}
    {# Окно хода разметки — блок bf-card из templates/reasons.html, читает prog (не p!), см. шаг 7 #}
    {% if budget_over and p.need_tag %}
    <div class="cmp-note mb-4 sb-banner"><span>{{ budget_over }}</span>
        <form method="post" action="/sellers/{{ p.operator_id }}/tag" data-confirm-title="Запустить?" data-confirm-ok="Запустить"
              data-confirm="Разметить {{ p.need_tag | length }} {{ fmt.plural(p.need_tag | length, 'переписку', 'переписки', 'переписок') }}? Это платно{% if sees_all %}: около {{ '%.1f' | format(p.need_tag | length * p.cost_per_chat) }} ${% endif %}.{% if budget_note %}&#10;&#10;{{ budget_note }}{% endif %}">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}"><input type="hidden" name="back" value="{{ back }}">
            <button type="submit" class="btn-secondary">Всё равно разметить</button></form></div>
    {% endif %}
    {% if p.retag_old %}
    <div class="cmp-note mb-4 sb-banner"><span>{{ taxonomy_note }}</span>
        <form method="post" action="/sellers/{{ p.operator_id }}/tag" data-confirm-title="Разметить заново?" data-confirm-ok="Разметить"
              data-confirm="Разметить заново {{ p.retag_old | length }} {{ fmt.plural(p.retag_old | length, 'переписку', 'переписки', 'переписок') }}? Это платно{% if sees_all %}: около {{ '%.1f' | format(p.retag_old | length * p.cost_per_chat) }} ${% endif %}.{% if budget_note %}&#10;&#10;{{ budget_note }}{% endif %}">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}"><input type="hidden" name="back" value="{{ back }}">
            <input type="hidden" name="ids" value="{{ p.retag_old | join(',') }}">
            <button type="submit" class="btn-secondary">Разметить заново</button></form></div>
    {% endif %}

    <div class="kpi-row mb-8">
        {% macro kdelta(d, good_up=True) -%}
        {%- if d is not none and d != 0 -%}{%- set up = d > 0 -%}<span class="sb-delta {{ 'win' if up == good_up else 'lose' }}">{{ '▲' if up else '▼' }} {{ d | abs }}</span>{%- endif -%}
        {%- endmacro %}
        <div class="kpi"><div class="kpi-num">{{ p.kpi.overall.b if p.kpi.overall.b is not none else '—' }}{{ kdelta(p.kpi.overall.delta) }}</div>
            <div class="kpi-label">Оценка ИИ{% if p.kpi.overall.note %} · <span class="sb-flag">{{ p.kpi.overall.note }}</span>{% endif %}</div></div>
        <div class="kpi"><div class="kpi-num">{{ p.kpi.chance.b if p.kpi.chance.b is not none else '—' }}<span> из 10</span>{{ kdelta(p.kpi.chance.delta) }}</div>
            <div class="kpi-label">Шанс купить</div></div>
        {% set f4d = (p.kpi_f4.b - p.kpi_f4.a) if (p.kpi_f4.a is not none and p.kpi_f4.b is not none) else none %}
        <div class="kpi"><div class="kpi-num">{{ p.kpi_f4.b if p.kpi_f4.b is not none else '—' }}<span>%</span>{{ kdelta(f4d) }}</div>
            <div class="kpi-label">Дошли до Ф4</div></div>
        {% set rd = (p.kpi_rem.b - p.kpi_rem.a) if (p.kpi_rem.a is not none and p.kpi_rem.b is not none) else none %}
        <div class="kpi"><div class="kpi-num">{{ p.kpi_rem.b if p.kpi_rem.b is not none else '—' }}<span>%</span>{{ kdelta(rd, good_up=False) }}</div>
            <div class="kpi-label">Напоминает слишком часто</div></div>
    </div>

    <div class="sb-card mb-8">
        <h2>Что изменилось — вывод ИИ</h2>
        {% set n = p.note %}
        {% if n and n.status == 'done' and not n.other_pair %}
            <p>{{ n.result.summary }}</p>
            {% if n.result.work_on %}<h3 class="font-semibold mt-4 mb-1">Над чем работать</h3><ul class="list-disc pl-5">{% for w in n.result.work_on %}<li><b>{{ T.BY_CODE[w.code].title }}</b> — {{ w.text }}</li>{% endfor %}</ul>{% endif %}
            {% if n.result.praise %}<h3 class="font-semibold mt-4 mb-1">Стало лучше</h3><ul class="list-disc pl-5">{% for w in n.result.praise %}<li><b>{{ T.BY_CODE[w.code].title }}</b> — {{ w.text }}</li>{% endfor %}</ul>{% endif %}
            <div class="sb-note-src mt-3">{% if n.stale %}Вывод устарел: отметки поменялись после него. {% endif %}{% if n.untagged %}Не размечено переписок: {{ n.untagged }} — вывод без них. {% endif %}</div>
        {% elif n and n.other_pair %}
            <p class="sb-note-src">Вывод ИИ написан для сравнения «{{ Bu.label }}» с предыдущей загрузкой. Цифры ниже — для выбранной пары.</p>
        {% elif n and n.status == 'running' and not n.dead %}<p class="sb-note-src">Вывод пишется…</p>
        {% elif n and n.status == 'error' %}<p class="sb-note-src">{{ n.error | sentence }}</p>
        {% else %}<p class="sb-note-src">Вывода пока нет: он напишется сам, когда переписки загрузки будут размечены.</p>{% endif %}
        <form method="post" action="/sellers/{{ p.operator_id }}/note/{{ Bu.batch_id }}" class="mt-3" data-confirm-title="Написать заново?" data-confirm-ok="Написать"
              data-confirm="Написать вывод ИИ по загрузке заново? Это платно{% if sees_all %}: около 0,05 ${% endif %}.{% if budget_note %}&#10;&#10;{{ budget_note }}{% endif %}">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}"><input type="hidden" name="back" value="{{ back }}">
            <button type="submit" class="btn-secondary"><i data-lucide="refresh-cw" class="w-4 h-4"></i><span>Обновить вывод</span></button>
        </form>
    </div>

    {% macro items_table(title, rows, sections) %}
    <h2 class="font-semibold text-lg mb-3">{{ title }}</h2>
    <div class="bg-white border border-slate-200 rounded-2xl overflow-hidden mb-8"><div class="overflow-x-auto">
    <table class="w-full data-table sb-table">
        <thead><tr class="border-b bg-slate-50"><th class="px-5 py-3 text-left">Пункт</th>
            {% for u in p.uploads %}<th class="px-5 py-3 text-left whitespace-nowrap">{{ u.label }}</th>{% endfor %}
            <th class="px-5 py-3 text-left">{{ A.label }} → {{ Bu.label }}</th></tr></thead>
        <tbody class="divide-y">
        {% for sec in sections %}
            {% set sec_rows = rows | selectattr('section', 'equalto', sec) | list %}
            {% if sec_rows and sections | length > 1 %}<tr><td class="px-5 py-2 sb-sec" colspan="{{ p.uploads | length + 2 }}">{{ T.SECTION_LABELS[sec] }}</td></tr>{% endif %}
            {% for r in sec_rows %}
            <tr><td class="px-5 py-4">{{ r.title }}</td>
                {% for c in r.cells %}<td class="px-5 py-4 whitespace-nowrap">
                    <a class="sb-cell{% if p.drill and p.drill.code == r.code and p.drill.batch_id == c.batch_id %} sel{% endif %}" href="/sellers/{{ p.operator_id }}?{{ base_q }}&code={{ r.code }}&cell={{ c.batch_id }}#drill">{{ c.text }}{% if c.disputed %} <span class="q">· под вопросом {{ c.disputed }}</span>{% endif %}{% if c.old %} <span class="q">· по старому описанию</span>{% endif %}</a></td>{% endfor %}
                <td class="px-5 py-4">{% if r.status %}<span class="sb-pill {{ r.status.tone }}">{{ r.status.label }}</span>{% endif %}</td></tr>
            {% endfor %}
        {% endfor %}
        </tbody>
    </table></div></div>
    {% endmacro %}
    {{ items_table('Ошибки', p.error_rows, ['f2', 'f3', 'f4', 'talk']) }}
    {% if p.drill and p.drill.code.startswith('e_') %}{% include "_seller_drill.html" %}{% endif %}
    {{ items_table('Сильные стороны', p.strength_rows, ['strength']) }}
    {% if p.drill and p.drill.code.startswith('s_') %}{% include "_seller_drill.html" %}{% endif %}

    {# «Критерии и фазы» и «Загрузки» — см. шаг 7 #}
</div>
{% endblock %}
```

Создать `templates/_seller_drill.html` — раскрытие ячейки с ручной правкой:

```jinja
{% set d = p.drill %}
<div id="drill" class="sb-card mb-8">
    <h2>{{ d.title }} · {{ d.label }}</h2>
    <ul class="sb-drill">
    {% for c in d.chats %}
        <li>
            <div class="flex flex-wrap items-center gap-3">
                <b>{{ c.client_name }}</b>
                {% set lbl = {'yes': 'есть', 'no': 'нет', 'na': 'повода не было', 'disputed': 'под вопросом'}[c.state] %}
                <span class="sb-pill {{ 'lose' if (c.state == 'yes' and d.code.startswith('e_')) else 'win' if c.state == 'yes' else 'muted' }}">{{ lbl }}</span>
                <span class="sb-note-src">{{ {'user': 'отмечено вручную', 'code': 'по разбору', 'ai': 'ИИ, с проверкой'}.get(c.source, '') }}</span>
                {% if c.can_open %}<a class="sb-link" href="/analysis/{{ c.id }}#a{{ c.id }}">Открыть разбор</a>{% endif %}
            </div>
            {% if c.quote %}<div class="sb-quote">{{ c.quote }}</div>{% endif %}
            {% if c.why %}<div class="sb-note-src mt-1">{{ c.why }}</div>{% endif %}
            {% if c.check_note %}<div class="sb-note-src mt-1">{{ c.check_note }}</div>{% endif %}
            <form method="post" action="/sellers/tag/{{ c.id }}/override" class="flex flex-wrap items-center gap-2 mt-2">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}"><input type="hidden" name="code" value="{{ d.code }}">
                <input type="hidden" name="back" value="{{ back }}&code={{ d.code }}&cell={{ d.batch_id }}#drill">
                <select name="state" class="field field-sm" aria-label="Поправить отметку">
                    <option value="ai">как решили ИИ и разбор</option><option value="yes">есть</option><option value="no">нет</option><option value="na">повода не было</option>
                </select>
                <button type="submit" class="btn-secondary text-xs py-1.5">Сохранить</button>
            </form>
        </li>
    {% else %}<li class="sb-note-src">В этой загрузке пункт не размечен.</li>{% endfor %}
    </ul>
</div>
```

- [ ] **Шаг 7. «Критерии и фазы», «Загрузки», окно хода**

В конец `seller_base.html`, перед `</div>{% endblock %}`:
- **«Критерии и фазы».** Таблица в той же карточке. Строки:
  - 6 критериев: подписи из `B.SCORE_RU` (передать в контекст как `SCORE_RU`, ключи `B.SCORE_KEYS`), значения `u.stats.scores[k]`;
  - «Общая оценка» — `u.stats.overall`;
  - «Шанс купить» — `u.stats.chance`;
  - «Дошли до Ф2/Ф3/Ф4» — `u.stats.reach[k]` из `u.stats.n`;
  - «Выполнили Ф2/Ф3/Ф4» — `u.stats.achieved[k]`;
  - «Купил / Отказался / Пропал / Пока не ясно» — `u.stats.outcomes`;
  - «Медиана ответа» — `u.stats.median_response` в минутах, `(v / 60) | round | int` и « мин»;
  - «Шлёт скрипт дословно» — `u.stats.script` хранится долей 0..1: показывать `(v * 100) | round | int` и «%».

  Пустое значение (`none`) — «—».

  Столбцы — загрузки. У загрузок со старой шкалой (`u.stats.scale == 'old'`) в заголовке пометка «старая шкала».
- **«Загрузки».** Лента: для каждой `u` — `u.label`, число переписок, «ещё идут: N», ссылка «Отчёт» на `/analysis/{{ u.first_id }}`, состояние разметки из `u.tagging`.
  - Под загрузкой — список переписок, у которых `c.tag_state.code` не `done` и не `none`: имя клиента, пометка `c.tag_state.label` («Текст обновлён после разметки», «Разбор пересоздан после разметки», текст ошибки, «прервалась») и кнопка. Для `error` / `interrupted` — «Повторить», для `stale_text` / `analysis_newer` — «Разметить заново». Кнопка — форма `POST /sellers/{{ p.operator_id }}/tag` с `ids={{ c.id }}`, `back`, `csrf_token` и `data-confirm` («Это платно{% if sees_all %}: около 0,2 ${% endif %}.{% if budget_note %}&#10;&#10;{{ budget_note }}{% endif %}»). Для `no_text` / `no_messages` / `running` — только пометка, без кнопки.
  - Если `p.need_tag` не пуст и `budget_over` пуст — форма `POST /sellers/{{ p.operator_id }}/tag` с `back` и кнопкой «Разметить {{ p.need_tag | length }}». В `data-confirm` сумма только при `sees_all`: `'%.1f' | format(p.need_tag | length * p.cost_per_chat)`. Остальным — «Это платно.» без цифр, как требует описание (суммы — только главному админу).
- **Окно хода.** Скопировать из `templates/reasons.html`:
  - правила `.bf-*` (строки ~19–39) — в `<style>` страницы; `.cmp-card`, `.spin`, `.cmp-note` уже приходят из `_outcome_styles.html`;
  - разметку карточки `bf-card` (блок `{% if p %}…` после `.rs-kpis`);
  - скрипт опроса (последний `<script>`).

  Поменять:
  - **в скопированной разметке все `p.` заменить на `prog.`** (`prog.done`, `prog.failed`, `prog.state`, `prog.total`, `prog.pct`, `prog.left`, `prog.current`). Здесь `p` — словарь страницы, у него этих ключей нет: сложение неопределённых `p.done + p.failed` уронит страницу с ошибкой 500, пока идёт разметка;
  - условие показа — `{% if prog %}` (роутер кладёт `prog` только когда `p.running`);
  - условие у скрипта опроса — тоже: `{% if p and p.state == 'running' %}` → `{% if prog and prog.state == 'running' %}`. Иначе опрос молча не подключится и страница сама не обновится;
  - ссылки `need_ai` / `bf_note` из `reasons.html` убрать — здесь их нет;
  - адрес опроса — `/sellers/{{ p.operator_id }}/status`;
  - заголовок — «Идёт разметка переписок»;
  - по окончании — `location.reload()` вместо `bf=finished`;
  - блок «Только что» (`recent`) не нужен — убрать из разметки и `render`.

  Ставить окно сразу под заметками `tg_note` / `nt_note`.
- Своих скриптов подтверждения не добавлять: `data-confirm` обрабатывает общий обработчик в `base.html` (~строка 440).

Добавить тест страницы, пока идёт разметка (ловит `p.` вместо `prog.`), в `tests/test_seller_pages.py`:

```python
def test_page_while_tagging_runs():
    from app.db import claim_seller_tag, get_analysis_by_id
    aid = _seller_chat()
    op = get_analysis_by_id(aid)["operator_id"]
    claim_seller_tag(aid)                                   # переписка в очереди разметки
    r = _admin()["client"].get(f"/sellers/{op}")
    assert r.status_code == 200 and "Идёт разметка переписок" in r.text
```

- [ ] **Шаг 8. Тесты проходят** — `venv/bin/python -m pytest tests/test_seller_pages.py tests/test_seller_base.py -q` → PASS.

---

### Задача 10. Галочка доступа и ссылки в существующих шаблонах

**Files:**
- Modify: `app/routers/admin.py` (рядом с `admin_reset_password`, ~387) и `admin_operators_page` (~280–313)
- Modify (последними, после рестарта — см. задачу 11): `templates/admin_operators.html` (~145–175), `templates/base.html` (меню ~227 и мобильное ~332), `templates/_admin_operator.html`, `templates/dashboard.html` (шапка отчёта)
- Test: `tests/test_seller_pages.py`

- [ ] **Шаг 1. Тест**

```python
def test_toggle_seller_base_only_main_admin():
    from app.db import ensure_operator, get_user_by_id
    target = _admin(ensure_operator(_uniq("tg")))
    main = _admin()
    tok = extract_csrf(main["client"].get("/admin/operators").text)
    r = main["client"].post(f"/admin/users/{target['id']}/seller-base", data={"on": "1", "csrf_token": tok},
                            follow_redirects=False)
    assert r.status_code == 303 and get_user_by_id(target["id"])["seller_base"] == 1
    other = _admin(ensure_operator(_uniq("tg2")), seller_base=1)
    tok2 = extract_csrf(other["client"].get("/sellers").text)
    r = other["client"].post(f"/admin/users/{target['id']}/seller-base", data={"on": "0", "csrf_token": tok2},
                             follow_redirects=False)
    assert r.status_code == 403 and get_user_by_id(target["id"])["seller_base"] == 1
    op_user = _user("operator", ensure_operator(_uniq("tgo")))
    r = main["client"].post(f"/admin/users/{op_user['id']}/seller-base", data={"on": "1", "csrf_token": tok},
                            follow_redirects=False)
    assert get_user_by_id(op_user["id"])["seller_base"] in (0, None)      # оператору галочку не ставим
```

- [ ] **Шаг 2. Роут в `app/routers/admin.py`**

```python
@router.post("/admin/users/{user_id}/seller-base")
async def admin_seller_base(user_id: int, request: Request, on: str = Form("")):
    """Галочка «База продажников» — только главный админ и только администраторам."""
    user, deny = _admin_gate(request)
    if deny:
        return deny
    target = get_user_by_id(user_id)
    if not target or target.get("role") != "admin":
        return RedirectResponse(url="/admin/operators?sb=nouser#users", status_code=303)
    set_user_seller_base(user_id, on == "1")
    logger.info("seller_base for user id=%s set to %s by %s", user_id, on == "1", user.get("username"))
    return RedirectResponse(url="/admin/operators?sb=ok#users", status_code=303)
```

Импорт `set_user_seller_base` из `app.db`. `list_users_brief` в `app/db.py` дополнить столбцом `u.seller_base`.

- [ ] **Шаг 3. Тест проходит** — `venv/bin/python -m pytest tests/test_seller_pages.py -q` → PASS.

- [ ] **Шаг 4. Правки существующих шаблонов — подготовить, но сохранять в задаче 11 после рестарта**

Копии `.before_seller` и черновики правок держать в `$S`. Везде проверка `can_see_seller_base is defined`, чтобы до рестарта шаблон не падал.

- `templates/base.html`, верхнее меню. В ветке `{% else %}` (не оператор) после ссылки «Статистика»:

```jinja
                            {% if can_see_seller_base is defined and can_see_seller_base(current_user) %}
                            <a href="/sellers" class="nav-link px-3 py-1.5 text-slate-700 hover:text-slate-900 flex items-center gap-1.5 rounded-lg hover:bg-slate-100" title="База каждого продажника: что исправилось и что повторяется">
                                <i data-lucide="layers" class="w-4 h-4"></i>
                                <span>Продажники</span>
                            </a>
                            {% endif %}
```

  То же в мобильном меню, в разметке его пунктов (`flex items-center gap-2.5 px-3 py-2.5 …`). Проверить на 1512px, что меню помещается. Если нет — согласовать с владельцем перенос пункта в профиль: раньше меню уже разгружали до «4 пункта + поиск + кнопка».
- `templates/admin_operators.html`, таблица пользователей:
  - новый столбец «База продажников» между «Роль» и «Новый пароль»;
  - у админов (`u.role == 'admin' and u.operator_id`) — форма `POST /admin/users/{{ u.id }}/seller-base` с `on` = `'0' if u.seller_base else '1'` и кнопкой «Дать доступ» / «Убрать доступ»;
  - у главного админа — «всегда»; у операторов — «—»;
  - плашка `sb=ok` — «Доступ к базе продажников изменён.»;
  - заголовок раздела «Пароли пользователей» → «Пользователи».
- `templates/_admin_operator.html` — рядом с заголовком раздела «Динамика» ссылка `{% if can_see_seller_base is defined and can_see_seller_base(current_user) %}<a href="/sellers/{{ operator.id }}" class="btn-secondary">База продажника →</a>{% endif %}`. Имя переменной оператора сверить с шаблоном.
- `templates/dashboard.html` — в шапке отчёта рядом с плашкой этапа (`rp-stage`, ~529): `{% if cur_stage == 2 and can_see_seller_base is defined and can_see_seller_base(current_user) and analysis.operator_id %}<a class="rp-link" href="/sellers/{{ analysis.operator_id }}">База продажника →</a>{% endif %}`. Переменную с `operator_id` сверить: в контексте страницы есть `db_analysis` или `analysis`.

---

### Задача 11. Проверка и выкатка

- [ ] **Шаг 1. Полный прогон** — `cd /root/analis && timeout 900 venv/bin/python -m pytest tests -q -x`. Expected: все PASS.

- [ ] **Шаг 2. Тестовая копия (без ключа ИИ — платных вызовов нет)**

Как в плане 1, задача 4, шаг 1. На копии:
1. Проверить миграцию: `sqlite3 $S/test.db "SELECT id, role, seller_base FROM users"`. Галочка стоит у админа со своими загрузками этапа 2, у остальных — нет.
2. Временно сохранить правки существующих шаблонов в рабочие файлы **нельзя** — они сразу уйдут на рабочий сайт. Поэтому на копии проверяются только новые страницы (`/sellers`, `/sellers/{id}`), а меню и ссылки — после выкатки.
3. Разметку без ИИ имитировать прямо в `test.db`: `save_seller_tag` по нескольким перепискам двух загрузок одного продажника, например Dexter — у него 2 загрузки. Скрипт:

```bash
ANALIS_DB_PATH=$S/test.db PYTHONPATH=/root/analis venv/bin/python - <<'EOF'
from app.db import get_seller_rows, save_seller_tag, text_stamp
from app.services.seller_base import ai_data
import random
random.seed(1)
for r in get_seller_rows():
    res = {c: {"state": random.choice(["yes", "no", "no"]), "v": 1, "quote": "пример цитаты"} for c in
           ["e_goals", "e_no_argument", "e_missed_signal", "s_warm", "s_story"]}
    save_seller_tag(r["id"], None, {"src": text_stamp(r), "result": res, "raw": {}, "phases": ai_data(r).get("phases"), "model": "test"})
EOF
```

4. Скриншоты 1512×950 под shotadmin — `/sellers`, `/sellers/{id Dexter}`, раскрытая ячейка. Сверить с `attention.html` и `analyses.html`:
   - заголовок и подпись;
   - карточки таблиц;
   - размер текста 15–16px;
   - пилюли статусов зелёные и красные по смыслу;
   - KPI-ряд как на «Причинах»;
   - нет обрезанного текста.

   Поиск похожих экранов в Refero: «coaching progress dashboard», «performance over time table».
5. Ручная правка в раскрытой ячейке сохраняется и показывает «отмечено вручную».
6. Убрать тестовую копию: план 1, задача 4, шаг 3.

- [ ] **Шаг 3. Ревью** — агент-ревьюер по всем новым и изменённым Python-файлам и новым шаблонам. Замечания исправить, тесты прогнать снова.

- [ ] **Шаг 4. Выкатка, в этом порядке**
1. Бэкап: `sqlite3 data/analis.db ".backup $S/before_seller.db"`.
2. Проверить, что работа ИИ не идёт (запрос из плана 1, задача 4, шаг 4). Ожидаемо `0|0|0|0`.
3. `systemctl restart analis`, `/login` → 200.
4. Сохранить правки существующих шаблонов из задачи 10, шаг 4.
5. Проверить на рабочем сайте под главным админом:
   - пункт «Продажники» в меню;
   - `/sellers` открывается;
   - у админа без галочки пункта нет, а `/sellers` даёт «нет доступа». Проверить по коду и тестам, под чужим логином не входить.
6. Сообщить владельцу: разметка рабочих данных не запускалась. Кнопка «Собрать базу по старым перепискам» на `/sellers` — у него; в подтверждении сумма около 9 $.

**Платные запуски на рабочих данных — только по нажатию владельца.** Сказать владельцу явно, какие пути после выкатки сами запустят платную разметку (≈ 0,18 $ за переписку):
- новые загрузки продажников — если включён автозапуск ИИ (`AI_AUTO_BLOCKS`);
- «Пересоздать» разбор у переписки этапа 2 — его может нажать и оператор;
- массовая перегенерация разборов в админке ИИ — разметит все переписки этапа 2, у которых её нет: на 47 переписок ≈ 8 $.
