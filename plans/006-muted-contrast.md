# 006 — Приглушённый текст ниже порога контраста

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: макрос `ai_badge` в `templates/_macros.html`; подсказка `.info-pop-head` в `templates/dashboard.html`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-6** (hard), **XP-18** (hard) · judgement · источник UNSLOP.

## Проблема (контраст посчитан при аудите)

1. `templates/_macros.html:39` — пустой AI-балл:
   `{%- if score is none -%}<span class="text-slate-300">—</span>`
   `#cbd5e1` на белом = **1.48:1**. Макрос рисует ячейки «AI-балл» в лидерборде `/admin`, KPI оператора и строках переписок — прочерк почти невидим.
2. `templates/dashboard.html:53-56` — шапка всплывающей подсказки «Как считается»:
   `.info-pop-head { … font-size: 0.62rem; … color: #94a3b8; … }` → **2.56:1** при ~10px.
3. `templates/admin.html:49-50` — выбранный оператор в списке (фон `bg-blue-600` `#2563eb`):
   `text-blue-100` (`#dbeafe`) = **4.24:1** при 10–12px — серо-голубой текст на цветном фоне (XP-18). Невыбранная строка: `text-indigo-500` (`#6366f1`) на белом = **4.47:1** при 10px.

## Цель

| Место | Было | Стало | Контраст |
|---|---|---|---|
| `_macros.html:39` | `text-slate-300` | `text-slate-500` | 4.76:1 |
| `.info-pop-head` | `color: #94a3b8` | `color: var(--muted)` | 6.31:1 |
| `admin.html:49,50` выбранный | `text-blue-100` | `text-white` | 5.17:1 |
| `admin.html:49` невыбранный | `text-indigo-500` | `text-indigo-600` | 6.29:1 |

## Соглашения репозитория

Вторичный текст в списках — `text-slate-500`/`text-slate-600` (например `admin.html:50` в невыбранном состоянии); в отчёте — токен `var(--muted)` (`dashboard.html:112` `.rp-muted`).

## Шаги

1. `templates/_macros.html`: в строке с `ai_badge` замените `<span class="text-slate-300">—</span>` на `<span class="text-slate-500">—</span>`.
2. `templates/dashboard.html`: в правиле `.info-pop-head { … }` замените `color: #94a3b8;` на `color: var(--muted);`.
3. `templates/admin.html:49`: `{% if is_sel %}text-blue-100{% else %}text-indigo-500{% endif %}` → `{% if is_sel %}text-white{% else %}text-indigo-600{% endif %}`.
4. `templates/admin.html:50`: `{% if is_sel %}text-blue-100{% else %}text-slate-500{% endif %}` → `{% if is_sel %}text-white{% else %}text-slate-500{% endif %}`.

## Границы

Размеры шрифта не менять (план 014). Цвет фона выбранной строки не менять (план 017). Иконку пустого состояния `.empty-ic` не трогать — декоративная.

## Проверка

- `/admin`: у оператора без AI-балла в лидерборде виден серый прочерк; выбранный оператор слева — «AI 7.2» и счётчик белые.
- Отчёт: навести на ⓘ — «КАК СЧИТАЕТСЯ» тёмно-серая, читается.
- DevTools → Accessibility/Contrast для этих трёх мест ≥ 4.5.
