# 007 — Тени только у настоящих слоёв; одна тень всплывающих элементов

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` — токен `--shadow-pop`, удаление `.section-card`; `templates/dashboard.html` — `.info-btn`, `.info-pop`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-4** (hard), **KR-5** (hard), **DEC-9** (цветное свечение) · judgement; детектор E-3 (×6), E-8 (×6) — unbound · источник UNSLOP.

## Проблема

Тени на элементах, которые не лежат над контентом:
1. `upload.html:13` — основная форма: `bg-white border border-slate-200 shadow-xl shadow-slate-200/50 rounded-3xl p-8`.
2. `base.html:110-112` `.section-card { box-shadow: 0 4px 6px -1px rgb(0 0 0 / 0.07), 0 2px 4px -2px rgb(0 0 0 / 0.07); }` — на контейнерах таблиц `analyses.html:37`, `my_cabinet.html:64` (рядом такие же контейнеры на `/statistics` и `/admin` без тени).
3. Аватар `base.html:302`, `base.html:311` — `shadow-sm`; кнопка «Войти» в шапке `base.html:331` — `shadow-sm`.
4. `dashboard.html:29` `.info-btn:hover { … box-shadow: 0 4px 12px rgba(37,99,235,.35); }` — синее свечение у значка ⓘ.

Настоящие слои (меню пользователя `base.html:309`, меню «Выдержка PDF» `dashboard.html:430`, подсказка `.info-pop` `dashboard.html:33-38`) — у каждого своя тень (`shadow-xl shadow-slate-300/40`, `shadow-lg`, `0 16px 44px rgba(2,6,23,.17)`) **плюс** 1px рамка. KR-5: слой показывают тенью из токена, не рамкой.

Токен `--shadow` в `:root` (`base.html:25`) не используется нигде.

## Цель

- `:root { --shadow-pop: 0 16px 44px rgba(2,6,23,.17); }` — одна тень для меню и подсказок (значение взято у `.info-pop`).
- Утилитарный класс `.pop { box-shadow: var(--shadow-pop); }`.
- У меню и подсказки рамки нет; у остальных перечисленных элементов тени нет.

## Шаги

1. `base.html` `:root`: после `--shadow: …;` добавьте `--shadow-pop: 0 16px 44px rgba(2,6,23,.17);`. После правил `.empty-state …` добавьте `.pop { box-shadow: var(--shadow-pop); }`.
2. `base.html`: удалите правило `.section-card { … }` целиком. В `analyses.html:37` и `my_cabinet.html:64` удалите слово ` section-card` из `class`.
3. `upload.html:13`: удалите ` shadow-xl shadow-slate-200/50`.
4. `base.html:302` и `base.html:311`: удалите ` shadow-sm` у `<span class="avatar …">`. `base.html:331`: удалите ` shadow-sm` у ссылки «Войти».
5. `dashboard.html:29`: из `.info-btn:hover { … }` удалите `box-shadow: 0 4px 12px rgba(37,99,235,.35);`; если после плана 001 transition содержит `box-shadow .15s` — удалите этот фрагмент из `transition`.
6. Меню пользователя `base.html:309`: в `class` удалите ` border border-slate-200` и ` shadow-xl shadow-slate-300/40`, добавьте ` pop`.
7. Меню «Выдержка PDF» `dashboard.html:430`: `<div class="absolute right-0 mt-1 z-40 w-64 bg-white border rounded-2xl shadow-lg p-1.5 text-sm" style="border-color: var(--line)">` → `<div class="absolute right-0 mt-1 z-40 w-64 bg-white rounded-2xl pop p-1.5 text-sm">`.
8. `.info-pop` (`dashboard.html:33-38`): удалите `border: 1px solid #e5e9f0;`, `box-shadow: 0 16px 44px rgba(2,6,23,.17);` замените на `box-shadow: var(--shadow-pop);`. В `.info-pop::before` (стрелка, `dashboard.html:47-52`) удалите `border-left: 1px solid #e5e9f0; border-top: 1px solid #e5e9f0;`.

## Границы

Карточка входа/установки — план 020. `.metric-card` — план 012. Плашка `.mth-tab.active` в методичке (выбранный сегмент) — не трогать. Рамки полей ввода и кнопок — не трогать.

## Проверка

- `grep -rn "section-card\|shadow-sm\|shadow-xl\|shadow-lg" templates` → остаются только `login.html`, `setup.html` (план 020).
- `/upload`: форма — белая карточка с рамкой без «облака» тени. `/analyses`, `/my`: контейнеры таблиц выглядят как на `/statistics`.
- Меню пользователя и «Выдержка PDF» (отчёт продажника): край отделяется тенью на белом и на фоне `--bg`; подсказка ⓘ — со стрелкой без обводки, читается на белой карточке. Если на белой карточке край меню теряется — сообщить, не добавлять рамку обратно самовольно.
