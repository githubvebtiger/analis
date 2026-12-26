# 014 — Минимальный кегль 12px; читаемая подсказка ⓘ; ширина строки вступления

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `.info-pop`, `.info-pop-head`, `.rp-intro-wide p` в `templates/dashboard.html`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-6** (роль приглушённого текста) · детекторы J-5 (×17), B-3 (×30), F-6 (×1) — unbound, judgement · источник UNSLOP.

## Проблема

1. Кегль 9–10px на кириллице:
   - `text-[9px]` — бейдж «скрыт»: `admin.html:46`, `admin_operators.html:86`;
   - `text-[10px]` — подписи «Медиана/Коэфф./AI» `_admin_operator.html:7,11,15`, бейдж «Группа» `_admin_operator.html:42`, «AI 7.2» `admin.html:49`, примечание `admin_operators.html:42`.
2. `text-[11px]` — примечания и даты: `base.html:305` (роль в шапке), `_admin_overview.html:8`, `_admin_operator.html:27,45`, `_overall_stats.html:24`, `admin_operators.html:110`.
3. Подсказка «Как считается» (`dashboard.html:33-36`): основной текст `font-size: 0.78rem` (12.5px) — это многострочное объяснение методики; шапка `.info-pop-head` `0.62rem` (~10px).
4. `dashboard.html:152` `.rp-intro-wide p { max-width: 110ch; }` — строка «Портрет собеседника» до 110 знаков.

## Цель

- Минимум для любого текста — `text-xs` (12px).
- `.info-pop` основной текст 14px, `.info-pop-head` 12px.
- `.rp-intro-wide p { max-width: 75ch; }`.

## Шаги

1. `sed -i 's/text-\[9px\]/text-xs/g; s/text-\[10px\]/text-xs/g; s/text-\[11px\]/text-xs/g' templates/admin.html templates/admin_operators.html templates/_admin_operator.html templates/_admin_overview.html templates/_overall_stats.html templates/base.html`
   (`text-[11px]` в формах входа/настроек уже убран планом 003; если план 003 не выполнен — эти подписи тоже станут 12px, это допустимо.)
2. `dashboard.html`: в `.info-pop { … }` `font-size: 0.78rem;` → `font-size: 0.875rem;`; в `.info-pop-head { … }` `font-size: 0.62rem;` → `font-size: 0.75rem;`.
3. `dashboard.html:152`: `.rp-intro-wide p { max-width: 110ch; }` → `.rp-intro-wide p { max-width: 75ch; }`.
4. `grep -rn "text-\[9px\]\|text-\[10px\]\|text-\[11px\]" templates` → пусто.

## Границы

Не трогать `text-[15px]` у кнопки загрузки (`upload.html:87`), размеры заголовков и KPI. Не менять ширину `.info-pop` (`23rem`).

## Проверка

- `/admin`: бейдж «скрыт» и «AI …» в списке операторов читаются, строки списка не переносятся при ширине панели 280px (если переносятся — сообщить).
- `/admin/operator/<id>`: подписи «МЕДИАНА / КОЭФФ. / AI» 12px.
- Отчёт: подсказка ⓘ у «Время ответа оператора» — текст 14px, не выходит за экран на ширине 1280px.
- Отчёт с «Портретом собеседника»: строка абзаца не шире ~75 знаков.
