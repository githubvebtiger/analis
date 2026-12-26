# 017 — Один визуальный язык: палитра и радиусы из токенов DS

## ⛔ REQUIRES-APPROVAL — решение владельца до шага 1

В проекте два визуальных языка:

| | Отчёт (`dashboard.html`, `_ai_*.html`, «макет A+») | Остальные страницы (списки, админка, загрузка, вход) |
|---|---|---|
| Нейтральные | тёплые токены `--ink #17191E`, `--muted #5B606B`, `--line #E4E2DC`, `--bg #F5F4F0`, подложки `#F7F6F2/#EFEDE7` | Tailwind `slate-*` (холодные, `#f8fafc…#0f172a`) + местами `stone-50` (`dashboard.html:431`) |
| Акцент | `--primary #2747C9` | `blue-600 #2563eb`, `blue-700`, `indigo-500/600` (AI-балл), `violet` в графике |
| Радиусы карточек | 16px (`.rp-card`), 12px (вложенные) | `rounded-3xl` 24px, `rounded-2xl` 16px; токены `--radius 1.15rem`, `--radius-lg 1.6rem` не используются (кроме `login.html:13` литералом) |

Детектор нашёл **319** классов палитры Tailwind (B-2) в 17 файлах; шапка сайта уже на токене (`base.html:238` `border-bottom: 1px solid var(--line)`), а карточки под ней — на `border-slate-200`. Это главный признак «собрано из разных генераций».

**Решение 1 — откуда берутся цвета.** Оба варианта начинают с одного и того же шага 0.
- **Вариант A — переопределить шкалы Tailwind.** В `tailwind.config` задать `slate` тёплыми значениями из токенов, `blue` — шкалой от `--primary`. Плюс: 1 файл, все 319 мест меняются сразу, разметка не трогается. Минус: имена классов врут (`slate` ≠ slate), `indigo/stone/emerald/violet` надо добить руками; будущий агент будет путаться.
- **Вариант B — семантические цвета.** В `tailwind.config` добавить `ink`, `muted`, `line`, `primary`, `surface`, `canvas` из CSS-переменных и перевести шаблоны (`text-slate-600` → `text-muted`, `border-slate-200` → `border-line`, `bg-blue-600` → `bg-primary`…). Плюс: честные имена, один язык с отчётом. Минус: большой дифф (~320 замен в 17 файлах), выполнять по файлу с проверкой каждой страницы.

Рекомендация аудитора: **B**, выполнять страницами; A — если нужен быстрый результат сейчас, с переходом на B позже.

**Решение 2 — радиус карточек списков.** (a) привести к отчёту: 16px карточки / 12px вложенные; удалить неиспользуемые `--radius`, `--radius-lg`; (b) оставить 24px и сделать его токеном (`--radius-lg: 1.5rem`), отчёт не трогать.

`TOUCHES-DS`: `templates/base.html` — `tailwind.config`, `:root`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **US-004** (hard), **DEC-9** (цвет графиков — декоративный) · детектор B-2 (×319), E-5 (×30) — unbound · judgement · источник UNSLOP.

## Шаг 0 (оба варианта) — конфиг Tailwind должен применяться до отрисовки

Сейчас `tailwind.config = {…}` присваивается внутри `DOMContentLoaded` (`base.html:443-455`), т.е. после первой генерации стилей. Перенести:

1. Удалите блок `// Tailwind script` + `if (typeof tailwind !== 'undefined') { tailwind.config = {…}; }` из `DOMContentLoaded`.
2. Сразу после `<script src="/static/vendor/tailwind.js"></script>` (`base.html:9`) вставьте:
   ```html
   <script>
   tailwind.config = { theme: { extend: {
       fontFamily: { display: ['Golos Text','system-ui','sans-serif'], sans: ['Golos Text','system-ui','sans-serif'], mono: ['IBM Plex Mono','ui-monospace','monospace'] },
       colors: { /* см. вариант A или B */ }
   } } };
   </script>
   ```

## Вариант A — шаги

1. В `colors` (шаг 0) задайте:
   ```js
   slate: { 50:'#FAF9F6', 100:'#EFEDE7', 200:'#E4E2DC', 300:'#D9D6CE', 400:'#C9C5BB', 500:'#696D76', 600:'#5B606B', 700:'#4A4F59', 800:'#33373F', 900:'#17191E' },
   blue:  { 50:'#EEF1FC', 100:'#E6EBFB', 200:'#C9D3F5', 300:'#A9B8EE', 400:'#6F86DD', 500:'#3D5AD1', 600:'#2747C9', 700:'#1A3399', 800:'#142875' },
   indigo:{ 500:'#2747C9', 600:'#2747C9' },
   ```
   (`#696D76` на белом 5.19:1, на `--bg` 4.71:1 — не хуже нынешнего `slate-500` 4.76:1.)
2. `dashboard.html:431-432`: `hover:bg-stone-50` → `hover:bg-slate-50`.
3. `admin.html:109-111` (графики): цвета `'rgba(37, 99, 235, 0.85)'`, `'rgba(16, 185, 129, 0.85)'`, `'rgba(139, 92, 246, 0.85)'` → все три `'#2747C9'` (одна сущность — операторы; разный цвет ничего не кодирует); `grid: { color: '#f1f5f9' }` / `'#f8fafc'` → `'#ECEAE4'` / `'#F0EEE9'`.

## Вариант B — шаги

1. В `colors` (шаг 0) задайте:
   ```js
   ink: 'var(--ink)', muted: 'var(--muted)', line: 'var(--line)', 'line-strong': 'var(--line-strong)',
   primary: { DEFAULT: 'var(--primary)', 700: 'var(--primary-700)', soft: '#EEF1FC' },
   canvas: 'var(--bg)', surface: 'var(--surface)', subtle: '#F7F6F2', hover: '#FAF9F6', soft: '#EFEDE7',
   ```
2. По одному файлу в порядке: `base.html`, `_macros.html`, `statistics.html`, `analyses.html`, `my_cabinet.html`, `_overall_stats.html`, `upload.html`, `settings.html`, `methodology.html`, `admin.html`, `_admin_overview.html`, `_admin_operator.html`, `admin_operators.html`, `admin_scripts.html`, `login.html`, `setup.html`, `dashboard.html` — замените по таблице:
   | Было | Стало |
   |---|---|
   | `text-slate-900`, `text-slate-800` | `text-ink` |
   | `text-slate-700` | `text-ink` |
   | `text-slate-600`, `text-slate-500` | `text-muted` |
   | `border-slate-100`, `border-slate-200`, `divide-slate-100` | `border-line`, `divide-line` |
   | `border-slate-300` (у не-полей) | `border-line-strong` |
   | `bg-slate-50` (шапки таблиц, подложки) | `bg-subtle` |
   | `hover:bg-slate-50`, `hover:bg-stone-50` | `hover:bg-hover` |
   | `bg-slate-100`, `hover:bg-slate-100`, `bg-slate-200` (бейдж «скрыт») | `bg-soft`, `hover:bg-soft` |
   | `bg-blue-600`, `text-blue-600`, `text-blue-700`, `hover:text-blue-700`, `text-indigo-500/600` | `bg-primary`, `text-primary`, `text-primary-700`, `hover:text-primary-700`, `text-primary` |
   | `bg-blue-50`, `hover:bg-blue-50`, `bg-blue-100` | `bg-primary-soft` |
   | `text-slate-300` (разделитель «•» в подвале) | `text-line-strong` |
   Цвета статусов (`emerald`, `amber`, `red`, `rose` в `ai_badge`, бейджах) в этом плане не трогать.
3. Графики `admin.html:109-111` — как в варианте A, шаг 3.
4. После каждого файла: открыть его страницы и сравнить с отчётом.

## Решение 2 — шаги

- (a): `sed -i 's/rounded-3xl/rounded-2xl/g'` по `templates/*.html` кроме `dashboard.html`; `login.html:13`, `setup.html:13` `rounded-[1.6rem]` → `rounded-2xl`; удалить `--radius` и `--radius-lg` из `:root`. Затем пересчитать вложенные радиусы (KR-1): панель операторов `admin.html:22` станет 16px при `p-3` → замените `p-3` на `p-2`, а пункты `rounded-xl` → `rounded-lg` (16 − 8 = 8px).
- (b): `--radius-lg: 1.5rem;` в `:root`, `--radius` удалить; `login.html:13`, `setup.html:13` `rounded-[1.6rem]` → `rounded-3xl`.

## Границы

Не менять структуру страниц, тексты, статусные цвета. Не трогать отчётные классы `rp-*` (они уже на токенах). Не удалять `static/vendor/tailwind.js`.

## Проверка

- Шаг 0: в DevTools у `body` и у элемента с `font-mono` шрифты применяются с первой отрисовки (без мигания); в консоли нет ошибок.
- `grep -rhoE "(text|bg|border|divide|ring)-(slate|blue|indigo|stone|violet)-[0-9]+" templates | sort | uniq -c` — вариант A: остаются только `slate/blue`, B: пусто (кроме статусных).
- Пройти все страницы под админом и оператором: `/my`, `/upload`, `/analyses`, `/statistics`, `/methodology`, `/settings`, `/admin`, `/admin/operator/<id>`, `/admin/operators`, `/admin/scripts`, `/login`, отчёт одиночный и групповой обоих этапов. Нейтральные — тёплые, акцент — один синий `#2747C9`, как в отчёте.
- Контраст `text-muted`/`slate-500` на белом ≥ 4.5.
- Не покрыто без браузера: PDF-выдержка (рендерится отдельно в `app/services/export_pdf.py`, вне шаблонов).
