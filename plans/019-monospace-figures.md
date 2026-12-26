# 019 — Моноширинный шрифт и табличные цифры

## ⛔ REQUIRES-APPROVAL — решение владельца до шага 1

Канон (hard): моноширинный — только для кода (KR-19); в обычном тексте — обычные цифры шрифта, без `tabular-nums`/`tnum` (TY-1). Сейчас:

- `base.html:43-47` — `.font-mono { font-family: 'IBM Plex Mono' … !important; font-feature-settings: "tnum"; }` с комментарием «Цифры и файлы — моноширинный IBM Plex Mono». Применяется к числам и именам файлов в 21 месте: `statistics.html:60-64, 90-93, 121`; `_admin_overview.html:80, 89, 90`; `_admin_operator.html:8, 12, 26, 57`; `admin.html:31, 49, 50`; `login.html:22` (демо-логин и пароль).
- `tabular-nums`/`tnum`: `base.html:145` `.kpi-number`; `dashboard.html:84` (`.rp .num, .rp-kpi-num, .rp-funnel-num, .rp-scorebox-num, .rp-crit-score, .rp-table .n`), `dashboard.html:363` (`.rp-medbar .v`), `dashboard.html:365` (`.rp-mini table`).

Комментарий в `base.html` фиксирует решение, но его автор неизвестен (может быть предложением агента, а не решением владельца) — поэтому план не выполняется без ответа.

**Решение:**
- **Вариант A — строго по канону.** Убрать моноширинный у чисел и имён файлов везде, убрать `tnum`/`tabular-nums` везде. Плюс: один шрифт, нет «технического» вида. Минус: в колонках таблиц цифры перестанут стоять ровно по разрядам.
- **Вариант B — компромисс.** Убрать моноширинный везде (кроме кода в методичке), оставить `tabular-nums` **только** в числовых колонках таблиц (`.rp-table .n`, `.rp-mini table`, `.rp-medbar .v` и новый класс `.num-col` для правых колонок `/statistics` и `/admin`). Плюс: ровные колонки. Минус: частичное отступление от TY-1, которое надо записать как решение владельца.
- **Вариант C — оставить как есть** и записать решение в `README.md` проекта (тогда аудит это больше не поднимает).

Демо-пароль на входе (`login.html:22`) — единственное место, где моноширинный оправдан как «строка для копирования» (KR-19 допускает команды для копирования). Предлагается сохранить в A и B.

`TOUCHES-DS`: `.font-mono` в `templates/base.html`; числовые классы отчёта в `templates/dashboard.html`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **KR-19** (hard), **TY-1** (hard), **US-001** · judgement · источник UNSLOP.

## Вариант A — шаги

1. `sed -i 's/ font-mono//g' templates/statistics.html templates/_admin_overview.html templates/_admin_operator.html templates/admin.html` (у `login.html` не трогать).
2. `base.html`: в `.font-mono { … }` удалите `font-feature-settings: "tnum";`; комментарий → `/* Моноширинный — только код и строки для копирования */`. В `.kpi-number` удалите `font-variant-numeric: tabular-nums;` (если класс ещё существует после плана 018).
3. `dashboard.html`: удалите строку 84 целиком (`.rp .num, … { font-variant-numeric: tabular-nums; }`), в строках 363 и 365 удалите `font-variant-numeric: tabular-nums;`.

## Вариант B — шаги

1. Как A-1 и A-2.
2. `base.html`: добавьте `.num-col { font-variant-numeric: tabular-nums; }`. В `statistics.html` добавьте `num-col` к `td` с `text-right` (строки 61-64, 91-93, 119-121); в `_admin_overview.html` — к `td` строк 88-90.
3. `dashboard.html:84`: оставьте только `.rp-table .n { font-variant-numeric: tabular-nums; }` (удалите остальные селекторы списка). Строки 363 и 365 не трогать.

## Границы

`methodology.html` (`code`, `pre`) не трогать. Шрифт IBM Plex Mono из `@import` не удалять (нужен коду и `login.html`).

## Проверка

- A: `grep -rn "font-mono\|tabular-nums\|tnum" templates` → только `base.html` (определение `.font-mono`) и `login.html:22`. B: плюс `.num-col` и `.rp-table .n`.
- `/statistics`, `/admin`, `/admin/operator/<id>`: числа и имена файлов набраны Golos Text. Сравнить скриншоты таблиц до/после — в B правые колонки ровные.
