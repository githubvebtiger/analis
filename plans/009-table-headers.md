# 009 — Один стиль заголовков таблиц через `.data-table`

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` — правило `.data-table th`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **US-004** (hard) · judgement · источник UNSLOP.

## Проблема

В DS есть `.data-table th` (`base.html:93-99`: `uppercase`, `letter-spacing: 0.05em`, `#475569`, 0.75rem), но он подключён только в `analyses.html:39` и `my_cabinet.html:66`. Остальные таблицы задают заголовок классами на каждом `th`, и получается три разных вида:
- `/analyses`, `/my`: КАПС + `tracking-widest` (0.1em, перебивает 0.05em из DS);
- `/statistics` (`statistics.html:48-53, 79-83, 109-112`): обычный регистр, но `tracking-widest` — разрядка строчных букв;
- `/admin` лидерборд (`_admin_overview.html:66-73`): в одной строке у «#» и «Оператор» `tracking-widest`, у остальных шести — нет;
- `/admin/operators` (`admin_operators.html:73-78`): без разрядки.

Эталон в репозитории — заголовок таблицы отчёта `dashboard.html:238` `.rp-th { font-size: 13px; font-weight: 600; color: var(--muted); … }` (обычный регистр, без разрядки).

## Цель

```css
.data-table th { font-size: 13px; font-weight: 600; color: var(--muted); text-transform: none; letter-spacing: normal; }
```
и класс `data-table` на всех таблицах списков.

## Шаги

1. `base.html`: правило `.data-table th { font-weight: 600; color: #475569; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; }` замените на правило из «Цели».
2. Добавьте `data-table` в `class` у `<table class="w-full text-sm">` в: `statistics.html` (3 таблицы, строки 45, 76, 106), `_admin_overview.html:63`, `admin_operators.html:70`.
3. Уберите классы оформления с `th` (выравнивание `text-left/text-center/text-right` и отступы `px-*/py-*/p-4` оставить):
   ```
   sed -i -e 's/ font-semibold text-xs text-slate-600 tracking-widest//g' \
          -e 's/ text-xs font-semibold text-slate-600 tracking-widest//g' \
          -e 's/ text-xs font-semibold text-slate-600//g' \
       templates/statistics.html templates/_admin_overview.html templates/admin_operators.html templates/analyses.html templates/my_cabinet.html
   ```
4. Проверьте `grep -n "<th" templates/statistics.html templates/_admin_overview.html templates/admin_operators.html templates/analyses.html templates/my_cabinet.html` — в `class` у `th` остались только выравнивание и отступы.

## Границы

Не трогать таблицы отчёта (`.rp-table`, `.rp-mini`, `.rp-hist-table`), `.ai-report table`, `.methodology-doc table`. Не менять фон шапки (`bg-slate-50`) — это план 017.

## Проверка

- На `/analyses`, `/my`, `/statistics`, `/admin`, `/admin/operators` заголовки колонок: 13px, полужирные, серые `rgb(91,96,107)`, обычный регистр, без разрядки — как «Собеседник / Время ответа» в таблице отчёта.
- `grep -rn "tracking-widest" templates/statistics.html templates/_admin_overview.html templates/admin_operators.html templates/analyses.html templates/my_cabinet.html` → остаются только подписи вне таблиц (`_overall_stats.html`, `admin.html:30`, `_admin_overview.html:109` — вне этого плана).
