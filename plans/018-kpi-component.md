# 018 — Один компонент KPI вместо пяти вариантов

## ⛔ REQUIRES-APPROVAL — решение владельца до шага 1

KPI собраны пятью способами:

| Где | Вид |
|---|---|
| `statistics.html:15-36` | 4 карточки `bg-white border rounded-3xl p-5`, подпись над числом `text-xs`, число `text-4xl font-semibold` |
| `my_cabinet.html:27-46` | 2 карточки `rounded-3xl p-5` + класс `kpi-number` + иконка в плитке `.stat-icon` |
| `_admin_overview.html:4-30` | 6 карточек `rounded-2xl p-4`, число `text-3xl` |
| `_admin_operator.html:76-97` | 5 карточек `rounded-2xl p-4`, число `text-3xl` |
| `_overall_stats.html:4-25` | одна карточка, внутри 4 числа `text-2xl` без рамок |
| эталон в отчёте `dashboard.html:153-159`, `_ai_report.html:22-31` | без карточки: `.rp-kpi { border-top: 2px solid var(--ink); padding-top: 10px }`, число 40px/700, подпись **под** числом 14px |

Каждое число в своей рамке — DEC-3 («карточка только для реального объекта»); `.stat-icon` (`base.html:198-202`, цвета Tailwind `#eff6ff/#2563eb`, не `--primary`) — DEC-1: убери — ничего не потеряется. Иконка удаляется **в обоих вариантах**.

**Решение:**
- **Вариант A — как в отчёте.** Числа без карточек, тонкая линия сверху, подпись под числом. Плюс: один язык с отчётом, меньше рамок. Минус: страницы списков заметно меняют вид.
- **Вариант B — оставить карточки, но одну.** Класс `.kpi-card` (белый фон, `1px var(--line)`, радиус по решению 2 плана 017, подпись над числом). Плюс: привычный вид. Минус: остаётся «каждое число в рамке».

`TOUCHES-DS`: `templates/base.html` — новые `.kpi-row`, `.kpi`, `.kpi-num`, `.kpi-label` (A) или `.kpi-card` (B); удаление `.stat-icon`, `.kpi-number`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-3** (hard), **DEC-1** (hard), **US-004** (hard) · judgement · источник UNSLOP.
**Зависимости:** после плана 012 (там убран `.metric-card`) и 004 (убран `tracking-tighter`).

## Вариант A — шаги

1. В `base.html` добавьте:
   ```css
   .kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 20px 24px; }
   .kpi { border-top: 2px solid var(--ink); padding-top: 10px; }
   .kpi-num { font-size: 32px; font-weight: 700; line-height: 1.05; color: var(--ink); }
   .kpi-num span { font-size: 18px; font-weight: 500; color: var(--muted); }
   .kpi-label { margin-top: 6px; font-size: 14px; line-height: 1.35; color: #4A4F59; }
   .kpi-note { margin-top: 2px; font-size: 12px; color: var(--muted); }
   ```
   и удалите `.stat-icon {…}` и `.kpi-number {…}`.
2. Разметка одного KPI везде:
   ```html
   <div class="kpi">
       <div class="kpi-num">ЧИСЛО<span> / ДОП</span></div>
       <div class="kpi-label">ПОДПИСЬ</div>
   </div>
   ```
   где «ЧИСЛО», «ДОП», «ПОДПИСЬ» — ровно те же Jinja-выражения и тексты, что сейчас. Блок `<span class="… text-slate-500">…</span>` после числа становится `<span>…</span>`. Подпись «активных / всего» (`_admin_overview.html:8`) → `<div class="kpi-note">активных / всего</div>`. Для «Ср. AI-балл» сохранить условный класс `text-indigo-600` на `kpi-num`; для «Средний AI» (`_admin_operator.html:95`) вместо числа — `{{ fmt.ai_badge(op_kpis.ai_avg, big=true) }}` внутри `kpi-num`.
3. Обёртку сетки (`<div class="grid grid-cols-… gap-… mb-8">`) замените на `<div class="kpi-row mb-8">` в `statistics.html:15`, `my_cabinet.html:27` (`mb-9`), `_admin_overview.html:4`, `_admin_operator.html:76`.
4. `_overall_stats.html`: внешний `<div class="bg-white border border-slate-200 rounded-3xl p-5 mb-6">` → `<section class="mb-8">`; подпись `<div class="text-xs uppercase tracking-widest text-slate-600 mb-3">Общая статистика…</div>` → `<h2 class="font-semibold text-xl mb-3">Общая статистика{% if stats_scope %} {{ stats_scope }}{% endif %}</h2>`; сетку `grid grid-cols-2 md:grid-cols-4 gap-6` → `kpi-row`; каждый KPI — по шаблону шага 2; сноска `stats_note` → `<div class="kpi-note mt-3">`.
5. `my_cabinet.html`: в карточках удалите `<span class="stat-icon">…</span>` и обёртку `flex items-start justify-between`.

## Вариант B — шаги

1. В `base.html` добавьте `.kpi-card { background: #fff; border: 1px solid var(--line); border-radius: 1rem; padding: 1rem 1.25rem; }`, `.kpi-card .kpi-label { font-size: 12px; color: var(--muted); }`, `.kpi-card .kpi-num { margin-top: 4px; font-size: 30px; font-weight: 700; line-height: 1.1; color: var(--ink); }`, `.kpi-card .kpi-num span { font-size: 16px; font-weight: 400; color: var(--muted); }`; удалите `.stat-icon` и `.kpi-number`.
2. Каждую KPI-карточку в четырёх файлах замените на
   `<div class="kpi-card"><div class="kpi-label">ПОДПИСЬ</div><div class="kpi-num">ЧИСЛО<span> / ДОП</span></div></div>` (подстановка как в A-2).
3. Сетки оставить; `gap-3` и `gap-4` → `gap-4` везде.
4. `_overall_stats.html` — внешняя карточка → `kpi-card`, числа внутри — как `kpi-num` без отдельных карточек.
5. `my_cabinet.html` — удалить `stat-icon` как в A-5.

## Границы

Значения, Jinja-условия, порядок KPI не менять. Не трогать KPI отчёта (`.rp-kpi`).

## Проверка

- `grep -rn "stat-icon\|kpi-number\|text-3xl font-semibold\|text-4xl font-semibold" templates` → пусто.
- `/statistics`, `/my`, `/analyses` (блок общей статистики), `/admin`, `/admin/operator/<id>` — KPI одного вида; числа те же, что до изменения (сверить скриншоты).
- Ширина 1280 и 1024px: числа «48 213 / 51 002» не переносятся по строкам; если переносятся — сообщить.
