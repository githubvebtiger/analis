# «Успешные и неуспешные» — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Новое меню; исход и причина у каждой переписки продажника с базой причин; наборы переписок; разбор набора ИИ (Opus).

**Architecture:** Исход хранится в колонках `analyses` и определяется фоновой задачей с захватом в БД (как `claim_llm_running`). Наборы и их разборы — три новые таблицы. Логика — в `app/services/outcomes.py` (исходы) и `app/services/outcome_sets.py` (наборы и разбор). Страницы — роутеры `app/routers/reasons.py` и `app/routers/outcome_sets.py`, шаблоны с общими вкладками «Сравнения». Разбор набора повторяет устройство сравнения двух переписок (`app/services/chat_compare.py`): строгая схема ответа, сверка цитат, фоновая задача, история.

**Tech Stack:** FastAPI, Jinja2, SQLite (WAL), httpx → Claude API, pytest + TestClient.

**Spec:** `docs/superpowers/specs/2026-12-18-uspeshnye-i-neuspeshnye-design.md`.

---

## Правила проекта (читать до начала)

- Проект **не git**: вместо коммитов — копия файла перед правкой в скретчпад
  (`/tmp/claude-0/-root-analis/82cb3207-68c4-4f22-b56e-52e0b40c09a6/scratchpad/`).
- Тесты: `cd /root/analis && venv/bin/python -m pytest -q -p no:cacheprovider <путь>`. После прогона удалить
  `__pycache__` вне `venv` (`find . -path ./venv -prune -o -name __pycache__ -type d -exec rm -rf {} +`).
- **Шаблоны (`templates/*.html`) на боевом сайте подхватываются сразу при сохранении, Python — только после
  рестарта.** Шаблон, которому нужна новая переменная/фильтр/маршрут, правится последним и сразу перед рестартом.
  Новые файлы шаблонов, на которые ссылается только новый код, безопасны.
- Выкатка части (в конце каждой части): ревьюер-агент → `sqlite3 data/analis.db ".backup <скретчпад>/analis_before_<часть>.db"`
  → проверить, что не идёт ИИ-задача пользователя (`journalctl -u analis --since "-10 min" | grep -i "job\|llm"`)
  → `systemctl restart analis` → `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8082/login` = 200.
- После правок Tailwind-классов — `deploy/build_css.sh`. В плане новые классы Tailwind не вводятся: стили
  страниц — во встроенном `<style>`, как в `compare.html`.
- Ошибки — словами по-русски, тексты в `app/errors.py`.
- **Платные запросы на боевых данных не запускать** (кнопки «Определить для всех», «Разобрать набор» нажимает владелец).
- Тесты ИИ — только подменой `_call_claude_structured` в модуле сервиса; `jobs.start` в тестах выполняет функцию сразу.

## Карта файлов

| Файл | Что |
|---|---|
| `templates/base.html` | меню (часть A) |
| `app/services/llm_analysis.py` | параметр `model` у `_call_claude_structured`/`_call_json_output` |
| `app/services/llm_usage.py` | назначения `outcome`, `outcome_set` |
| `app/errors.py` | тексты ошибок исходов и наборов |
| `app/db.py` | колонки исхода; таблицы наборов и разборов; функции; чистка при удалении |
| `app/services/outcomes.py` (новый) | списки исходов и причин, эффективный исход, промпт и вызов ИИ, фоновые задачи |
| `app/services/outcome_sets.py` (новый) | доступ к наборам, состав, проверка запуска, промпт разбора, проверка ответа, фазы, отпечаток |
| `app/routers/reasons.py` (новый) | `/compare/reasons`, правка/повтор исхода, «Определить для всех», статус |
| `app/routers/outcome_sets.py` (новый) | `/compare/sets…` |
| `app/routers/upload.py` | автоопределение исхода; загрузка в набор (`to_set`) |
| `app/main.py` | подключение роутеров |
| `templates/_compare_tabs.html`, `_outcome_cell.html`, `reasons.html`, `outcome_sets.html`, `outcome_set.html` (новые) | страницы |
| `templates/compare.html`, `templates/upload.html` | вкладки; поле `to_set` |
| `tests/test_menu.py`, `tests/test_outcomes.py`, `tests/test_outcome_sets.py` (новые) | тесты |

---

# Часть A. Меню

### Task 1: Новое меню

**Files:** Modify `templates/base.html:203-304`; Test `tests/test_menu.py`

- [ ] **Step 1: тест**

```python
"""Верхнее меню: в строке — ежедневная работа, Админка и Методичка — в меню профиля."""
import time

from fastapi.testclient import TestClient

from app.db import create_user, ensure_operator
from app.main import app
from tests.conftest import login_client


def _login(role, op=None):
    name = f"menu_{role}_{time.time_ns()}"
    create_user(name, "testpass12345", role=role, operator_id=op)
    return login_client(TestClient(app), name, "testpass12345")


def _parts(html):
    row = html.split("<!-- Nav Links -->")[1].split("<!-- User Menu -->")[0]
    prof = html.split('class="user-dropdown')[1].split('id="mobile-nav"')[0]
    return row, prof


def test_admin_menu():
    row, prof = _parts(_login("admin").get("/analyses").text)
    for t in ("Все анализы", "Внимание", "Сравнение", "Статистика"):
        assert f"<span>{t}</span>" in row
    for t in ("Админка", "Методичка", "Мой кабинет", "<span>Поиск</span>", "<span>Загрузить</span>"):
        assert t not in row
    for t in ("Админка", "Настройки", "Методичка", "Выйти"):
        assert t in prof


def test_operator_menu():
    op = ensure_operator(f"menu_op_{time.time_ns()}")
    row, prof = _parts(_login("operator", op).get("/my").text)
    for t in ("Мой кабинет", "Внимание", "Сравнение"):
        assert f"<span>{t}</span>" in row
    for t in ("Статистика", "Все анализы", "Админка", "Методичка"):
        assert t not in row
    assert "Админка" not in prof and "Методичка" in prof


def test_search_and_upload_buttons():
    html = _login("admin").get("/analyses").text
    tail = html.split("<!-- User Menu -->")[1]
    assert 'href="/search"' in tail and 'aria-label="Поиск"' in tail
    assert 'href="/upload"' in tail and "Загрузить" in tail
```

- [ ] **Step 2:** `venv/bin/python -m pytest -q -p no:cacheprovider tests/test_menu.py` → FAIL.
- [ ] **Step 3: правка `templates/base.html`** (копия в скретчпад до правки).
  - В блоке `<!-- Nav Links -->` ветка `operator`: оставить ссылки `/my`, `/attention`, `/compare`; удалить `/search`, `/upload`, `/methodology`.
  - Ветка админа: оставить `/analyses`, `/attention`, `/compare`, `/statistics`; удалить `/admin`, `/search`, `/upload`, `/methodology`.
  - В `<!-- User Menu -->` перед `<div class="user-menu relative">` вставить (внутри `{% if current_user %}`):

```html
                    <a href="/search" class="nav-link w-9 h-9 flex items-center justify-center rounded-lg text-slate-700 hover:text-slate-900 hover:bg-slate-100" aria-label="Поиск" title="Поиск">
                        <i data-lucide="search" class="w-4 h-4"></i>
                    </a>
                    <a href="/upload" class="btn-primary" style="padding: 7px 14px">
                        <i data-lucide="upload" class="w-4 h-4"></i><span>Загрузить</span>
                    </a>
```
    (`.btn-primary` объявлен во встроенном `<style>` самого `base.html` — `grep -n "\.btn-primary" templates/base.html`.
    Классы вида `hidden sm:…` не добавлять: в собранном `app.css` их нет, а `.hidden` перекроет кнопку.)
  - В `user-dropdown` после разделителя, перед «Сменить пароль»:

```html
                            {% if current_user.role != 'operator' %}
                            <a href="/admin" class="flex items-center gap-2.5 px-3 py-2 text-sm text-slate-700 rounded-xl hover:bg-slate-100 transition-colors">
                                <i data-lucide="shield" class="w-4 h-4 text-slate-500"></i><span>Админка</span>
                            </a>
                            {% endif %}
```
    и текст «Сменить пароль» → «Настройки». Перед «Выйти» — `<div class="border-t border-slate-100 my-1"></div>`.
  - Мобильное меню (`#mobile-nav`) не трогать.
- [ ] **Step 4:** тесты меню + `tests/test_web.py tests/test_ux_audit.py` → PASS (если старые тесты ждут «Админка» в строке — поправить их ожидания на меню профиля).
- [ ] **Step 5:** скриншот 1280/1440 на копии сайта (процедура копии — память `test-copy-of-site.md`), ревьюер. Шаблон живой — рестарт не нужен.

---

# Часть B. Исходы и база причин

### Task 2: Модель в вызове ИИ, назначения учёта, тексты ошибок

**Files:** Modify `app/services/llm_analysis.py:806-870`, `app/services/llm_usage.py:18-27`, `app/errors.py` (конец файла); Test `tests/test_outcomes.py`

- [ ] **Step 1: тест** (создать `tests/test_outcomes.py`)

```python
"""Исход переписки продажника и база причин."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import extract_csrf, login_client


def test_structured_call_takes_model(monkeypatch):
    import app.services.llm_analysis as L
    seen = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"content": [{"type": "text", "text": "{\"x\": 1}"}], "stop_reason": "end_turn"}

    monkeypatch.setattr(L, "_send", lambda payload, timeout=None: (seen.update(payload), R())[1])
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    tool = {"name": "t", "input_schema": {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}}
    assert L._call_claude_structured("s", "u", tool, model="claude-opus-5-5") == {"x": 1}
    assert seen["model"] == "claude-opus-5-5"
    L._call_claude_structured("s", "u", tool)
    assert seen["model"] == "claude-sonnet-5-5"


def test_usage_purposes():
    from app.services.llm_usage import PURPOSES, PURPOSE_RU
    assert {"outcome", "outcome_set"} <= set(PURPOSES)
    assert PURPOSE_RU["outcome"] == "Исход переписки" and PURPOSE_RU["outcome_set"] == "Разбор набора"
```

- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: реализация**
  - `_call_json_output(system, user, schema, max_tokens, model=None)`: `"model": model or _model()`.
  - `_call_claude_structured(system, user, tool, max_tokens=4000, model=None)`: первой строкой `m = model or _model()`;
    `if m.startswith(_NO_FORCED_TOOL): return _call_json_output(system, user, _strict_schema(tool["input_schema"]), max_tokens * 2, model=m)`;
    в `payload` `"model": m`; в ветке `"tool_choice" in body` — `_call_json_output(..., max_tokens * 2, model=m)`.
  - `llm_usage.py`: `PURPOSES = ("analysis", "block3", "group", "qa", "compare", "conclusions", "outcome", "outcome_set", "other")`,
    в `PURPOSE_RU` — `"outcome": "Исход переписки"`, `"outcome_set": "Разбор набора"`.
  - `errors.py`, в конец:

```python
# ── Исходы и наборы ──────────────────────────────────────────────────────────
OUTCOME_NO_TEXT = "У переписки не сохранён текст — исход не определить. Загрузите её файл ещё раз."
OUTCOME_INTERRUPTED = "Определение исхода прервалось — нажмите «Определить заново»."
SET_NOT_FOUND = "Набор не найден — возможно, его удалили."
SET_TITLE_EMPTY = "Введите название набора."
SET_FULL = "В наборе не больше 20 переписок — уберите лишние, чтобы добавить новые."
SET_ONLY_OWNER = "Менять состав набора может только тот, кто его создал."
SET_RUN_FAILED = "Разобрать набор не получилось — попробуйте ещё раз."
```
- [ ] **Step 4:** прогон `tests/test_outcomes.py tests/test_chat_compare.py tests/test_ai_robustness.py tests/test_usage_regen.py` → PASS.

### Task 3: Колонки исхода и функции БД

**Files:** Modify `app/db.py` (миграция в `init_db` после блока `interim_at`; новые функции — новый раздел в конце файла); Test `tests/test_outcomes.py`

- [ ] **Step 1: тест** (дописать)

```python
from app.db import (claim_outcome_running, create_user, ensure_operator, fail_outcome, get_conn,
                    get_outcome_rows, save_analysis, save_chat, save_outcome_ai, set_outcome_user)


def _uniq(p):
    return f"{p}_{time.time_ns()}"


def mk_chat(op, uploader, client=None, stage=2, lines=None, text=True):
    client = client or _uniq("Клиент")
    lines = lines or ["[01.10 10:00] Оператор: привет", f"[01.10 10:05] {client}: дорого, денег нет"]
    tr = (f"Переписка: Оператор ↔ {client}\n\n" + "\n".join(lines)) if text else ""
    chat_id = save_chat(op, client, f"{client}.pdf", len(lines), 2, {"transcript": tr})
    return save_analysis(chat_id, op, len(lines), len(lines), {}, {}, {}, stage=stage, uploaded_by=uploader,
                         batch_id=_uniq("b"))


@pytest.fixture
def seller():
    op = ensure_operator(_uniq("out_op"))
    name = _uniq("out_user")
    uid = create_user(name, "testpass12345", role="operator", operator_id=op)
    return {"op": op, "uid": uid, "client": login_client(TestClient(app), name, "testpass12345")}


def test_claim_save_and_rows(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    src = claim_outcome_running(aid)
    assert src                                  # отметка текста = created_at
    assert claim_outcome_running(aid) is None   # второй захват — нет
    row, = get_outcome_rows([aid])
    assert row["outcome_status"] == "running" and row["has_text"] == 1 and row["client_name"]
    save_outcome_ai(aid, {"outcome": "refused", "reason_code": "no_money", "reason": "нет денег", "quote": "", "src": src})
    row, = get_outcome_rows([aid])
    assert row["outcome_status"] is None and json.loads(row["outcome_ai"])["reason_code"] == "no_money"
    assert claim_outcome_running(aid)           # снова можно
    fail_outcome(aid, "сбой")
    row, = get_outcome_rows([aid])
    assert row["outcome_status"] == "error" and row["outcome_error"] == "сбой"
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": ""}, seller["uid"])
    row, = get_outcome_rows([aid])
    assert json.loads(row["outcome_user"])["outcome"] == "bought" and row["outcome_user_by"] == seller["uid"]
    set_outcome_user(aid, None, seller["uid"])
    assert get_outcome_rows([aid])[0]["outcome_user"] is None


def test_dead_running_is_reclaimed(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    claim_outcome_running(aid)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    assert claim_outcome_running(aid)


def test_rows_filters(seller):
    a2 = mk_chat(seller["op"], seller["uid"])
    a1 = mk_chat(seller["op"], seller["uid"], stage=1)
    other = mk_chat(seller["op"], 999999)
    ids = {r["id"] for r in get_outcome_rows(uploaded_by=seller["uid"])}
    assert a2 in ids and a1 not in ids and other not in ids     # только продажник и только свои
    assert {r["id"] for r in get_outcome_rows(operator_id=seller["op"])} >= {a2, other}
    assert get_outcome_rows([]) == []
    no_text = mk_chat(seller["op"], seller["uid"], text=False)
    assert get_outcome_rows([no_text])[0]["has_text"] == 0
```

- [ ] **Step 2:** прогон → FAIL (ImportError).
- [ ] **Step 3: миграция** в `init_db` сразу после `if "interim_at" not in existing_cols: …`:

```python
        # Исход переписки продажника (купил / отказался / пропал / не ясно) и состояние его определения ИИ
        for col, typ in (("outcome_ai", "TEXT"), ("outcome_user", "TEXT"), ("outcome_user_by", "INTEGER"),
                         ("outcome_user_at", "TEXT"), ("outcome_status", "TEXT"), ("outcome_owner", "TEXT"),
                         ("outcome_started_at", "TEXT"), ("outcome_error", "TEXT")):
            if col not in existing_cols:
                try:
                    cur.execute(f"ALTER TABLE analyses ADD COLUMN {col} {typ}")
                except sqlite3.OperationalError as e:
                    # Воркеров два, оба стартуют разом: колонку мог только что добавить соседний
                    if "duplicate column" not in str(e).lower():
                        raise
```

- [ ] **Step 4: функции** (в конец `app/db.py`):

```python
# ---------------------------------------------------------------------------
# Исход переписки продажника (services/outcomes.py)
# ---------------------------------------------------------------------------

def text_stamp(row: dict) -> str:
    """Отметка текста переписки: исход, определённый по другой отметке, устарел."""
    return str(row.get("text_updated_at") or row.get("created_at") or "")


def outcome_dead(row: dict) -> bool:
    """'running' исхода, который никто не выполняет: процесс-владелец умер или запуск слишком старый."""
    if owner_alive(row.get("outcome_owner")) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (row.get("outcome_started_at") or "") < stale


def claim_outcome_running(analysis_id: int) -> Optional[str]:
    """Занять определение исхода. → отметка текста, по которой определяем (берётся до чтения текста),
    или None: уже определяется (соседний воркер, повторный клик) или переписки нет."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT created_at, text_updated_at, outcome_status, outcome_owner, outcome_started_at "
                           "FROM analyses WHERE id = ?", (int(analysis_id),)).fetchone()
        if not row:
            return None
        d = dict(row)
        if d.get("outcome_status") == "running" and not outcome_dead(d):
            return None
        conn.execute("UPDATE analyses SET outcome_status = 'running', outcome_error = NULL, outcome_owner = ?, "
                     "outcome_started_at = ? WHERE id = ?", (PROCESS_OWNER, now, int(analysis_id)))
        return text_stamp(d)


def save_outcome_ai(analysis_id: int, data: dict) -> None:
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_ai = ?, outcome_status = NULL, outcome_error = NULL, "
                     "outcome_owner = NULL WHERE id = ?", (json.dumps(data, ensure_ascii=False), int(analysis_id)))


def fail_outcome(analysis_id: int, error: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_status = 'error', outcome_error = ?, outcome_owner = NULL "
                     "WHERE id = ?", (error, int(analysis_id)))


def set_outcome_user(analysis_id: int, data: Optional[dict], user_id: Optional[int]) -> None:
    """Ручная отметка исхода — главнее ИИ; None — вернуть «как определил ИИ»."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_user = ?, outcome_user_by = ?, outcome_user_at = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False) if data else None, user_id if data else None,
                      datetime.now().isoformat() if data else None, int(analysis_id)))


def get_outcome_rows(analysis_ids: Optional[List[int]] = None, uploaded_by: Optional[int] = None,
                     operator_id: Optional[int] = None, since: Optional[str] = None) -> List[Dict]:
    """Переписки ПРОДАЖНИКА с полями исхода — для базы причин и наборов; без тяжёлых колонок.
    has_text — сохранён ли текст. Новые первыми."""
    sql = """
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.created_at,
               a.text_updated_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim, COALESCE(a.stage, 2) AS stage,
               a.outcome_ai, a.outcome_user, a.outcome_user_by, a.outcome_user_at, a.outcome_status,
               a.outcome_owner, a.outcome_started_at, a.outcome_error,
               (c.raw_data IS NOT NULL AND json_valid(c.raw_data) AND json_type(c.raw_data, '$.transcript') = 'text'
                AND length(trim(json_extract(c.raw_data, '$.transcript'))) > 0) AS has_text
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE COALESCE(a.stage, 2) = 2"""
    args: list = []
    if analysis_ids is not None:
        ids = [int(i) for i in analysis_ids]
        if not ids:
            return []
        sql += f" AND a.id IN ({','.join('?' * len(ids))})"
        args += ids
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(operator_id)
    if since:
        sql += " AND a.created_at >= ?"
        args.append(since)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]
```
- [ ] **Step 5:** прогон `tests/test_outcomes.py` → PASS.

### Task 4: Сервис исходов

**Files:** Create `app/services/outcomes.py`; Test `tests/test_outcomes.py`

- [ ] **Step 1: тест** (дописать)

```python
from app.services import outcomes as O


def fake_ai(monkeypatch, answer, calls=None):
    from app import jobs
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def fake(system, user, tool, max_tokens=4000, model=None):
        if calls is not None:
            calls.append({"system": system, "user": user, "tool": tool, "model": model})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)
    monkeypatch.setattr(O, "_call_claude_structured", fake)
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])


REFUSE = {"outcome": "refused", "reason_code": "no_money", "reason": "Сказал, что денег нет",
          "quote": "дорого, денег нет"}


def test_detect_and_effective(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([aid]) == 1 and len(calls) == 1
    assert calls[0]["tool"]["name"] == "outcome" and "дорого, денег нет" in calls[0]["user"]
    e = O.effective(get_outcome_rows([aid])[0])
    assert (e["outcome"], e["reason_code"], e["source"], e["state"]) == ("refused", "no_money", "ai", "ok")
    assert e["quote"] == "дорого, денег нет" and e["reason_label"] == "Нет денег сейчас"
    assert O.start_outcomes([aid]) == 0 and len(calls) == 1          # актуальный исход — не платим снова


def test_bad_code_and_fake_quote_cleaned(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, {"outcome": "bought", "reason_code": "no_money", "reason": "ок", "quote": "такого не было вовсе"})
    O.start_outcomes([aid])
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["reason_code"] == "other" and e["quote"] == ""          # код от другого исхода → «Другое»


def test_unclear_has_no_reason(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, {"outcome": "unclear", "reason_code": "trust", "reason": "думает", "quote": ""})
    O.start_outcomes([aid])
    assert O.effective(get_outcome_rows([aid])[0])["reason_code"] == ""


def test_user_mark_wins_and_text_refresh_makes_ai_stale(seller, monkeypatch):
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, REFUSE)
    O.start_outcomes([aid])
    set_outcome_user(aid, {"outcome": "bought", "reason_code": "trust", "reason": "оплатил позже"}, seller["uid"])
    e = O.effective(get_outcome_rows([aid])[0])
    assert (e["outcome"], e["source"]) == ("bought", "user") and e["ai"]["outcome"] == "refused"
    set_outcome_user(aid, None, None)
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET text_updated_at = '2099-01-01T00:00:00' WHERE id = ?", (aid,))
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "stale"
    assert O.start_outcomes([aid]) == 1


def test_errors_and_no_text(seller, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, LLMCallError("ИИ не ответил"))
    O.start_outcomes([aid])
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["state"] == "error" and e["error"] == "ИИ не ответил"
    no_text = mk_chat(seller["op"], seller["uid"], text=False)
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    assert O.start_outcomes([no_text]) == 0 and not calls
    assert O.effective(get_outcome_rows([no_text])[0])["state"] == "no_text"


def test_running_and_dead_running(seller):
    aid = mk_chat(seller["op"], seller["uid"])
    claim_outcome_running(aid)
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "running"
    with get_conn() as conn:
        conn.execute("UPDATE analyses SET outcome_started_at = '2000-01-01T00:00:00' WHERE id = ?", (aid,))
    e = O.effective(get_outcome_rows([aid])[0])
    assert e["state"] == "error" and "прервалось" in e["error"]


def test_set_user_validation():
    assert O.normalize("nope", "", "") is None
    assert O.normalize("ghosted", "trust", "x")["reason_code"] == "other"
    assert O.normalize("bought", "goal_need", "x" * 500)["reason"] == "x" * 200
```

- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: `app/services/outcomes.py`**

```python
"""Исход переписки продажника и его причина — для базы причин (/compare/reasons) и наборов.

ИИ определяет исход по тексту (detect_outcome), человек может поправить (db.set_outcome_user) —
ручная отметка главнее. Определение идёт в фоне и занимается в БД (db.claim_outcome_running):
сервис работает в двух процессах, второй вызов за ту же переписку не платится.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from app import errors, jobs
from app.db import (claim_outcome_running, fail_outcome, get_analysis_by_id, get_chat_transcript, get_outcome_rows,
                    outcome_dead, save_outcome_ai, text_stamp)
from app.services.chat_compare import _norm
from app.services.llm_analysis import (LLMCallError, LLMConfigError, _call_claude_structured, _model, _strip_leaks,
                                       has_messages)
from app.services.llm_usage import llm_context, llm_purpose

logger = logging.getLogger("analis.outcomes")

OUTCOMES = {"bought": "Купил", "refused": "Отказался", "ghosted": "Пропал", "unclear": "Пока не ясно"}
SUCCESS, FAIL = ("bought",), ("refused", "ghosted")
REASONS_FAIL = {
    "no_money": "Нет денег сейчас",
    "no_trust": "Не верит в инсайды / считает обманом",
    "bad_past": "Плохой опыт в прошлом",
    "not_interested": "Не интересно / не нужно",
    "postpones": "Откладывает / советуется с близкими",
    "irritated": "Раздражение на оператора (давление, навязчивость)",
    "silent": "Пропал без объяснений",
    "other": "Другое",
}
REASONS_BUY = {
    "trust": "Доверие к оператору, личная история",
    "doubts_solved": "Сомнения разобраны вместе",
    "own_wish": "Сам захотел после рассказа о результате",
    "goal_need": "Попали в его цель / нужду в деньгах",
    "other": "Другое",
}
BATCH_MAX = 20   # столько исходов за раз занимаем сразу (загрузка, набор); «для всех» — по одному


def reasons_for(outcome: str) -> Dict[str, str]:
    return REASONS_BUY if outcome in SUCCESS else REASONS_FAIL if outcome in FAIL else {}


def normalize(outcome, reason_code, reason, quote="") -> Optional[dict]:
    """Исход с причиной в допустимом виде; None — исход не из списка."""
    if outcome not in OUTCOMES:
        return None
    codes = reasons_for(outcome)
    code = reason_code if reason_code in codes else ("other" if codes else "")
    return {"outcome": outcome, "reason_code": code, "reason": str(reason or "").strip()[:200],
            "quote": str(quote or "").strip()[:300]}


def _j(raw) -> Optional[dict]:
    try:
        d = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def effective(row: dict) -> dict:
    """Что показывать и считать по переписке (строка db.get_outcome_rows).
    state: ok | running | error | stale (текст обновился после ИИ) | none (не определяли) | no_text.
    source: user | ai | ''. ai — что определил ИИ (для подсказки «как определил ИИ»)."""
    ai = _j(row.get("outcome_ai"))
    out = {"outcome": "", "reason_code": "", "reason": "", "quote": "", "source": "", "state": "none",
           "error": "", "ai": ai if ai and ai.get("outcome") in OUTCOMES else None}
    user = _j(row.get("outcome_user"))
    n = normalize(user.get("outcome"), user.get("reason_code"), user.get("reason")) if user else None
    if n:
        out.update(n, source="user", state="ok")
    elif row.get("outcome_status") == "running" and not outcome_dead(row):
        out["state"] = "running"
    elif out["ai"] and out["ai"].get("src") == text_stamp(row):
        a = out["ai"]
        out.update(normalize(a["outcome"], a.get("reason_code"), a.get("reason"), a.get("quote")), source="ai", state="ok")
    elif not row.get("has_text", 1):
        out["state"] = "no_text"
    elif row.get("outcome_status") == "running":
        out.update(state="error", error=errors.OUTCOME_INTERRUPTED)
    elif row.get("outcome_status") == "error":
        out.update(state="error", error=row.get("outcome_error") or errors.AI_INTERNAL)
    elif out["ai"]:
        out["state"] = "stale"
    out["label"] = OUTCOMES.get(out["outcome"], "")
    out["reason_label"] = reasons_for(out["outcome"]).get(out["reason_code"], "")
    return out


def is_success(e: dict) -> bool:
    return e.get("state") == "ok" and e.get("outcome") in SUCCESS


def is_fail(e: dict) -> bool:
    return e.get("state") == "ok" and e.get("outcome") in FAIL


def needs_ai(row: dict) -> bool:
    """Исход нужно определить: текст есть, ручной отметки нет, актуального ИИ-исхода нет и не определяется."""
    e = effective(row)
    return bool(row.get("has_text")) and e["source"] != "user" and e["state"] in ("none", "stale", "error")


# ── Вызов ИИ ─────────────────────────────────────────────────────────────────

def _codes(d: Dict[str, str]) -> str:
    return "\n".join(f"  {k} — {v}" for k, v in d.items())


OUTCOME_SYSTEM = f"""\
Ты читаешь переписку продажника («Оператор») с собеседником в VK/Telegram. Оператор нативно
подводит собеседника к желанию купить инсайд. Определи, чем закончилась переписка, и верни
ответ через инструмент outcome.

outcome:
- bought — собеседник купил: оплатил или однозначно договорился об оплате;
- refused — собеседник явно отказался покупать;
- ghosted — собеседник перестал отвечать, и до покупки дело не дошло;
- unclear — переписка обрывается до развязки: разговор идёт, собеседник думает, покупка ещё
  впереди. Если в начале стоит пометка «ещё идёт» и в тексте нет ни покупки, ни отказа — unclear.

reason_code — главная причина исхода.
Для bought:
{_codes(REASONS_BUY)}
Для refused и ghosted:
{_codes(REASONS_FAIL)}
  silent — только если собеседник пропал без видимой причины.
Для unclear — none.

reason — одна фраза до 120 знаков обычным языком: что именно произошло, с опорой на текст.
quote — короткая дословная реплика собеседника без метки времени, по которой видна причина;
нет такой — пустая строка. Не выдумывай того, чего нет в тексте.
"""

OUTCOME_TOOL = {
    "name": "outcome",
    "description": "Исход переписки продажника и его главная причина.",
    "input_schema": {
        "type": "object",
        "properties": {
            "outcome": {"type": "string", "enum": list(OUTCOMES)},
            "reason_code": {"type": "string", "enum": sorted(set(REASONS_FAIL) | set(REASONS_BUY) | {"none"})},
            "reason": {"type": "string"},
            "quote": {"type": "string"},
        },
        "required": ["outcome", "reason_code", "reason", "quote"],
    },
}


@llm_purpose("outcome")
def detect_outcome(transcript: str, interim: bool) -> dict:
    """Один запрос: исход и причина по тексту. Цитата, которой нет в тексте, снимается."""
    if not has_messages(transcript):
        raise LLMCallError(errors.OUTCOME_NO_TEXT)
    mark = "Пометка: переписка ещё идёт — выгружена до финала.\n\n" if interim else ""
    raw = _strip_leaks(_call_claude_structured(OUTCOME_SYSTEM, mark + transcript, OUTCOME_TOOL, max_tokens=1500))
    out = normalize(*(raw.get(k) for k in ("outcome", "reason_code", "reason", "quote"))) if isinstance(raw, dict) else None
    if not out:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    q = _norm(out["quote"])
    if out["quote"] and (len(q) < 8 or f" {q} " not in f" {_norm(transcript)} "):
        out["quote"] = ""
    return out


def run_outcome(analysis_id: int, src: str) -> None:
    """Определить и сохранить исход одной переписки. Переписка уже занята (claim_outcome_running)."""
    try:
        a = get_analysis_by_id(analysis_id)
        if not a:
            return
        with llm_context(analysis_id=analysis_id, operator_id=a.get("operator_id"), stage=2):
            out = detect_outcome(get_chat_transcript(analysis_id) or "", bool(a.get("interim")))
        out.update(src=src, at=datetime.now().isoformat(timespec="seconds"), model=_model())
        save_outcome_ai(analysis_id, out)
    except (LLMConfigError, LLMCallError) as e:
        fail_outcome(analysis_id, str(e))
    except Exception:
        logger.exception("outcome %s failed", analysis_id)
        fail_outcome(analysis_id, errors.AI_INTERNAL)


def _run_claimed(pairs: List[tuple]) -> None:
    for aid, src in pairs:
        run_outcome(aid, src)


def _run_lazy(ids: List[int]) -> None:
    """«Для всех»: занимаем по одной прямо перед вызовом — долгая очередь не выглядит зависшей."""
    for aid in ids:
        src = claim_outcome_running(aid)
        if src is not None:
            run_outcome(aid, src)


def start_outcomes(ids: List[int], lazy: bool = False) -> int:
    """Определить исход у переписок продажника, которым он нужен (needs_ai), одной фоновой задачей.
    lazy=False — до BATCH_MAX штук занимаем сразу (страница сразу видит «определяется»).
    → сколько переписок поставлено в очередь."""
    todo = [r["id"] for r in get_outcome_rows(list(ids)) if needs_ai(r)]
    if not todo:
        return 0
    key = f"outcome-{uuid.uuid4().hex[:8]}"
    if lazy or len(todo) > BATCH_MAX:
        jobs.start(key, _run_lazy, todo)
        return len(todo)
    pairs = [(aid, src) for aid in todo if (src := claim_outcome_running(aid)) is not None]
    if pairs:
        jobs.start(key, _run_claimed, pairs)
    return len(pairs)


def redo_outcome(analysis_id: int) -> bool:
    """«Определить заново» для одной переписки (ручная отметка остаётся главной)."""
    src = claim_outcome_running(analysis_id)
    if src is None:
        return False
    jobs.start(f"outcome-{analysis_id}-{uuid.uuid4().hex[:6]}", run_outcome, analysis_id, src)   # ключ уникален: захват не теряется
    return True


# ── База причин ──────────────────────────────────────────────────────────────

def reasons_summary(rows: List[dict]) -> dict:
    """Счётчики и группы для /compare/reasons. rows — строки get_outcome_rows с e = effective(row)."""
    counts = {k: 0 for k in OUTCOMES} | {"pending": 0}
    fail = {k: [] for k in REASONS_FAIL}
    buy = {k: [] for k in REASONS_BUY}
    for r in rows:
        e = r["e"]
        if e["state"] != "ok":
            counts["pending"] += 1
            continue
        counts[e["outcome"]] += 1
        if is_fail(e):
            fail[e["reason_code"] or "other"].append(r)
        elif is_success(e):
            buy[e["reason_code"] or "other"].append(r)

    def groups(d: Dict[str, list], labels: Dict[str, str]) -> List[dict]:
        total = sum(len(v) for v in d.values()) or 1
        out = [{"code": k, "label": labels[k], "rows": v, "n": len(v), "share": round(100 * len(v) / total)}
               for k, v in d.items() if v]
        return sorted(out, key=lambda g: (-g["n"], g["code"] == "other"))
    return {"counts": counts, "fail": groups(fail, REASONS_FAIL), "buy": groups(buy, REASONS_BUY),
            "fail_n": counts["refused"] + counts["ghosted"], "buy_n": counts["bought"]}
```
- [ ] **Step 4:** прогон `tests/test_outcomes.py` → PASS.

### Task 5: Автоопределение после загрузки

**Files:** Modify `app/routers/upload.py`; Test `tests/test_outcomes.py`

- [ ] **Step 1: тест**

```python
def _upload(c, op_name, path, stage="2"):
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    files = [("files", (path.name, path.read_bytes(), "application/json"))]
    return c.post("/analyze", files=files, headers=csrf, follow_redirects=False,
                  data={"operator_name": op_name, "stage": stage})


def _auto(monkeypatch, calls):
    from app import jobs
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(O, "_call_claude_structured",
                        lambda s, u, t, max_tokens=4000, model=None: (calls.append(u), dict(REFUSE))[1])
    # Разбор переписок (report-…) в тесте не запускаем — только исходы
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k) if key.startswith("outcome") else None, True)[1])


def test_upload_seller_detects_outcome(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_analyses_for_operator
    calls = []
    _auto(monkeypatch, calls)
    c = login_client(client, test_operator["name"], test_operator["password"])
    assert _upload(c, test_operator["name"], create_telegram_json("Исход")).status_code == 303
    aid, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    assert len(calls) == 1 and O.effective(get_outcome_rows([aid])[0])["outcome"] == "refused"


def test_upload_stage1_no_outcome(client, test_operator, create_telegram_json, monkeypatch):
    calls = []
    _auto(monkeypatch, calls)
    c = login_client(client, test_operator["name"], test_operator["password"])
    assert _upload(c, test_operator["name"], create_telegram_json("Набивка"), stage="1").status_code == 303
    assert calls == []
```

- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3:** в `upload.py`: импорт `from app.services import outcomes`; функция рядом с `_add_target`:

```python
def _auto_ai() -> bool:
    auto = os.getenv("AI_AUTO_BLOCKS", "1").strip().lower() not in ("0", "false", "no", "off")
    return auto and bool(os.environ.get("ANTHROPIC_API_KEY"))


def _auto_outcomes(ids: list) -> None:
    """Исход переписок продажника — в фоне, при тех же условиях, что и автоматический разбор.
    Набивщиков и переписки с актуальным исходом start_outcomes отсеет сама."""
    if ids and _auto_ai():
        try:
            outcomes.start_outcomes(ids)
        except Exception:
            logger.exception("auto outcome trigger failed")
```
  Вызовы: в ветке `if not keep:` перед первым `return` — `_auto_outcomes(refreshed)`; после блока автоотчёта
  (`except Exception: logger.exception("auto AI report trigger failed")`) — `_auto_outcomes(saved_aids + refreshed)`.
  Существующую строку `auto = os.getenv(...)` + `if auto and os.environ.get(...)` заменить на `if _auto_ai():`.
- [ ] **Step 4:** прогон `tests/test_outcomes.py tests/test_reupload.py tests/test_web.py` → PASS.

### Task 6: Роутер базы причин

**Files:** Create `app/routers/reasons.py`; Modify `app/main.py:139`; Test `tests/test_outcomes.py`

Маршруты:
- `GET /compare/reasons?op=<id>&days=30|90` — страница.
- `POST /outcome/{aid}` — ручная отметка (`outcome`, `reason_code`, `reason`, `back`); `outcome=ai` — сброс к ИИ.
- `POST /outcome/{aid}/redo` — «Определить заново» (`back`).
- `POST /compare/reasons/backfill` — главный админ: «Определить для всех».
- `GET /outcome/status?ids=1,2,3` — JSON `{"running": [ids…]}` для опроса.

- [ ] **Step 1: тест**

```python
def _post(c, url, data, page="/compare/reasons"):
    token = extract_csrf(c.get(page).text)
    return c.post(url, data={"csrf_token": token, **data}, follow_redirects=False)


def test_reasons_page_and_manual_mark(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    aid = mk_chat(seller["op"], seller["uid"], client="Семён")
    O.start_outcomes([aid])
    c = seller["client"]
    page = c.get("/compare/reasons").text
    assert "Почему отказали" in page and "Нет денег сейчас" in page and "Семён" in page
    r = _post(c, f"/outcome/{aid}", {"outcome": "bought", "reason_code": "trust", "reason": "оплатил",
                                    "back": "/compare/reasons"})
    assert r.status_code == 303 and r.headers["location"] == "/compare/reasons"
    e = O.effective(get_outcome_rows([aid])[0])
    assert (e["outcome"], e["source"]) == ("bought", "user")
    _post(c, f"/outcome/{aid}", {"outcome": "ai", "back": "/compare/reasons"})
    assert O.effective(get_outcome_rows([aid])[0])["source"] == "ai"


def test_reasons_access(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    other = mk_chat(seller["op"], 999999, client="Чужой")
    O.start_outcomes([other])
    c = seller["client"]
    assert "Чужой" not in c.get("/compare/reasons").text
    r = _post(c, f"/outcome/{other}", {"outcome": "bought", "back": "/compare/reasons"})
    assert r.status_code == 404
    assert _post(c, f"/outcome/{other}/redo", {"back": "/compare/reasons"}).status_code == 404
    # «Для всех» — только главный админ
    assert _post(c, "/compare/reasons/backfill", {}).status_code == 403


def test_backfill_for_main_admin(monkeypatch):
    name = _uniq("main_admin")
    create_user(name, "testpass12345", role="admin")
    c = login_client(TestClient(app), name, "testpass12345")
    op = ensure_operator(_uniq("bf_op"))
    _no_live_running()      # живые захваты других тестов в общей БД дали бы «уже идёт»
    a1, a2 = mk_chat(op, 1), mk_chat(op, 2)
    calls = []
    fake_ai(monkeypatch, REFUSE, calls)
    r = _post(c, "/compare/reasons/backfill", {})
    assert r.status_code == 303 and r.headers["location"] == "/compare/reasons?bf=started" and len(calls) >= 2
    assert "Запущено" in c.get(r.headers["location"]).text
    assert all(O.effective(x)["state"] == "ok" for x in get_outcome_rows([a1, a2]))


def test_redo_and_status(seller, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    aid = mk_chat(seller["op"], seller["uid"])
    fake_ai(monkeypatch, LLMCallError("нет"))
    O.start_outcomes([aid])
    c = seller["client"]
    assert f"/outcome/{aid}/redo" in c.get("/compare/reasons").text      # у упавшего — «Определить заново»
    fake_ai(monkeypatch, REFUSE)
    assert _post(c, f"/outcome/{aid}/redo", {"back": "/compare/reasons"}).status_code == 303
    assert O.effective(get_outcome_rows([aid])[0])["state"] == "ok"
    claim_outcome_running(aid)
    assert c.get(f"/outcome/status?ids={aid},abc").json() == {"running": [aid]}


def test_back_url_is_local(seller, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    aid = mk_chat(seller["op"], seller["uid"])
    r = _post(seller["client"], f"/outcome/{aid}", {"outcome": "refused", "back": "https://evil.example/"})
    assert r.headers["location"] == "/compare/reasons"
```
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: `app/routers/reasons.py`**

```python
"""База причин: исход и причина у каждой переписки продажника (services/outcomes.py)."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import errors
from app.db import get_all_operators, get_analysis_by_id, get_outcome_rows, set_outcome_user
from app.services import outcomes as O
from app.web import _budget_note, _can_access_analysis, _qint, _render, _sees_all_reports, get_current_user

router = APIRouter()


def _back(raw: str, default: str = "/compare/reasons") -> str:
    """Куда вернуться после формы — только свой адрес раздела, не внешний."""
    raw = str(raw or "")
    return raw if raw.startswith("/compare/") and "//" not in raw and "\\" not in raw else default


def _own_seller_chat(user: dict, aid: int):
    a = get_analysis_by_id(aid)
    ok = a and int(a.get("stage") or 2) == 2 and _can_access_analysis(user, a)
    return a if ok else None


@router.get("/compare/reasons", response_class=HTMLResponse)
async def reasons_page(request: Request, op: str = "", days: str = "", bf: str = ""):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    sees_all = _sees_all_reports(user)
    op_id, n_days = _qint(op), _qint(days) if days in ("30", "90") else None
    since = (datetime.now() - timedelta(days=n_days)).isoformat() if n_days else None
    rows = get_outcome_rows(uploaded_by=None if sees_all else user.get("id"), operator_id=op_id, since=since)
    for r in rows:
        r["e"] = O.effective(r)
    ops = sorted({(r["operator_id"], r["operator_name"] or "—") for r in
                  get_outcome_rows(uploaded_by=None if sees_all else user.get("id"))}, key=lambda x: x[1])
    pending = [r for r in rows if r["e"]["state"] != "ok"]
    return _render("reasons.html", {
        "request": request, "current_user": user, "tab": "reasons", "rows": rows, "pending": pending,
        "summary": O.reasons_summary(rows), "ops": ops, "op_id": op_id, "days": n_days or "",
        "need_ai": sum(1 for r in rows if O.needs_ai(r)) if sees_all else 0, "sees_all": sees_all,
        "OUTCOMES": O.OUTCOMES, "REASONS_FAIL": O.REASONS_FAIL, "REASONS_BUY": O.REASONS_BUY,
        "budget_note": _budget_note(False) if sees_all else "",
        # Ответ «Определить для всех»: запущено / уже идёт / нечего определять
        "bf_note": {"started": "Запущено — исход появится у переписок по очереди, страница обновится сама.",
                    "busy": errors.OUTCOME_BACKFILL_BUSY,
                    "nothing": errors.OUTCOME_BACKFILL_NOTHING}.get(bf, "") if sees_all else "",
        "back": str(request.url.path) + (("?" + request.url.query) if request.url.query else ""),
    })


@router.post("/outcome/{aid}")
async def set_outcome(request: Request, aid: int, outcome: str = Form(""), reason_code: str = Form(""),
                      reason: str = Form(""), back: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    if not _own_seller_chat(user, aid):
        return JSONResponse({"error": errors.NOT_FOUND}, status_code=404)
    if outcome == "ai":
        set_outcome_user(aid, None, None)
    else:
        data = O.normalize(outcome, reason_code, reason)
        if data:
            data.pop("quote", None)
            set_outcome_user(aid, data, user.get("id"))
    return RedirectResponse(url=_back(back), status_code=303)


@router.post("/outcome/{aid}/redo")
async def redo_outcome(request: Request, aid: int, back: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    if not _own_seller_chat(user, aid):
        return JSONResponse({"error": errors.NOT_FOUND}, status_code=404)
    O.redo_outcome(aid)
    return RedirectResponse(url=_back(back), status_code=303)


@router.post("/compare/reasons/backfill")
async def backfill(request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    if not _sees_all_reports(user):
        return JSONResponse({"error": errors.NOT_FOUND}, status_code=403)
    res = O.start_backfill([r["id"] for r in get_outcome_rows()])     # "started" | "busy" | "nothing"
    return RedirectResponse(url=f"/compare/reasons?bf={res}", status_code=303)


@router.get("/outcome/status")
async def outcome_status(request: Request, ids: str = ""):
    """Какие из переписок ещё определяются — для опроса со страниц (только доступные пользователю)."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"error": errors.LOGIN_AGAIN}, status_code=401)
    want = [i for i in (_qint(x) for x in ids.split(",")[:40]) if i]
    rows = get_outcome_rows(want, uploaded_by=None if _sees_all_reports(user) else user.get("id"))
    return JSONResponse({"running": [r["id"] for r in rows if O.effective(r)["state"] == "running"]})
```
  (проверить, что в `app/errors.py` есть `NOT_FOUND` и `LOGIN_AGAIN` — их уже использует `routers/compare.py`.)
- [ ] **Step 4:** `app/main.py`: импорт `reasons` рядом с `compare`; кортеж роутеров `(auth, upload, analysis, ai, browse, compare, reasons, admin, admin_ai, admin_feedback)`.
- [ ] **Step 5:** шаблоны — Task 7, затем прогон.

### Task 7: Шаблоны базы причин и вкладки

**Files:** Create `templates/_compare_tabs.html`, `templates/_outcome_cell.html`, `templates/reasons.html`; Modify `templates/compare.html` (последним, перед рестартом)

- [ ] **Step 1: `templates/_compare_tabs.html`** — `tab` берётся из контекста (`pair` | `sets` | `reasons`):

```html
<nav class="cmp-tabs cmp-noprint" aria-label="Разделы сравнения">
    <a href="/compare" {% if tab == 'pair' %}aria-current="page"{% endif %}>Две переписки</a>
    <a href="/compare/sets" {% if tab == 'sets' %}aria-current="page"{% endif %}>Успешные и неуспешные</a>
    <a href="/compare/reasons" {% if tab == 'reasons' %}aria-current="page"{% endif %}>Причины отказов и покупок</a>
</nav>
<style>
    .cmp-tabs { display: flex; gap: 4px; margin-bottom: 20px; border-bottom: 1px solid var(--line); }
    .cmp-tabs a { padding: 10px 14px; font-size: 14px; font-weight: 600; color: var(--muted); text-decoration: none;
                  border-bottom: 2px solid transparent; margin-bottom: -1px; }
    .cmp-tabs a:hover { color: var(--ink); }
    .cmp-tabs a[aria-current="page"] { color: var(--ink); border-bottom-color: var(--ink); }
</style>
```
- [ ] **Step 2: `templates/_outcome_cell.html`** — макрос для ячейки исхода; аргументы: строка `r` (с `r.e`), `back`, `csrf_token`.
  Словари `OUTCOMES`, `REASONS_FAIL`, `REASONS_BUY` макрос берёт из контекста страницы, поэтому подключать **только так**:
  `{% from "_outcome_cell.html" import outcome_cell with context %}` (без `with context` — UndefinedError и 500):

```html
{% macro outcome_cell(r, back, csrf_token) -%}
{% set e = r.e %}
<div class="oc">
    {% if e.state == 'ok' %}
        <span class="oc-pill {{ 'win' if e.outcome == 'bought' else 'lose' if e.outcome in ('refused', 'ghosted') else 'wait' }}">{{ e.label }}</span>
        {% if e.reason_label %}<span class="oc-code">{{ e.reason_label }}</span>{% endif %}
        <div class="oc-src">{{ 'отмечено вручную' if e.source == 'user' else 'определил ИИ' }}{% if e.reason %} · {{ e.reason }}{% endif %}</div>
        {% if e.quote %}<div class="oc-quote">«{{ e.quote }}»</div>{% endif %}
    {% elif e.state == 'running' %}
        <span class="oc-wait" data-outcome-running="{{ r.id }}"><span class="spin" aria-hidden="true"></span>ИИ определяет исход…</span>
    {% elif e.state == 'no_text' %}
        <span class="oc-muted">Нет текста — исход не определить</span>
    {% else %}
        <span class="oc-muted">{% if e.state == 'error' %}Не удалось определить{% if e.error %}: {{ e.error }}{% endif %}{% elif e.state == 'stale' %}Текст обновился — исход нужно определить заново{% else %}Исход ещё не определён{% endif %}</span>
        <form method="post" action="/outcome/{{ r.id }}/redo" class="inline" data-confirm-text="ИИ прочитает переписку и определит исход. Это платный запрос (несколько центов)." data-confirm-title="Определить исход?" data-confirm-ok="Определить">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}"><input type="hidden" name="back" value="{{ back }}">
            <button type="submit" class="cmp-link">Определить заново</button>
        </form>
    {% endif %}
    {% if e.state != 'running' %}
    <details class="oc-edit">
        <summary>Поправить</summary>
        <form method="post" action="/outcome/{{ r.id }}">
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}"><input type="hidden" name="back" value="{{ back }}">
            <select name="outcome" class="input" data-oc-outcome>
                {% for k, v in OUTCOMES.items() %}<option value="{{ k }}" {% if e.outcome == k %}selected{% endif %}>{{ v }}</option>{% endfor %}
                {% if e.source == 'user' %}<option value="ai">Как определил ИИ{% if e.ai %} ({{ OUTCOMES[e.ai.outcome] }}){% endif %}</option>{% endif %}
            </select>
            <select name="reason_code" class="input">
                <option value="">— причина —</option>
                <optgroup label="Почему отказали">{% for k, v in REASONS_FAIL.items() %}<option value="{{ k }}" {% if e.reason_code == k and e.outcome != 'bought' %}selected{% endif %}>{{ v }}</option>{% endfor %}</optgroup>
                <optgroup label="Почему купили">{% for k, v in REASONS_BUY.items() %}<option value="{{ k }}" {% if e.reason_code == k and e.outcome == 'bought' %}selected{% endif %}>{{ v }}</option>{% endfor %}</optgroup>
            </select>
            <input type="text" name="reason" maxlength="200" class="input" placeholder="Одной фразой, что произошло" value="{{ e.reason if e.source == 'user' else '' }}">
            <button type="submit" class="btn-secondary">Сохранить</button>
        </form>
    </details>
    {% endif %}
</div>
{%- endmacro %}
```
  Стили (в `reasons.html`, `outcome_sets.html`, `outcome_set.html` через `{% include "_outcome_styles.html" %}`).
  Классы `.cmp-card`, `.cmp-h2`, `.cmp-quote`, `.cmp-verdict`, `.cmp-main`, `.cmp-link`, `.cmp-note`, `.cmp-mark`, `--a/--b/--line/--muted`
  объявлены только во встроенном `<style>` `compare.html` — **скопировать** нужные правила в `_outcome_styles.html`
  (compare.html не трогать). Плюс свои:
  `.oc-pill` (pill; `.win` зелёный `#0F5C45`/фон `#E7F4EE`, `.lose` `#8A1F17`/`#FBECEA`, `.wait` серый), `.oc-code` жирный 14px,
  `.oc-src`/`.oc-muted` 13px `var(--muted)`, `.oc-quote` как `.cmp-quote`, `.oc-edit form` — grid 4 колонки с gap 8px,
  `.spin` — как у `#cmp-running` в `compare.html` (скопировать keyframes).
- [ ] **Step 3: `templates/reasons.html`** — `{% extends "base.html" %}`, блок `content`:
  1. Заголовок «Причины отказов и покупок», лид «Исход и причина у каждой переписки продажника: ИИ определяет по тексту, вы можете поправить — ваша отметка главнее.»; `{% include "_compare_tabs.html" %}`.
  2. Фильтры (GET-форма): select оператора (`ops`), select периода («Всё время» / «30 дней» / «90 дней»), кнопка «Показать».
  3. Счётчики в строку: «Купили N · Отказались N · Пропали N · Пока не ясно N · Ещё не определено N».
  4. Если `bf_note` — плашка с этим текстом (`.cmp-note`) над полосой.
     Если `sees_all and need_ai` — полоса: «Исход не определён у N переписок» + форма `POST /compare/reasons/backfill`
     с `data-confirm-text="ИИ определит исход у N переписок по очереди — примерно 2–4 цента за каждую.{{ budget_note }}"`, кнопка «Определить для всех (N)».
  5. Две колонки (grid 1fr 1fr, карточки `.cmp-card`): «Почему отказали (fail_n)» и «Почему купили (buy_n)». Для каждой группы — `<details>`:
     `summary` = подпись причины, число, доля и полоса (`<span class="bar" style="width: {{ g.share }}%">`); внутри — список строк:
     собеседник (ссылка `/analysis/{{ r.id }}`), оператор, дата (`r.created_at[:10]`), `outcome_cell(r, back, csrf_token)`.
     Пусто — «Пока нет переписок с таким исходом».
  6. Под колонками — свёрнутый `<details>` «Без исхода (N)» со строками `pending` и той же ячейкой.
  7. Скрипт опроса (внизу): если есть `[data-outcome-running]` — раз в 4 с `fetch('/outcome/status?ids=…')`; когда `running` пуст — `location.reload()`.
- [ ] **Step 4:** `compare.html`: сразу после `<div class="py-8 cmp">` — `{% include "_compare_tabs.html" %}`; в `routers/compare.py` в `ctx` добавить `"tab": "pair"`.
  **Порядок:** правку `compare.html` делать последней, после рестарта с новым кодом (Task 7 Step 6) — либо сделать include устойчивым к отсутствию `tab` (он и так устойчив: `tab` не задан → ни одна вкладка не подсвечена). Include безопасен до рестарта, т. к. ссылается только на существующие маршруты… кроме `/compare/sets` и `/compare/reasons`, которые до рестарта дают 404. Поэтому — после рестарта.
- [ ] **Step 5:** прогон `tests/test_outcomes.py tests/test_chat_compare.py` → PASS; полный прогон `tests/` → PASS.
- [ ] **Step 6: выкатка части B** (правила проекта): копия сайта, просмотр `/compare/reasons` (1280/1440) с данными, у которых исход вписан вручную в копию БД (без ИИ); ревьюер; бэкап БД; рестарт; затем правка `compare.html` (вкладки); проверка `/compare`, `/compare/reasons` = 200.

---

# Часть C. Наборы

### Task 8: Таблицы наборов и функции БД

**Files:** Modify `app/db.py` (`init_db` — после `CREATE TABLE … regen_jobs`; конец файла; `delete_analysis`, `delete_batch`, `delete_operator`); Test `tests/test_outcome_sets.py`

- [ ] **Step 1: тест** (создать `tests/test_outcome_sets.py`)

```python
"""Наборы переписок продажника и их разбор ИИ."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.db import (add_set_items, create_set, create_user, delete_analysis, delete_batch, delete_set,
                    ensure_operator, get_set, list_sets, remove_set_item, rename_set, set_item_ids)
from app.main import app
from tests.conftest import extract_csrf, login_client
from tests.test_outcomes import _uniq, fake_ai, mk_chat, REFUSE


@pytest.fixture(autouse=True)
def _sync_jobs(monkeypatch):
    """Фоновые задачи (исходы при добавлении в набор) — сразу и в этом потоке: без гонок с тестом."""
    from app import jobs
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])


@pytest.fixture
def owner():
    op = ensure_operator(_uniq("set_op"))
    name = _uniq("set_user")
    uid = create_user(name, "testpass12345", role="operator", operator_id=op)
    return {"op": op, "uid": uid, "client": login_client(TestClient(app), name, "testpass12345")}


def test_set_crud_and_limit(owner):
    sid = create_set("Ноябрь", owner["uid"])
    assert get_set(sid)["title"] == "Ноябрь" and get_set(sid)["owner_id"] == owner["uid"]
    ids = [mk_chat(owner["op"], owner["uid"]) for _ in range(21)]
    assert add_set_items(sid, ids) == 20 and len(set_item_ids(sid)) == 20     # больше 20 не кладём
    assert add_set_items(sid, ids[:3]) == 0                                    # повторно — не дублируем
    remove_set_item(sid, ids[0])
    assert len(set_item_ids(sid)) == 19
    rename_set(sid, "Декабрь")
    assert get_set(sid)["title"] == "Декабрь"
    assert sid in [s["id"] for s in list_sets(owner["uid"])] and sid in [s["id"] for s in list_sets(None)]
    assert sid not in [s["id"] for s in list_sets(owner["uid"] + 100000)]
    delete_set(sid)
    assert get_set(sid) is None and set_item_ids(sid) == []


def test_deleting_chat_removes_it_from_sets(owner):
    sid = create_set("x", owner["uid"])
    a, b = mk_chat(owner["op"], owner["uid"]), mk_chat(owner["op"], owner["uid"])
    add_set_items(sid, [a, b])
    delete_analysis(a)
    assert set_item_ids(sid) == [b]
    delete_batch(b)
    assert set_item_ids(sid) == []
```
  (`delete_operator` — тест в Task 13.)
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: таблицы** — дописать в `executescript` `init_db` после `regen_jobs`:

```sql
    -- Наборы переписок продажника для разбора «успешные и неуспешные» (services/outcome_sets.py)
    CREATE TABLE IF NOT EXISTS outcome_sets (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        owner_id INTEGER,
        created_at TEXT,
        updated_at TEXT
    );
    CREATE TABLE IF NOT EXISTS outcome_set_items (
        set_id INTEGER NOT NULL,
        analysis_id INTEGER NOT NULL,
        added_at TEXT,
        PRIMARY KEY (set_id, analysis_id)
    );
    CREATE INDEX IF NOT EXISTS idx_set_items_analysis ON outcome_set_items (analysis_id);
    -- Разборы набора: готовые не перезаписываются (история); последняя попытка — сверху
    CREATE TABLE IF NOT EXISTS outcome_set_reports (
        id INTEGER PRIMARY KEY,
        set_id INTEGER NOT NULL,
        status TEXT,
        result_json TEXT,
        src_key TEXT,
        model TEXT,
        error TEXT,
        owner TEXT,
        started_by INTEGER,
        started_at TEXT,
        created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_set_reports ON outcome_set_reports (set_id, id);
```
  (Найти конец строки `executescript("""…""")` — строка с `);\n    """)` после `regen_jobs`; вставить перед закрывающими `"""`.)
- [ ] **Step 4: функции** (конец `app/db.py`):

```python
# ---------------------------------------------------------------------------
# Наборы переписок (services/outcome_sets.py)
# ---------------------------------------------------------------------------

SET_MAX = 20


def create_set(title: str, owner_id: Optional[int]) -> int:
    now = datetime.now().isoformat()
    with _db() as conn:
        cur = conn.execute("INSERT INTO outcome_sets (title, owner_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
                           (title, owner_id, now, now))
        return cur.lastrowid


def get_set(set_id: int) -> Optional[Dict]:
    with _db() as conn:
        row = conn.execute("SELECT s.*, u.username AS owner_name FROM outcome_sets s "
                           "LEFT JOIN users u ON u.id = s.owner_id WHERE s.id = ?", (int(set_id),)).fetchone()
    return dict(row) if row else None


def list_sets(owner_id: Optional[int]) -> List[Dict]:
    """Наборы для списка, свежие первыми. owner_id=None — все (главный админ).
    n — число переписок; last_at, last_status — последний разбор."""
    sql = """
        SELECT s.id, s.title, s.owner_id, s.created_at, s.updated_at, u.username AS owner_name,
               (SELECT COUNT(*) FROM outcome_set_items i WHERE i.set_id = s.id) AS n,
               (SELECT r.created_at FROM outcome_set_reports r WHERE r.set_id = s.id AND r.status = 'done'
                ORDER BY r.id DESC LIMIT 1) AS last_at
        FROM outcome_sets s LEFT JOIN users u ON u.id = s.owner_id"""
    args: list = []
    if owner_id is not None:
        sql += " WHERE s.owner_id = ?"
        args.append(owner_id)
    with _db() as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY s.updated_at DESC, s.id DESC", args).fetchall()]


def _touch_set(conn, set_id: int) -> None:
    conn.execute("UPDATE outcome_sets SET updated_at = ? WHERE id = ?", (datetime.now().isoformat(), int(set_id)))


def rename_set(set_id: int, title: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE outcome_sets SET title = ? WHERE id = ?", (title, int(set_id)))
        _touch_set(conn, set_id)


def delete_set(set_id: int) -> None:
    with _db() as conn:
        for t in ("outcome_set_items", "outcome_set_reports"):
            conn.execute(f"DELETE FROM {t} WHERE set_id = ?", (int(set_id),))
        conn.execute("DELETE FROM outcome_sets WHERE id = ?", (int(set_id),))


def set_item_ids(set_id: int) -> List[int]:
    with _db() as conn:
        return [r[0] for r in conn.execute("SELECT analysis_id FROM outcome_set_items WHERE set_id = ? "
                                           "ORDER BY added_at, analysis_id", (int(set_id),)).fetchall()]


def add_set_items(set_id: int, analysis_ids: List[int]) -> int:
    """Добавить переписки, пока в наборе меньше SET_MAX; уже входящие пропускаются. → сколько добавлено."""
    now = datetime.now().isoformat()
    added = 0
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        have = {r[0] for r in conn.execute("SELECT analysis_id FROM outcome_set_items WHERE set_id = ?", (int(set_id),))}
        for aid in analysis_ids:
            if len(have) >= SET_MAX:
                break
            if int(aid) in have:
                continue
            conn.execute("INSERT INTO outcome_set_items (set_id, analysis_id, added_at) VALUES (?, ?, ?)",
                         (int(set_id), int(aid), now))
            have.add(int(aid))
            added += 1
        if added:
            _touch_set(conn, set_id)
    return added


def remove_set_item(set_id: int, analysis_id: int) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM outcome_set_items WHERE set_id = ? AND analysis_id = ?", (int(set_id), int(analysis_id)))
        _touch_set(conn, set_id)
```
- [ ] **Step 5: чистка при удалении переписки**:
  - `delete_analysis`: рядом с `DELETE FROM chat_comparisons…` — `cur.execute("DELETE FROM outcome_set_items WHERE analysis_id = ?", (analysis_id,))`.
  - `delete_batch`: в цикле `for aid in ids:` — то же.
  - `delete_operator`: перед `DELETE FROM analyses WHERE operator_id = ?` —
    `cur.execute("DELETE FROM outcome_set_items WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))`.
    Наборы удалённых пользователей остаются (спецификация).
- [ ] **Step 6:** прогон → PASS.

### Task 9: Сервис наборов — доступ, состав, добавление

**Files:** Create `app/services/outcome_sets.py` (первая часть); Test `tests/test_outcome_sets.py`

- [ ] **Step 1: тест**

```python
from app.services import outcome_sets as S


def test_access_rules(owner):
    sid = create_set("x", owner["uid"])
    s = get_set(sid)
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    stranger = {"id": owner["uid"] + 100000, "role": "operator", "operator_id": owner["op"]}
    main_admin = {"id": -1, "role": "admin", "operator_id": None}
    assert S.can_view(me, s) and S.can_edit_items(me, s)
    assert not S.can_view(stranger, s)
    assert S.can_view(main_admin, s) and not S.can_edit_items(main_admin, s)


def test_add_only_own_seller_chats(owner):
    sid = create_set("x", owner["uid"])
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    mine = mk_chat(owner["op"], owner["uid"])
    stage1 = mk_chat(owner["op"], owner["uid"], stage=1)
    foreign = mk_chat(owner["op"], 999999)
    res = S.add_chats(me, get_set(sid), [mine, stage1, foreign, 10 ** 9])
    assert res == {"added": 1, "skipped": 3, "full": False} and set_item_ids(sid) == [mine]


def test_set_rows(owner, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    sid = create_set("x", owner["uid"])
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    a = mk_chat(owner["op"], owner["uid"])
    S.add_chats(me, get_set(sid), [a])                 # при добавлении исход определяется
    row, = S.set_rows(sid)
    assert row["id"] == a and row["e"]["outcome"] == "refused"
```
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: `app/services/outcome_sets.py`** (начало файла)

```python
"""Наборы переписок продажника и их разбор ИИ: что помогает продать, что мешает, на какой фазе теряем,
какие неудачи не по вине оператора (спецификация: docs/superpowers/specs/2026-12-18-…-design.md).

Состав набора меняет только владелец (так в наборе нет переписок, которые он не откроет); главный админ
видит все наборы, может разобрать, переименовать, удалить. Исход каждой переписки — services/outcomes.py.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from app.db import SET_MAX, add_set_items, get_analysis_by_id, get_outcome_rows, set_item_ids
from app.services import outcomes as O
from app.web import _can_access_analysis, _sees_all_reports

logger = logging.getLogger("analis.outcome_sets")


def can_view(user: dict, s: Optional[dict]) -> bool:
    return bool(s) and (_sees_all_reports(user) or s.get("owner_id") == user.get("id"))


def can_edit_items(user: dict, s: Optional[dict]) -> bool:
    return bool(s) and s.get("owner_id") == user.get("id")


def addable(user: dict, aid: int) -> bool:
    """Переписку можно положить в набор пользователя: продажник, своя загрузка."""
    a = get_analysis_by_id(aid)
    return bool(a) and int(a.get("stage") or 2) == 2 and a.get("uploaded_by") == user.get("id") \
        and _can_access_analysis(user, a)


def add_chats(user: dict, s: dict, ids: List[int]) -> dict:
    """Добавить переписки в набор (только владелец). → {added, skipped, full}. Исход новых — в фоне."""
    ok = [i for i in dict.fromkeys(int(x) for x in ids) if addable(user, i)]
    before = set(set_item_ids(s["id"]))
    added = add_set_items(s["id"], ok)
    new = [i for i in set_item_ids(s["id"]) if i not in before]
    if new:
        O.start_outcomes(new)
    return {"added": added, "skipped": len(set(int(x) for x in ids)) - added,
            "full": len(before) + added >= SET_MAX and added < len([i for i in ok if i not in before])}


def set_rows(set_id: int) -> List[dict]:
    """Состав набора с эффективным исходом (поле e), в порядке добавления."""
    order = set_item_ids(set_id)
    by_id = {r["id"]: r for r in get_outcome_rows(order)}
    rows = [by_id[i] for i in order if i in by_id]
    for r in rows:
        r["e"] = O.effective(r)
    return rows


def with_counts(sets: List[dict]) -> List[dict]:
    """Для списка наборов: успешных / неуспешных / прочих (не ясно, не определён). «Устарел» в списке не
    считаем — для этого пришлось бы читать тексты всех наборов; пометка есть на странице набора."""
    for s in sets:
        es = [r["e"] for r in set_rows(s["id"])]
        s["ok"], s["fail"] = sum(map(O.is_success, es)), sum(map(O.is_fail, es))
        s["other"] = len(es) - s["ok"] - s["fail"]
    return sets


def picker_rows(user: dict, set_id: int) -> List[dict]:
    """Переписки продажника пользователя, которых ещё нет в наборе — для «Добавить переписки»."""
    have = set(set_item_ids(set_id))
    return [r for r in get_outcome_rows(uploaded_by=user.get("id")) if r["id"] not in have]
```
  (`skipped` в тесте: 4 переданных − 1 добавлена = 3; `full` — истина, только если что-то не влезло из-за лимита.)
- [ ] **Step 4:** прогон → PASS.

### Task 10: Роутер наборов

**Files:** Create `app/routers/outcome_sets.py`; Modify `app/main.py`; Test `tests/test_outcome_sets.py`

Маршруты: `GET /compare/sets`; `POST /compare/sets` (`title`) → `/compare/sets/<id>`; `GET /compare/sets/{sid}`;
`POST /compare/sets/{sid}/rename`; `POST /compare/sets/{sid}/delete` → `/compare/sets`; `POST /compare/sets/{sid}/add` (`ids` — список);
`POST /compare/sets/{sid}/remove` (`aid`). Ответ на чужой/несуществующий набор — 404 со страницей ошибки как у сравнения
(`_render("error.html", …)` если так делает `compare.py`; иначе JSON `{"error": errors.SET_NOT_FOUND}` 404).

- [ ] **Step 1: тест**

```python
def _post(c, url, data, page="/compare/sets"):
    token = extract_csrf(c.get(page).text)
    return c.post(url, data={"csrf_token": token, **data}, follow_redirects=False)


def test_create_add_remove_via_pages(owner, monkeypatch):
    fake_ai(monkeypatch, REFUSE)
    c = owner["client"]
    assert "Успешные и неуспешные" in c.get("/compare/sets").text
    r = _post(c, "/compare/sets", {"title": "  "})
    assert r.status_code == 303 and "error=" in r.headers["location"]
    r = _post(c, "/compare/sets", {"title": "Ноябрь"})
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    a, b = mk_chat(owner["op"], owner["uid"], client="Аркадий"), mk_chat(owner["op"], owner["uid"], client="Борис")
    page = c.get(f"/compare/sets/{sid}").text
    assert "Ноябрь" in page and "Аркадий" in page                         # в выборе «Добавить переписки»
    token = extract_csrf(page)
    # httpx 0.28: список пар в data теряется — только словарь со списком
    r = c.post(f"/compare/sets/{sid}/add", data={"csrf_token": token, "ids": [str(a), str(b)]},
               follow_redirects=False)
    assert r.status_code == 303 and set(set_item_ids(sid)) == {a, b}
    page = c.get(f"/compare/sets/{sid}").text
    assert "Нет денег сейчас" in page
    _post(c, f"/compare/sets/{sid}/remove", {"aid": str(a)}, page=f"/compare/sets/{sid}")
    assert set_item_ids(sid) == [b]
    _post(c, f"/compare/sets/{sid}/rename", {"title": "Декабрь"}, page=f"/compare/sets/{sid}")
    assert get_set(sid)["title"] == "Декабрь"
    _post(c, f"/compare/sets/{sid}/delete", {}, page=f"/compare/sets/{sid}")
    assert get_set(sid) is None


def test_foreign_set_hidden_and_admin_read_only(owner):
    sid = create_set("Чужой набор", owner["uid"])
    name = _uniq("stranger")
    create_user(name, "testpass12345", role="operator", operator_id=owner["op"])
    other = login_client(TestClient(app), name, "testpass12345")
    assert other.get(f"/compare/sets/{sid}").status_code == 404
    assert "Чужой набор" not in other.get("/compare/sets").text
    adm = _uniq("adm")
    create_user(adm, "testpass12345", role="admin")
    ac = login_client(TestClient(app), adm, "testpass12345")
    page = ac.get(f"/compare/sets/{sid}").text
    assert "Чужой набор" in page and f"/compare/sets/{sid}/add" not in page
    mine = mk_chat(owner["op"], owner["uid"])
    assert _post(ac, f"/compare/sets/{sid}/add", {"ids": str(mine)}, page=f"/compare/sets/{sid}").status_code == 403
```
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: `app/routers/outcome_sets.py`**

```python
"""Наборы переписок продажника: список, состав, исходы, разбор ИИ (services/outcome_sets.py)."""
from __future__ import annotations

from typing import List
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import errors
from app.db import create_set, delete_set, get_set, list_sets, remove_set_item, rename_set
from app.services import outcome_sets as S
from app.services import outcomes as O
from app.web import _budget_note, _qint, _render, _sees_all_reports, get_current_user

router = APIRouter()
TITLE_MAX = 80


def _title(raw) -> str:
    return " ".join(str(raw or "").split())[:TITLE_MAX]


def _load(request: Request, sid: int):
    """(user, set) или ответ: вход / 404."""
    user = get_current_user(request)
    if not user:
        return None, None, RedirectResponse(url="/login", status_code=302)
    s = get_set(sid)
    if not S.can_view(user, s):
        return user, None, JSONResponse({"error": errors.SET_NOT_FOUND}, status_code=404)
    return user, s, None


@router.get("/compare/sets", response_class=HTMLResponse)
async def sets_page(request: Request):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    sees_all = _sees_all_reports(user)
    return _render("outcome_sets.html", {
        "request": request, "current_user": user, "tab": "sets", "sets": S.with_counts(list_sets(None if sees_all else user.get("id"))),
        "show_owner": sees_all, "error": request.query_params.get("error") or "", "title_max": TITLE_MAX,
    })


@router.post("/compare/sets")
async def sets_create(request: Request, title: str = Form("")):
    user = get_current_user(request)
    if not user:
        return RedirectResponse(url="/login?expired=1", status_code=302)
    t = _title(title)
    if not t:
        return RedirectResponse(url="/compare/sets?error=" + quote(errors.SET_TITLE_EMPTY), status_code=303)
    return RedirectResponse(url=f"/compare/sets/{create_set(t, user.get('id'))}", status_code=303)


@router.get("/compare/sets/{sid}", response_class=HTMLResponse)
async def set_page(request: Request, sid: int):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    rows = S.set_rows(sid)
    sees_all = _sees_all_reports(user)
    ctx = {
        "request": request, "current_user": user, "tab": "sets", "s": s, "rows": rows,
        "can_edit": S.can_edit_items(user, s), "picker": S.picker_rows(user, sid) if S.can_edit_items(user, s) else [],
        "set_max": S.SET_MAX, "notice": request.query_params.get("notice") or "",
        "OUTCOMES": O.OUTCOMES, "REASONS_FAIL": O.REASONS_FAIL, "REASONS_BUY": O.REASONS_BUY,
        "counts": {"ok": sum(1 for r in rows if O.is_success(r["e"])), "fail": sum(1 for r in rows if O.is_fail(r["e"])),
                   "other": sum(1 for r in rows if not (O.is_success(r["e"]) or O.is_fail(r["e"])))},
        "back": f"/compare/sets/{sid}", "budget_note": _budget_note(False) if sees_all else "",
        "report": None, "attempt": None, "history": [], "run_problem": "", "stale": False,   # заполняет часть D
        "can_run": True,   # видеть набор = можно запускать разбор (владелец или главный админ)
    }
    S.fill_report_ctx(ctx, user)   # часть D; в части C — функция-заглушка, ничего не делает
    return _render("outcome_set.html", ctx)


@router.post("/compare/sets/{sid}/rename")
async def set_rename(request: Request, sid: int, title: str = Form("")):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    if _title(title):
        rename_set(sid, _title(title))
    return RedirectResponse(url=f"/compare/sets/{sid}", status_code=303)


@router.post("/compare/sets/{sid}/delete")
async def set_delete(request: Request, sid: int):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    delete_set(sid)
    return RedirectResponse(url="/compare/sets", status_code=303)


@router.post("/compare/sets/{sid}/add")
async def set_add(request: Request, sid: int, ids: List[str] = Form([])):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    if not S.can_edit_items(user, s):
        return JSONResponse({"error": errors.SET_ONLY_OWNER}, status_code=403)
    res = S.add_chats(user, s, [i for i in (_qint(x) for x in ids) if i])
    return RedirectResponse(url=f"/compare/sets/{sid}" + ("?notice=full" if res["full"] else ""), status_code=303)


@router.post("/compare/sets/{sid}/remove")
async def set_remove(request: Request, sid: int, aid: str = Form("")):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    if not S.can_edit_items(user, s):
        return JSONResponse({"error": errors.SET_ONLY_OWNER}, status_code=403)
    if _qint(aid):
        remove_set_item(sid, _qint(aid))
    return RedirectResponse(url=f"/compare/sets/{sid}", status_code=303)
```
  В `outcome_sets.py` (сервис) добавить `SET_MAX` в импорт-реэкспорт (`from app.db import SET_MAX`) и заглушку:
  `def fill_report_ctx(ctx: dict, user: dict) -> None: return None` (заменяется в Task 14).
- [ ] **Step 4:** `app/main.py` — подключить `outcome_sets` (модуль роутера) после `reasons`.
- [ ] **Step 5:** шаблоны — Task 12, потом прогон.

### Task 11: Загрузка в набор (`to_set`)

**Files:** Modify `app/routers/upload.py`, `templates/upload.html` (последним); Test `tests/test_outcome_sets.py`

Правила (спецификация §2 п.4): только владелец; не вместе с `add_to`; роль принудительно 2; файлов не больше свободных мест;
дубликат своего продажника → в набор; своего набивщика / чужой → не идёт; все дубликаты → возврат на страницу набора.

- [ ] **Step 1: тест**

```python
def _upload_to_set(c, op_name, paths, sid, stage="2", extra=None):
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}
    files = [("files", (p.name, p.read_bytes(), "application/json")) for p in paths]
    data = {"operator_name": op_name, "stage": stage, "to_set": str(sid), **(extra or {})}
    return c.post("/analyze", files=files, headers=csrf, follow_redirects=False, data=data)


def test_upload_into_set(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_analyses_for_operator, get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    sid = create_set("Загрузка", uid)
    p1, p2 = create_telegram_json("Первый"), create_telegram_json("Второй")
    # Роль из формы игнорируется — в наборе только продажник
    r = _upload_to_set(c, test_operator["name"], [p1], sid, stage="1")
    assert r.status_code == 303 and r.headers["location"].startswith(f"/compare/sets/{sid}")
    a1, = [a["id"] for a in get_analyses_for_operator(test_operator["id"], 10)]
    assert set_item_ids(sid) == [a1]
    # Повтор того же файла + новый: старый уже загружен — добавлен в набор без дубля, новый — сохранён
    r = _upload_to_set(c, test_operator["name"], [p1, p2], sid)
    assert len(get_analyses_for_operator(test_operator["id"], 10)) == 2 and len(set_item_ids(sid)) == 2
    # Все уже загружены → снова на страницу набора, а не ошибка
    r = _upload_to_set(c, test_operator["name"], [p1], sid)
    assert r.headers["location"].startswith(f"/compare/sets/{sid}") and "error=" not in r.headers["location"]
    # Вместе с add_to — ошибка
    r = _upload_to_set(c, test_operator["name"], [p2], sid, extra={"add_to": str(a1)})
    assert "error=" in r.headers["location"] and f"to_set={sid}" in r.headers["location"]


def test_upload_into_foreign_or_full_set(client, test_operator, create_telegram_json, monkeypatch):
    from app.db import get_user_by_username
    monkeypatch.setenv("AI_AUTO_BLOCKS", "0")
    c = login_client(client, test_operator["name"], test_operator["password"])
    uid = get_user_by_username(test_operator["name"])["id"]
    foreign = create_set("Чужой", uid + 100000)
    r = _upload_to_set(c, test_operator["name"], [create_telegram_json("Ч")], foreign)
    assert "error=" in r.headers["location"]
    full = create_set("Полный", uid)
    add_set_items(full, [mk_chat(test_operator["id"], uid) for _ in range(19)])
    r = _upload_to_set(c, test_operator["name"], [create_telegram_json("Х1"), create_telegram_json("Х2")], full)
    assert "error=" in r.headers["location"] and len(set_item_ids(full)) == 19     # ничего не сохранено
```
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: `upload.py`**
  - Сигнатура `analyze`: добавить `to_set: str = Form("")`. Импорт `from app.db import get_set, set_item_ids, SET_MAX`
    и `from app.services import outcome_sets as S`.
  - Сразу после вычисления `add = _add_target(...)`:

```python
    # Загрузка в набор «успешные и неуспешные»: только владелец, только продажник
    target_set = get_set(_qint(to_set)) if _qint(to_set) else None
    if target_set and not S.can_edit_items(current_user, target_set):
        target_set = None
    if target_set:
        stage = "2"
```
  - В `_err`: `if _qint(to_set): extra += f"&to_set={_qint(to_set)}"`.
  - После проверки числа файлов (`MAX_UPLOAD_FILES`):

```python
    if to_set and not target_set:
        return _err("Набор не найден или загружать в него может только тот, кто его создал.")
    if target_set and add_to:
        return _err("Нельзя одновременно дозагружать в анализ и в набор — выберите что-то одно.")
    if target_set and len(files) > SET_MAX - len(set_item_ids(target_set["id"])):
        free = SET_MAX - len(set_item_ids(target_set["id"]))
        return _err(f"В наборе осталось мест: {max(free, 0)}. Выберите меньше файлов или уберите переписки из набора.")
```
  - Перед дедупликацией (после вычисления `file_hashes`): отобрать существующие свои разборы продажника для дубликатов:

```python
        set_existing, set_stage1, set_foreign = [], 0, 0
        if target_set:
            for h in dict.fromkeys(file_hashes):
                mine = [r for r in chats_by_hash(h) if r.get("uploaded_by") == uploader_id]
                if not mine:
                    if chat_exists_for_operator(target_op_id, h):
                        set_foreign += 1          # загружен к этому оператору другим пользователем
                    continue
                sellers = [r["analysis_id"] for r in mine
                           if int((get_analysis_by_id(r["analysis_id"]) or {}).get("stage") or 2) == 2]
                if sellers:
                    set_existing.append(max(sellers))   # самый новый разбор продажника
                else:
                    set_stage1 += 1               # загружен как набивщик
```
  - Хелпер в конце обработки (и в ветке `if not keep:` перед возвратом):

```python
def _to_set_redirect(user, target_set, ids, existing_n, stage1_n, foreign_n) -> RedirectResponse:
    res = S.add_chats(user, target_set, ids)
    q = [f"{k}={v}" for k, v in (("existing", existing_n), ("stage1", stage1_n), ("foreign", foreign_n)) if v]
    if res["full"]:
        q.append("notice=full")
    return RedirectResponse(url=f"/compare/sets/{target_set['id']}" + ("?" + "&".join(q) if q else ""), status_code=303)
```
    - ветка `if not keep:` в начале: `if target_set: _auto_outcomes(refreshed); return _to_set_redirect(current_user, target_set, set_existing, len(set_existing), set_stage1, set_foreign)`.
    - в конце (вместо `url = f"/analysis/{saved_aids[0]}"…` при `target_set`): `return _to_set_redirect(current_user, target_set, saved_aids + set_existing, len(set_existing), set_stage1, set_foreign)`.
    - `add_chats` сам запускает определение исхода новых переписок набора — в этом случае `_auto_outcomes(saved_aids…)` не нужен, но и не вредит (захват в БД).
  - `upload_form`: при `?to_set=<id>` своего набора — в контекст `"to_set": target_set`, `pre_stage = 2`.
- [ ] **Step 4:** `templates/upload.html` (после рестарта): если `to_set` — плашка «Переписки попадут в набор «{{ to_set.title }}»», скрытое поле
  `<input type="hidden" name="to_set" value="{{ to_set.id }}">`, переключатель роли заблокирован на «Продажник», блок дозагрузки в анализ не показывать.
- [ ] **Step 5:** прогон `tests/test_outcome_sets.py tests/test_reupload.py tests/test_web.py` → PASS.

### Task 12: Шаблоны наборов (без разбора)

**Files:** Create `templates/outcome_sets.html`, `templates/outcome_set.html`, `templates/_outcome_styles.html`

- [ ] **`outcome_sets.html`**: заголовок «Успешные и неуспешные», лид «Соберите 4–20 переписок продажника с разным исходом — ИИ найдёт, что помогает продать, что мешает, на какой фазе теряем и какие неудачи не по вине оператора.»; вкладки; ошибка `error`; форма «Новый набор» (поле `title`, `maxlength={{ title_max }}`, required, кнопка «Создать»); таблица наборов: название-ссылка, «N переписок: успешных X, неуспешных Y, не идут в разбор Z», «Разобран DD.MM.YYYY» или «Ещё не разбирали», у главного админа колонка «Создал». Пусто — «Наборов пока нет. Набор — это 4–20 переписок продажника, которые ИИ разберёт вместе.»
- [ ] **`outcome_set.html`**:
  1. Шапка: название, форма переименования в `<details>` «Переименовать», форма удаления (`data-confirm-text="Набор и его разборы удалятся. Сами переписки останутся."`), счётчики «Успешных N · Неуспешных N · Не идут в разбор N»; вкладки.
  2. Уведомления (из query): `notice=full` → «В наборе не больше 20 переписок — часть не добавлена.»;
     `existing=N` → «N уже были загружены — добавлены в набор.»; `stage1=N` → «N загружены ранее как набивщик — в набор не пошли.»;
     `foreign=N` → «N загружены к этому оператору другим пользователем — в набор не пошли.» (роутер кладёт их в `ctx` через `_qint`).
  3. «Состав набора» — таблица: собеседник (ссылка `/analysis/{{ r.id }}`), оператор, дата, `outcome_cell(r, back, csrf_token)`, кнопка «Убрать» (форма `remove`, только `can_edit`).
  4. Если `can_edit`: `<details>` «Добавить переписки» — фильтр по оператору (JS на `data-op`), поиск по имени (JS), список чекбоксов `name="ids"` из `picker`, кнопка «Добавить»; ссылка «Загрузить новые файлы» → `/upload?to_set={{ s.id }}`.
  5. Блок разбора (часть D) — `{% if report is defined %}…` через include `_set_report.html` (создаётся в Task 15); в части C — не подключать.
  6. Скрипт опроса исходов — тот же, что в `reasons.html` (вынести в `_outcome_poll.html` и подключить в обоих шаблонах).
- [ ] Прогон `tests/test_outcome_sets.py` → PASS, полный прогон → PASS.
- [ ] **Выкатка части C**: копия сайта (набор с 5 переписками, исходы вписаны вручную, без ИИ), скриншоты 1280/1440, ревьюер, бэкап, рестарт, затем правка `upload.html`; проверка `/compare/sets`, `/upload?to_set=…` = 200.

---

# Часть D. Разбор набора

### Task 13: Разборы набора в БД

**Files:** Modify `app/db.py` (конец; `delete_operator` не трогаем); Test `tests/test_outcome_sets.py`

- [ ] **Step 1: тест**

```python
from app.db import claim_set_report, fail_set_report, get_set_reports, get_conn, save_set_report


def test_report_claim_save_history(owner):
    sid = create_set("x", owner["uid"])
    rid = claim_set_report(sid, owner["uid"])
    assert rid and claim_set_report(sid, owner["uid"]) is None        # идёт — второй не начинаем
    save_set_report(rid, {"summary": "ок"}, "claude-opus-5-5", "k1")
    rid2 = claim_set_report(sid, owner["uid"])
    fail_set_report(rid2, "сбой")
    reps = get_set_reports(sid)
    assert [r["status"] for r in reps] == ["error", "done"] and reps[1]["result"]["summary"] == "ок"
    rid3 = claim_set_report(sid, owner["uid"])
    with get_conn() as conn:
        conn.execute("UPDATE outcome_set_reports SET started_at = '2000-01-01T00:00:00' WHERE id = ?", (rid3,))
    assert get_set_reports(sid)[0]["status"] == "error"               # зависший — ошибка
    assert claim_set_report(sid, owner["uid"])                         # и можно запустить снова


def test_delete_operator_cleans_set_items(owner):
    from app.db import delete_operator
    sid = create_set("x", owner["uid"])
    add_set_items(sid, [mk_chat(owner["op"], owner["uid"])])
    delete_operator(owner["op"])
    assert set_item_ids(sid) == [] and get_set(sid) is not None         # набор остаётся, состав очищен
```
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: функции**

```python
SET_REPORT_INTERRUPTED = "Разбор набора прервался — попробуйте ещё раз."


def _set_report_dead(row: dict) -> bool:
    return _compare_dead(row)    # то же правило: владелец умер или старше LLM_STALE_MINUTES


def get_set_reports(set_id: int, limit: int = 30) -> List[Dict]:
    """Разборы набора, новые первыми; result — разобранный result_json; зависший running → error."""
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT r.*, u.username AS by_name FROM outcome_set_reports r LEFT JOIN users u ON u.id = r.started_by "
            "WHERE r.set_id = ? ORDER BY r.id DESC LIMIT ?", (int(set_id), int(limit))).fetchall()]
    for d in rows:
        try:
            d["result"] = json.loads(d.get("result_json") or "null")
        except ValueError:
            d["result"] = None
        if d.get("status") == "running" and _set_report_dead(d):
            d["status"], d["error"] = "error", SET_REPORT_INTERRUPTED
    return rows


def claim_set_report(set_id: int, user_id: Optional[int]) -> Optional[int]:
    """Начать разбор набора: id новой строки или None — разбор уже идёт (второй клик, соседний воркер)."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, started_at, owner FROM outcome_set_reports WHERE set_id = ? "
                           "ORDER BY id DESC LIMIT 1", (int(set_id),)).fetchone()
        if row and row["status"] == "running" and not _set_report_dead(dict(row)):
            return None
        cur = conn.execute("INSERT INTO outcome_set_reports (set_id, status, owner, started_by, started_at) "
                           "VALUES (?, 'running', ?, ?, ?)", (int(set_id), PROCESS_OWNER, user_id, now))
        return cur.lastrowid


def save_set_report(report_id: int, result: dict, model: str, src_key: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE outcome_set_reports SET status = 'done', result_json = ?, model = ?, src_key = ?, "
                     "created_at = ?, error = NULL WHERE id = ?",
                     (json.dumps(result, ensure_ascii=False), model, src_key, datetime.now().isoformat(), int(report_id)))


def fail_set_report(report_id: int, error: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE outcome_set_reports SET status = 'error', error = ?, created_at = ? WHERE id = ?",
                     (error, datetime.now().isoformat(), int(report_id)))
```
  Проверить, что `outcome_sets.last_at` в `list_sets` берёт только `done` (уже так).
- [ ] **Step 4:** прогон → PASS.

### Task 14: Разбор набора — вход, ответ, правила

**Files:** Modify `app/services/outcome_sets.py`; Test `tests/test_outcome_sets.py`

- [ ] **Step 1: тест** — набор из 4 переписок: 2 «купил», 2 «отказался»; у одной неуспешной готовый разбор с фазами `stuck=3`.

```python
from app.db import save_llm_qualitative, set_outcome_user
from app.services import outcome_sets as S

LINES = {
    "s1": ["[01.10 10:00] Оператор: я сам так зашёл, рассказал про жену", "[01.10 10:05] Аня: ну давай, оплачу"],
    "s2": ["[01.10 10:00] Оператор: я сам так зашёл, рассказал про жену", "[01.10 10:05] Вика: беру"],
    "f1": ["[01.10 10:00] Оператор: ну так что, берёшь?", "[01.10 10:05] Гена: отстань"],
    "f2": ["[01.10 10:00] Оператор: ну так что, берёшь?", "[01.10 10:05] Дима: это развод, все вы такие"],
}


def _phases(stuck):
    ph = {k: {"status": "achieved", "summary": "", "wins": [], "fails": []} for k in ("f2", "f3", "f4")}
    ph["f3"]["status"] = "failed"
    ph["f4"]["status"] = "not_reached"      # иначе _norm_phases посчитает «дошли до Ф4»
    return {"overall": 6.0, "scores": {}, "strengths": [], "weaknesses": [], "phases": {"reached": stuck, **ph}}


@pytest.fixture
def full_set(owner):
    me = {"id": owner["uid"], "role": "operator", "operator_id": owner["op"]}
    ids = {}
    for key, names in (("s1", "Аня"), ("s2", "Вика"), ("f1", "Гена"), ("f2", "Дима")):
        ids[key] = mk_chat(owner["op"], owner["uid"], client=names, lines=LINES[key])
        set_outcome_user(ids[key], {"outcome": "bought" if key[0] == "s" else "refused",
                                    "reason_code": "trust" if key[0] == "s" else "no_trust", "reason": ""}, owner["uid"])
    save_llm_qualitative(ids["f1"], "## Разбор", "m", _phases(3))
    sid = create_set("Полный", owner["uid"])
    S.add_chats(me, get_set(sid), list(ids.values()))
    return {"sid": sid, "ids": ids, "me": me}


AI_SET = {
    "summary": "Успешные начинаются с личной истории, в неуспешных давят.",
    "helps": [{"text": "Личная история перед предложением", "chats": ["П1", "П2", "П3"],
               "quote": "я сам так зашёл, рассказал про жену", "quote_chat": "П1"},
              {"text": "Разовое", "chats": ["П1"], "quote": "", "quote_chat": ""}],
    "hurts": [{"text": "Давит на решение", "chats": ["П3", "П4", "П9"], "quote": "ну так что, берёшь?", "quote_chat": "П3"}],
    "phases": {"f2": "", "f3": "Спорит вместо разбора сомнения", "f4": ""},
    "not_operator": [{"chat": "П4", "why": "Считает всё разводом с первых слов", "quotes": ["это развод, все вы такие"]},
                     {"chat": "П3", "why": "лишнее", "quotes": []}],
    "per_chat": [{"chat": "П1", "phase_lost": "f2", "reason": "Купил после истории", "blame": "client"},
                 {"chat": "П2", "phase_lost": "none", "reason": "Купил", "blame": "operator"},
                 {"chat": "П3", "phase_lost": "f2", "reason": "Давление", "blame": "operator"},
                 {"chat": "П4", "phase_lost": "f2", "reason": "Не верит", "blame": "client"}],
    "advice": {"do": ["Начинать с личной истории"], "dont": ["Торопить с решением"]},
}


def test_run_problem(full_set, owner):
    sid = full_set["sid"]
    assert S.run_problem(S.set_rows(sid)) == ""
    set_outcome_user(full_set["ids"]["s1"], {"outcome": "unclear", "reason_code": "", "reason": ""}, owner["uid"])
    assert "4" in S.run_problem(S.set_rows(sid))                        # в разбор идёт 3 — мало
    for k in ("s1", "s2"):
        set_outcome_user(full_set["ids"][k], {"outcome": "refused", "reason_code": "other", "reason": ""}, owner["uid"])
    assert "успешн" in S.run_problem(S.set_rows(sid))


def test_build_and_clean(full_set, monkeypatch):
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    rid = S.start_report(full_set["me"], get_set(full_set["sid"]))
    assert rid and len(calls) == 1 and calls[0]["model"] == "claude-opus-5-5"
    u = calls[0]["user"]
    assert "=== П1" in u and "=== П4" in u and "Купил" in u and "рассказал про жену" in u
    rep = get_set_reports(full_set["sid"])[0]
    assert rep["status"] == "done" and rep["model"] == "claude-opus-5-5"
    res, ids = rep["result"], full_set["ids"]
    # helps: только успешные (П3 неуспешная — убрана), разовое отброшено; X из Y успешных
    assert len(res["helps"]) == 1 and res["helps"][0]["chats"] == [ids["s1"], ids["s2"]] and res["helps"][0]["of"] == 2
    assert res["helps"][0]["quote"] == "я сам так зашёл, рассказал про жену"
    # hurts: П4 (вина собеседника) и П9 (не из набора) убраны → осталась одна переписка → пункт отброшен
    assert res["hurts"] == []
    # не по вине оператора — только П4; запись для П3 отброшена
    assert [x["chat"] for x in res["not_operator"]] == [ids["f2"]]
    assert res["not_operator"][0]["quotes"] == ["это развод, все вы такие"]
    pc = {x["chat"]: x for x in res["per_chat"]}
    assert pc[ids["s1"]]["phase"] == "none" and pc[ids["s1"]]["blame"] == ""     # успешная: без фазы и вины
    assert pc[ids["f1"]]["phase"] == "f3"                                         # из готового разбора (stuck)
    assert pc[ids["f2"]]["phase"] == "f2"                                         # нет разбора → от ИИ
    assert res["counts"] == {"success": 2, "fail": 2, "client": 1}
    f3 = next(p for p in res["phases"] if p["key"] == "f3")
    assert f3["lost"] == 1 and f3["client"] == 0 and f3["reason"] == "Спорит вместо разбора сомнения"
    assert res["chats"][str(ids["s1"])]["client"] == "Аня"


def test_stale_and_no_double_run(full_set, owner, monkeypatch):
    calls = []
    fake_ai_sets(monkeypatch, AI_SET, calls)
    s = get_set(full_set["sid"])
    S.start_report(full_set["me"], s)
    assert not S.is_stale(full_set["sid"])
    set_outcome_user(full_set["ids"]["s1"], {"outcome": "bought", "reason_code": "own_wish", "reason": ""}, owner["uid"])
    assert S.is_stale(full_set["sid"])                                  # причина поменялась → устарел
    claim_set_report(full_set["sid"], owner["uid"])                     # идёт другой запуск
    assert S.start_report(full_set["me"], s) is None and len(calls) == 1


def fake_ai_sets(monkeypatch, answer, calls=None):
    from app import jobs
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def fake(system, user, tool, max_tokens=4000, model=None):
        if calls is not None:
            calls.append({"system": system, "user": user, "tool": tool, "model": model})
        if isinstance(answer, Exception):
            raise answer
        return json.loads(json.dumps(answer))
    monkeypatch.setattr(S, "_call_claude_structured", fake)
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (fn(*a, **k), True)[1])
```
  Пояснение к тесту фазы f1: в `_phases(3)` Ф3 `failed`, Ф4 `not_reached` → `_norm_phases` даёт `reached=3`, `stuck=3` → «f3».
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: реализация** (дописать в `app/services/outcome_sets.py`)

```python
import copy
import hashlib
import json
import os
import re

from app import errors, jobs
from app.db import claim_set_report, fail_set_report, get_set_reports, save_set_report, text_stamp
from app.services.chat_compare import _norm, load_side
from app.services.llm_analysis import (LLMCallError, LLMConfigError, _call_claude_structured, _norm_phases,
                                       _strip_leaks)
from app.services.llm_usage import llm_context, llm_purpose
from app.services.qual_prompts import PHASE_GOALS, _COMMON_RULES_SELLER

RUN_MIN = 4
TEXT_MAX = 350_000
PHASES = (("f2", "Ф2 · доверие и цели"), ("f3", "Ф3 · возражения"), ("f4", "Ф4 · желание купить"))


def set_model() -> str:
    return (os.environ.get("ANTHROPIC_SET_MODEL") or "claude-opus-5-5").strip()


def included(rows: List[dict]) -> List[dict]:
    """Переписки, которые идут в разбор: исход определён и это успех или неуспех."""
    return [r for r in rows if O.is_success(r["e"]) or O.is_fail(r["e"])]


def run_problem(rows: List[dict], sides: Optional[dict] = None) -> str:
    """Почему разбор сейчас нельзя запустить — словами; пусто, если можно."""
    if any(r["e"]["state"] == "running" for r in rows):
        return "ИИ ещё определяет исход части переписок — подождите минуту."
    inc = included(rows)
    if len(inc) < RUN_MIN:
        return f"Для разбора нужно хотя бы {RUN_MIN} переписки с известным исходом (купил, отказался или пропал) — сейчас {len(inc)}."
    if not any(O.is_success(r["e"]) for r in inc):
        return "В наборе нет ни одной успешной переписки — сравнивать не с чем. Добавьте переписку, где собеседник купил."
    if not any(O.is_fail(r["e"]) for r in inc):
        return "В наборе нет ни одной неуспешной переписки — добавьте переписку, где собеседник отказался или пропал."
    if sides is not None and sum(len(sides[r["id"]]["transcript"]) for r in inc if r["id"] in sides) > TEXT_MAX:
        return "Переписки в наборе слишком длинные для одного разбора — уберите одну-две самые длинные."
    return ""


def _llm_stamp(side: dict) -> str:
    return hashlib.sha256((side.get("md") or "").encode("utf-8")).hexdigest()[:12]


def src_key(rows: List[dict], sides: dict) -> str:
    """Отпечаток того, что читал ИИ: состав, исходы с причинами, тексты и готовые разборы."""
    parts = sorted("|".join([str(r["id"]), r["e"]["outcome"], r["e"]["reason_code"], r["e"]["reason"],
                             text_stamp(r), _llm_stamp(sides.get(r["id"]) or {})]) for r in included(rows))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _sides(rows: List[dict]) -> dict:
    return {r["id"]: s for r in included(rows) if (s := load_side(r["id"]))}


def is_stale(set_id: int) -> bool:
    done = [r for r in get_set_reports(set_id) if r["status"] == "done"]
    if not done:
        return False
    rows = set_rows(set_id)
    return done[0].get("src_key") != src_key(rows, _sides(rows))


# ── Промпт и схема ───────────────────────────────────────────────────────────

_TASK = """\
Ты — профессиональный аналитик переписок продажника. Тебе дают НАБОР переписок разных собеседников
(операторы могут быть разные) с известным исходом: купил — успех; отказался или пропал — неуспех.
Каждая переписка помечена меткой П1, П2, … — ссылайся на переписки только этими метками.
Найди общее и верни результат через инструмент analyze_set.

{rules}

КАК РАЗБИРАТЬ
- Исход каждой переписки дан и проверен человеком — не спорь с ним, ищи причины.
- per_chat — строка на КАЖДУЮ переписку: phase_lost — фаза, на которой сорвался неуспешный
  разговор (f2, f3, f4; у успешных — none); reason — главная причина одной фразой; blame — чья
  ответственность за неуспех: operator, client (собеседник с самого начала был настроен негативно
  или не подходил: нет денег, не верит в инсайды, грубит — оператор на это не влиял) или both.
- helps — приёмы, которые есть минимум в ДВУХ успешных переписках; hurts — ошибки оператора,
  которые есть минимум в ДВУХ неуспешных. Разовое не пиши. chats — метки, где это есть; quote —
  короткая дословная цитата без метки времени из одной из них, quote_chat — её метка.
- not_operator — неуспешные переписки, где виноват собеседник (blame = client): why — почему так
  считаешь, quotes — 1–3 дословные реплики собеседника.
- phases — для f2, f3, f4 одна фраза: типичная причина срыва на этой фазе; срывов нет — пусто.
- advice — 3–5 практичных советов операторам: do — что делать, dont — чего избегать; каждый
  опирается на найденное выше, без общих слов.
- summary — два-три предложения о главном. Если неудачи в основном по вине собеседников или
  различий мало — так и скажи, не придумывай ошибок.
- Пиши коротко и обычным языком. Внутренние слова (номера стандартов, названия полей) не выноси.
"""

_REF = {"type": "array", "items": {"type": "string"}}
_POINT = {"type": "object", "properties": {"text": {"type": "string"}, "chats": _REF, "quote": {"type": "string"},
                                            "quote_chat": {"type": "string"}},
          "required": ["text", "chats", "quote", "quote_chat"]}
SET_TOOL = {
    "name": "analyze_set",
    "description": "Разбор набора переписок продажника с разным исходом.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "helps": {"type": "array", "items": _POINT},
            "hurts": {"type": "array", "items": _POINT},
            "phases": {"type": "object", "properties": {k: {"type": "string"} for k, _ in PHASES},
                       "required": [k for k, _ in PHASES]},
            "not_operator": {"type": "array", "items": {"type": "object", "properties": {
                "chat": {"type": "string"}, "why": {"type": "string"}, "quotes": _REF},
                "required": ["chat", "why", "quotes"]}},
            "per_chat": {"type": "array", "items": {"type": "object", "properties": {
                "chat": {"type": "string"}, "phase_lost": {"type": "string", "enum": ["f2", "f3", "f4", "none"]},
                "reason": {"type": "string"}, "blame": {"type": "string", "enum": ["operator", "client", "both"]}},
                "required": ["chat", "phase_lost", "reason", "blame"]}},
            "advice": {"type": "object", "properties": {"do": _REF, "dont": _REF}, "required": ["do", "dont"]},
        },
        "required": ["summary", "helps", "hurts", "phases", "not_operator", "per_chat", "advice"],
    },
}


def system_set() -> str:
    return _TASK.format(rules=_COMMON_RULES_SELLER + PHASE_GOALS)


def _block(label: str, r: dict, side: dict) -> str:
    e = r["e"]
    why = f" — {e['reason_label']}" if e["reason_label"] else ""
    note = f" ({e['reason']})" if e["reason"] else ""
    return (f"=== {label}: оператор {side['operator']}, собеседник {side['client']}, исход: {e['label']}{why}{note} ===\n"
            f"--- готовый разбор {label} ---\n{side.get('md') or 'Разбора нет: смотри по тексту.'}\n\n"
            f"--- текст {label} ---\n{side['transcript']}\n")


# ── Проверка ответа ──────────────────────────────────────────────────────────

def phase_lost(side: dict, success: bool, ai_phase: str) -> str:
    """Фаза срыва по единому правилу (спецификация §4): у успешных — none; есть готовый разбор с фазами —
    stuck, иначе reached, иначе f2; разбора нет — фаза от ИИ (none у неуспешной → unknown)."""
    if success:
        return "none"
    data = copy.deepcopy((side or {}).get("data") or {})
    if isinstance(data.get("phases"), (dict, str)):
        _norm_phases(data)
        ph = data.get("phases")
        if isinstance(ph, dict):
            for k in ("stuck", "reached"):
                if ph.get(k) in (2, 3, 4):
                    return f"f{ph[k]}"
            return "f2"
    return ai_phase if ai_phase in ("f2", "f3", "f4") else "unknown"


def clean_result(raw: dict, labels: dict, rows_by_id: dict, sides: dict) -> dict:
    """labels: «П1» → analysis_id. Ссылки только на переписки набора, цитаты — только из их текстов,
    вина и фазы — по единым правилам; метки заменены на analysis_id."""
    hay = {aid: f" {_norm(s['transcript'])} " for aid, s in sides.items()}
    succ = {aid for aid, r in rows_by_id.items() if O.is_success(r["e"])}
    fail = {aid for aid, r in rows_by_id.items() if O.is_fail(r["e"])}

    def aid_of(lbl) -> Optional[int]:
        return labels.get(str(lbl or "").strip())

    def quote_ok(q: str, aid: Optional[int]) -> bool:
        n = _norm(q)
        return bool(aid) and len(n) >= 8 and f" {n} " in hay.get(aid, "")

    # Вина — только из per_chat; у успешных её нет; нет строки — operator
    per_raw = {aid_of(x.get("chat")): x for x in raw.get("per_chat") or [] if isinstance(x, dict) and aid_of(x.get("chat"))}
    blame = {}
    for aid in fail:
        b = (per_raw.get(aid) or {}).get("blame")
        blame[aid] = b if b in ("operator", "client", "both") else "operator"
    client_fail = {aid for aid, b in blame.items() if b == "client"}
    op_fail = fail - client_fail

    def points(key: str, allowed: set) -> List[dict]:
        out = []
        for p in (raw.get(key) or [])[:8]:
            if not isinstance(p, dict) or not str(p.get("text") or "").strip():
                continue
            chats = [a for a in dict.fromkeys(aid_of(c) for c in p.get("chats") or []) if a in allowed]
            if len(chats) < 2:
                continue
            qa = aid_of(p.get("quote_chat"))
            quote = str(p.get("quote") or "").strip().strip("«»\"")
            if qa not in chats or not quote_ok(quote, qa):
                quote, qa = "", None
            out.append({"text": str(p["text"]).strip(), "chats": chats, "quote": quote, "quote_chat": qa,
                        "of": len(allowed)})
        return out

    phase_of = {}
    for aid in succ | fail:
        phase_of[aid] = phase_lost(sides.get(aid), aid in succ, str((per_raw.get(aid) or {}).get("phase_lost") or ""))
    not_op_raw = {aid_of(x.get("chat")): x for x in raw.get("not_operator") or [] if isinstance(x, dict)}
    not_operator = []
    for aid in sorted(client_fail, key=lambda a: list(rows_by_id).index(a)):
        x = not_op_raw.get(aid) or {}
        quotes = [q for q in (str(v).strip().strip("«»\"") for v in (x.get("quotes") or [])[:3]) if quote_ok(q, aid)]
        not_operator.append({"chat": aid, "why": str(x.get("why") or (per_raw.get(aid) or {}).get("reason") or "").strip(),
                             "quotes": quotes})
    phases_raw = raw.get("phases") if isinstance(raw.get("phases"), dict) else {}
    phases = [{"key": k, "title": t, "lost": sum(1 for a in fail if phase_of[a] == k),
               "client": sum(1 for a in client_fail if phase_of[a] == k), "reason": str(phases_raw.get(k) or "").strip()}
              for k, t in PHASES]
    per_chat = [{"chat": aid, "outcome": rows_by_id[aid]["e"]["label"], "phase": phase_of[aid],
                 "reason": str((per_raw.get(aid) or {}).get("reason") or "—").strip(),
                 "blame": blame.get(aid, "")} for aid in rows_by_id if aid in succ | fail]
    adv = raw.get("advice") if isinstance(raw.get("advice"), dict) else {}
    strs = lambda xs: [str(x).strip() for x in (xs or [])[:5] if str(x or "").strip()]
    return {
        "summary": str(raw.get("summary") or "").strip(),
        "counts": {"success": len(succ), "fail": len(fail), "client": len(client_fail)},
        "helps": points("helps", succ), "hurts": points("hurts", op_fail),
        "phases": phases, "not_operator": not_operator, "per_chat": per_chat,
        "advice": {"do": strs(adv.get("do")), "dont": strs(adv.get("dont"))},
        "chats": {str(aid): {"client": sides[aid]["client"], "operator": sides[aid]["operator"],
                             "outcome": rows_by_id[aid]["e"]["label"]} for aid in rows_by_id if aid in sides},
    }


# ── Запуск ───────────────────────────────────────────────────────────────────

@llm_purpose("outcome_set")
def analyze_set(rows: List[dict], sides: dict) -> dict:
    inc = [r for r in included(rows) if r["id"] in sides]
    labels = {f"П{i}": r["id"] for i, r in enumerate(inc, 1)}
    user = "Разбери набор переписок продажника.\n\n" + "\n".join(
        _block(lbl, rows_by_id_r, sides[aid]) for lbl, aid in labels.items()
        for rows_by_id_r in [next(r for r in inc if r["id"] == aid)])
    raw = _strip_leaks(_call_claude_structured(system_set(), user, SET_TOOL, max_tokens=16000, model=set_model()))
    result = clean_result(raw if isinstance(raw, dict) else {}, labels, {r["id"]: r for r in inc}, sides)
    if not result["summary"] and not result["per_chat"]:
        raise LLMCallError(errors.AI_BAD_ANSWER)
    return result


def run_report(report_id: int, set_id: int) -> None:
    """Фоновая задача: разобрать набор и сохранить. Строка разбора уже занята (claim_set_report)."""
    try:
        rows = set_rows(set_id)
        sides = _sides(rows)
        problem = run_problem(rows, sides)
        if problem:
            fail_set_report(report_id, problem)
            return
        with llm_context(stage=2):
            result = analyze_set(rows, sides)
        save_set_report(report_id, result, set_model(), src_key(rows, sides))
    except (LLMConfigError, LLMCallError) as e:
        fail_set_report(report_id, str(e))
    except Exception:
        logger.exception("outcome set %s report failed", set_id)
        fail_set_report(report_id, errors.SET_RUN_FAILED)


def start_report(user: dict, s: dict) -> Optional[int]:
    """Запустить разбор (владелец или главный админ). → id строки разбора; None — уже идёт или нельзя."""
    if not can_view(user, s) or run_problem(set_rows(s["id"])):
        return None
    rid = claim_set_report(s["id"], user.get("id"))
    if rid:
        jobs.start(f"outcome-set-{s['id']}-{rid}", run_report, rid, s["id"])   # ключ уникален: захват не теряется
    return rid


def fill_report_ctx(ctx: dict, user: dict) -> None:
    """Для страницы набора: последний готовый разбор, последняя попытка, история, «устарел», почему нельзя."""
    sid = ctx["s"]["id"]
    reps = get_set_reports(sid)
    done = [r for r in reps if r["status"] == "done"]
    ctx["report"] = done[0] if done else None
    ctx["attempt"] = reps[0] if reps and reps[0]["status"] != "done" else None
    ctx["history"] = done[1:]
    rows = ctx["rows"]
    sides = _sides(rows)
    ctx["run_problem"] = run_problem(rows, sides)
    ctx["stale"] = bool(done) and done[0].get("src_key") != src_key(rows, sides)
    ctx["report_ready"] = True   # шаблон показывает блок разбора только при новом коде (шаблоны живые до рестарта)
```
  Заменить заглушку `fill_report_ctx` из Task 10 на эту функцию. `_sides` грузит тексты всех переписок набора
  (≤ 20) — для страницы это допустимо.
  Упростить `analyze_set` при реализации (генератор с `next` — некрасиво): `by_id = {r["id"]: r for r in inc}` и
  `"\n".join(_block(lbl, by_id[aid], sides[aid]) for lbl, aid in labels.items())`.
- [ ] **Step 4:** прогон `tests/test_outcome_sets.py` → PASS.

### Task 15: Запуск разбора со страницы, показ результата и истории

**Files:** Modify `app/routers/outcome_sets.py`; Create `templates/_set_report.html`; Modify `templates/outcome_set.html` (последним); Test `tests/test_outcome_sets.py`

Маршруты: `POST /compare/sets/{sid}/run` → `/compare/sets/{sid}`; `GET /compare/sets/{sid}/status` → `{"status": "running"|"done"|"error"|"none"}` (последняя попытка) для опроса.

- [ ] **Step 1: тест**

```python
def test_run_from_page_and_show(full_set, owner, monkeypatch):
    fake_ai_sets(monkeypatch, AI_SET)
    c, sid = owner["client"], full_set["sid"]
    page = c.get(f"/compare/sets/{sid}").text
    assert f"/compare/sets/{sid}/run" in page and "Разобрать набор" in page
    r = c.post(f"/compare/sets/{sid}/run", data={"csrf_token": extract_csrf(page)}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get(f"/compare/sets/{sid}").text
    for t in ("Успешные начинаются с личной истории", "Что помогает продать", "Личная история перед предложением",
              "встречается в 2 из 2", "На какой фазе теряем", "Спорит вместо разбора сомнения",
              "Неудачи не по вине оператора", "Считает всё разводом", "По каждой переписке",
              "Советы операторам", "Начинать с личной истории"):
        assert t in page, t
    assert c.get(f"/compare/sets/{sid}/status").json() == {"status": "done"}
    # Набор поменялся — пометка и «Пересоздать»
    set_outcome_user(full_set["ids"]["s2"], {"outcome": "bought", "reason_code": "goal_need", "reason": ""}, owner["uid"])
    page = c.get(f"/compare/sets/{sid}").text
    assert "Набор изменился после разбора" in page and "Пересоздать" in page


def test_run_blocked_and_errors(full_set, owner, monkeypatch):
    from app.services.llm_analysis import LLMCallError
    c, sid = owner["client"], full_set["sid"]
    fake_ai_sets(monkeypatch, LLMCallError("ИИ не ответил"))
    c.post(f"/compare/sets/{sid}/run", data={"csrf_token": extract_csrf(c.get(f"/compare/sets/{sid}").text)})
    page = c.get(f"/compare/sets/{sid}").text
    assert "ИИ не ответил" in page
    set_outcome_user(full_set["ids"]["s1"], {"outcome": "unclear", "reason_code": "", "reason": ""}, owner["uid"])
    page = c.get(f"/compare/sets/{sid}").text
    assert "Для разбора нужно хотя бы 4" in page and f"/compare/sets/{sid}/run" not in page
```
- [ ] **Step 2:** прогон → FAIL.
- [ ] **Step 3: роутер**

```python
@router.post("/compare/sets/{sid}/run")
async def set_run(request: Request, sid: int):
    user, s, resp = _load(request, sid)
    if resp:
        return resp
    S.start_report(user, s)      # нельзя или уже идёт — страница покажет почему
    return RedirectResponse(url=f"/compare/sets/{sid}", status_code=303)


@router.get("/compare/sets/{sid}/status")
async def set_status(request: Request, sid: int):
    user, s, resp = _load(request, sid)
    if resp:
        return JSONResponse({"error": errors.SET_NOT_FOUND}, status_code=404) if user else resp
    reps = get_set_reports(sid, limit=1)
    return JSONResponse({"status": reps[0]["status"] if reps else "none"})
```
  (импорт `get_set_reports` из `app.db`.) Нет ключа ИИ — `start_report` не проверяет; добавить в `set_run` проверку как в
  `compare_run`: `try: _api_key() except LLMConfigError: return RedirectResponse(…?notice=no_key)` и уведомление в шаблоне
  «Разбор не запущен. ИИ не подключён: не задан ключ доступа. Сообщите администратору.»
- [ ] **Step 4: `templates/_set_report.html`** — контекст: `report`, `attempt`, `history`, `stale`, `run_problem`, `s`, `can_run` (= `true` для того, кто видит набор), `budget_note`, `csrf_token`.
  1. Полоса запуска (`.cmp-card`):
     - `attempt.status == 'running'` → блок «ИИ разбирает набор… Обычно это 1–3 минуты, страницу можно закрыть.» со спиннером и опросом `/status` раз в 5 с → `location.reload()` при смене статуса.
     - `attempt.status == 'error'` → «Разобрать не получилось: {{ attempt.error }}» (если есть `report` — «Обновить разбор не получилось…»).
     - нет `report` → `run_problem` словами (если есть) или кнопка «Разобрать набор» (форма `POST …/run`, `data-confirm-text="ИИ прочитает все переписки набора и найдёт общее. Это платный запрос — примерно 0,6–1,2 $ за 10 переписок.{{ budget_note }}"`).
     - есть `report` и `stale` → `<div class="cmp-note">Набор изменился после разбора — выводы могут не совпадать с ним.</div>` и кнопка «Пересоздать» (та же форма; скрыта, если `run_problem`, тогда показать причину).
     - есть `report` и не `stale` → дата разбора и ссылка-кнопка «Пересоздать».
  2. Результат `report.result` (`R`), ссылка на переписку — `/analysis/{{ aid }}`, имя — `R.chats[aid|string].client`:
     - «Вывод ИИ»: `R.summary` (стиль `.cmp-verdict`), счётчики «Успешных {{ R.counts.success }} · Неуспешных {{ R.counts.fail }}, из них не по вине оператора {{ R.counts.client }}».
     - Две колонки (сетка как `.cmp-main`): «Что помогает продать» (`R.helps`) / «Что мешает» (`R.hurts`); пункт: текст, «встречается в {{ p.chats|length }} из {{ p.of }}», имена ссылками, цитата `.cmp-quote`. Пусто — «Общих приёмов не нашлось» / «Повторяющихся ошибок оператора не нашлось».
     - «На какой фазе теряем»: три ячейки Ф2 → Ф3 → Ф4: заголовок, крупное число `p.lost`, «из них по вине собеседника: {{ p.client }}» (если > 0), `p.reason`.
     - «Неудачи не по вине оператора» (если `R.not_operator`): имя-ссылка, `why`, цитаты.
     - «По каждой переписке»: таблица — собеседник, оператор, исход, фаза («—» для `none`, «не определить» для `unknown`, иначе подпись из `PHASES`), причина, ответственность (`operator` → «оператор», `client` → «собеседник», `both` → «оба», пусто → «—»).
     - «Советы операторам»: две колонки «Делать» / «Не делать».
  3. «История разборов» (`<details>`, если `history`): дата, кто запускал (`by_name`), ссылка `?report=<id>` — открыть прошлый
     разбор (в роутере `set_page`: если `report` в query — показать этот разбор вместо последнего, `stale` не считать).
  В роутер `set_page` добавить: `rid = _qint(request.query_params.get("report"))`; после `fill_report_ctx` —
  если `rid` и есть такой готовый разбор — `ctx["report"], ctx["stale"], ctx["viewing_old"] = that, False, True`
  (в шаблоне при `viewing_old` — плашка «Это прошлый разбор от DD.MM.YYYY · Открыть последний»).
- [ ] **Step 5:** `outcome_set.html`: после состава — `{% if report_ready %}{% include "_set_report.html" %}{% endif %}`.
  Это безопасно править до рестарта: старый код `report_ready` не кладёт, блок не показывается. Внутри
  `_set_report.html` все обращения к попытке — через `{% if attempt and attempt.status == '…' %}`.
- [ ] **Step 6:** полный прогон `tests/` → PASS.
- [ ] **Step 7: выкатка части D**: копия сайта — набор из 4–5 переписок с ручными исходами и **подставленным** результатом
  (вставить строку в `outcome_set_reports` копии БД с `result_json` из `clean_result(AI_SET, …)`), скриншоты 1280/1440;
  ревьюер; бэкап; рестарт; проверка страниц = 200. Платный разбор не запускать.

---

## Самопроверка плана по спецификации

- Меню (§1) — Task 1. Вкладки (§2) — Task 7. Список/страница набора, переименование, удаление (§2) — Tasks 10, 12.
- Исходы: 4 значения, причины-коды, ИИ + ручная правка, «как определил ИИ», «пока не ясно» без причины — Tasks 3–4, 6–7.
- Автоопределение после загрузки и после обновления текста, «Определить для всех» у главного админа, «Определить заново» — Tasks 5–7.
- Состояние в БД и захват (два воркера) — Task 3; отметка текста берётся при захвате — Task 3/4.
- База причин, фильтры, счётчики, видимость — Tasks 6–7.
- Наборы: 20 максимум, доступ, админ без правки состава, чистка при удалении — Tasks 8–10.
- Загрузка в набор со всеми правилами (дубликаты, лимит, `to_set`+`add_to`, роль) — Task 11.
- Разбор: Opus (`ANTHROPIC_SET_MODEL`), метки П1…, порог запуска, объём, единые правила вины и фаз, сверка цитат,
  helps/hurts только своих групп, отпечаток с причинами, история только `done`, последняя попытка — Tasks 13–15.
- Учёт расходов `outcome`/`outcome_set` — Task 2.
