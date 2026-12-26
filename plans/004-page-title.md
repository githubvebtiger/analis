# 004 — Заголовок страницы как компонент; убрать «сжатый» трекинг

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` — классы `.page-title`, `.page-lede`; правка `.kpi-number`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **US-004** (judgement) · детектор **C-6** (crushed letter-spacing, 31 срабатывание, unbound — детекторная находка, не канон-проход) · источник UNSLOP.

## Проблема

Заголовок страницы собран вручную в 11 файлах, и каждый раз чуть по-разному:

```
statistics.html:7      font-display text-4xl font-semibold tracking-tighter
admin.html:9           font-display text-3xl sm:text-4xl font-semibold tracking-tighter
_admin_operator.html:70 font-display text-3xl sm:text-4xl font-semibold tracking-tighter
analyses.html:8, my_cabinet.html:9, settings.html:5, admin_operators.html:7,
admin_scripts.html:7, methodology.html:7   font-display text-4xl … font-semibold tracking-tighter
upload.html:8          font-display text-4xl sm:text-5xl tracking-tighter font-semibold mb-3
```

`tracking-tighter` = −0.05em на кириллице 36–48px слепляет буквы; `font-semibold` перебивает `font-weight: 700` из `.font-display` (`base.html:37-41`). Подзаголовок под h1 — пять вариантов (`text-slate-700`, `text-sm text-slate-700`, `text-slate-600 mt-1`, `text-slate-700 mt-1`, `text-slate-600 mb-8`).

Тот же `tracking-tighter` стоит на всех KPI-числах (`_admin_overview.html:7,12,16,20,24,28`, `_admin_operator.html:79,83,87,91`, `_overall_stats.html:9,13,17,21`, `statistics.html:18,24,30,34`, `my_cabinet.html:32,41`) плюс `.kpi-number { letter-spacing: -0.04em }` (`base.html:144-147`).

В репозитории уже есть эталон — заголовок отчёта `dashboard.html:87`:
`.rp-title h1 { margin: 0; font-size: 36px; font-weight: 700; letter-spacing: -0.01em; line-height: 1.1; }` и `.rp-sub { margin-top: 6px; font-size: 15px; color: var(--muted); }`.

## Цель

В `<style>` `base.html` (после `.font-display {…}`):

```css
.page-title { margin: 0; font-family: 'Golos Text', system-ui, sans-serif; font-size: 2.25rem; font-weight: 700; letter-spacing: -0.01em; line-height: 1.1; color: var(--ink); }
.page-lede  { margin-top: 6px; font-size: 15px; color: var(--muted); }
```

## Шаги

1. Добавьте два правила из «Цели» в `templates/base.html` сразу после блока `.font-display { … }`.
2. В `templates/base.html` в `.kpi-number { font-variant-numeric: tabular-nums; letter-spacing: -0.04em; }` удалите только `letter-spacing: -0.04em;` (`tabular-nums` — план 019).
3. Замените атрибут `class` у каждого h1 из списка выше на `class="page-title"`. Исключение — `settings.html:5`: `class="page-title mb-2"`; `upload.html:8`: `class="page-title mb-3"`. Текст и Jinja внутри h1 не трогать.
4. Подзаголовок сразу под h1 — замените его `class` на `class="page-lede"` в: `statistics.html:8`, `analyses.html:9`, `my_cabinet.html:10`, `admin.html:10`, `admin_operators.html:8`, `admin_scripts.html:8`, `methodology.html:8`, `_admin_operator.html:71`; в `settings.html:6` — `class="page-lede mb-8"`. `upload.html:9` не трогать (план 013).
5. Удалите токен ` tracking-tighter` во всех оставшихся местах:
   `sed -i 's/ tracking-tighter//g' templates/_admin_overview.html templates/_admin_operator.html templates/_overall_stats.html templates/statistics.html templates/my_cabinet.html`
6. `grep -rn "tracking-tighter" templates` должен вернуть пусто.

## Границы

Не трогать заголовки входа/установки (`login.html:15`, `setup.html:15` — `tracking-tight`, другой контекст), заголовок отчёта, h2 разделов, размеры KPI-чисел.

## Проверка

- В DevTools на `/statistics`, `/analyses`, `/my`, `/admin`, `/admin/operator/<id>`, `/admin/operators`, `/admin/scripts`, `/methodology`, `/settings`, `/upload`: у h1 `font-size: 36px`, `font-weight: 700`, `letter-spacing: -0.36px`; подзаголовок 15px цвета `rgb(91, 96, 107)` с отступом 6px. Сравнить с шапкой отчёта `/analysis/<id>` — одинаково.
- На `/upload` h1 стал 36px вместо 48px на широком экране — ожидаемо.
- KPI-числа на `/admin` и `/statistics` больше не слипаются (letter-spacing `normal`).
