# 003 — Единое поле ввода: видимая граница, фокус, подпись

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` — новый токен `--line-strong` и классы `.field`, `.field-sm`, `.field-label`, `.field-hint`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-2** (исключение «input boundary 3:1, WCAG 1.4.11»), **US-004** (системный фикс в источнике) · judgement · источник UNSLOP.

## Проблема

1. Граница полей не видна. Контраст к белому фону (посчитано при аудите):
   `border-slate-200` `#e2e8f0` — **1.23:1**; `border-slate-300` `#cbd5e1` — **1.48:1**; `#D9D6CE` (textarea вопросов к ИИ) — **1.45:1**. Требование для границы поля — 3:1.
2. Пять разных рецептов поля и три разных фокуса:
   - `login.html:40` `w-full border border-slate-200 focus:border-blue-500 focus:ring-4 focus:ring-blue-500/10 rounded-2xl pl-10 pr-4 py-3 text-sm …` (кольцо);
   - `setup.html:26,31,36`, `admin_operators.html:30,35`, `admin_scripts.html:29,31` — `border-slate-200 focus:border-blue-500` (только цвет рамки);
   - `settings.html:19,23,27` — `border border-slate-200 rounded-2xl px-4 py-3 text-sm` (фокус не оформлен вовсе);
   - `upload.html:39`, `analyses.html:35`, `my_cabinet.html:61`, `admin.html:35` — `border-slate-300 focus:border-blue-400`;
   - `dashboard.html:348` `.rp-qa-form textarea { … border: 1px solid #D9D6CE; … }`.
3. Подписи двух видов: набранные капсом в разметке `text-[11px] font-semibold tracking-widest text-slate-500` («ЛОГИН», «ПАРОЛЬ», `login.html:36,46`, `setup.html:24,29,34`, `settings.html:18,22,26`, `admin_operators.html:28,33` — `text-xs font-medium tracking-widest`) против `upload.html:36` `block text-sm font-medium text-slate-700 mb-2` («Оператор»). Подписи капсом не связаны с полями (`<label>` без `for`, у `input` нет `id`).

## Цель

В `<style>` `base.html`:

```css
:root { --line-strong: #8A857B; }   /* граница полей ввода: 3.67:1 на #fff, 3.33:1 на --bg */
.field {
    display: block; width: 100%; padding: .7rem 1rem;
    font: inherit; font-size: .875rem; line-height: 1.4; color: var(--ink);
    background: #fff; border: 1px solid var(--line-strong); border-radius: 1rem;
    transition: border-color .12s ease;
}
.field::placeholder { color: var(--muted); }
.field:focus { outline: 2px solid var(--primary); outline-offset: 0; border-color: var(--primary); }
.field.field-sm { padding: .5rem .75rem; }
.field.has-icon { padding-left: 2.5rem; }
.field-label { display: block; margin-bottom: .375rem; font-size: .875rem; font-weight: 500; color: var(--ink); }
.field-hint { margin-top: .375rem; font-size: .75rem; color: var(--muted); }
```

Радиус `1rem` = текущий `rounded-2xl`, чтобы план не менял форму (форма решается в плане 017). Существующие токены не подходят: `--line` `#E4E2DC` даёт ~1.3:1, `--muted` — цвет текста.

## Соглашения репозитория

Компоненты объявлены классами в `base.html` и берут токены: `.btn-secondary` (`base.html:188`). Фокус — как у кнопок: `outline: 2px solid var(--primary)` (`base.html:195`).

## Шаги

1. В `templates/base.html` в `:root { … }` после `--line: #E4E2DC;` добавьте `--line-strong: #8A857B;  /* граница полей ввода (3:1) */`. После блока `.btn-primary:focus-visible, .btn-secondary:focus-visible {…}` вставьте правила `.field … .field-hint` из «Цели» (без строки `:root`).
2. `templates/login.html`:
   - строка 36: `<label class="text-[11px] font-semibold tracking-widest text-slate-500 block mb-1.5">ЛОГИН</label>` → `<label for="f-username" class="field-label">Логин</label>`;
   - строка 39-41: у `input name="username"` добавьте `id="f-username"`, атрибут `class="…"` замените на `class="field has-icon"`;
   - строка 46: → `<label for="f-password" class="field-label">Пароль</label>`;
   - строка 49-50: у `input name="password"` добавьте `id="f-password"`, `class="field has-icon"`.
3. `templates/setup.html`: подписи → `<label for="f-username" class="field-label">Логин</label>`, `<label for="f-password" class="field-label">Пароль (от 10 символов)</label>`, `<label for="f-password2" class="field-label">Повторите пароль</label>`; соответствующим `input` добавьте `id` и замените `class` на `class="field"`.
4. `templates/settings.html`: подписи → `Текущий пароль` (`for="f-current"`), `Новый пароль (от 10 символов)` (`for="f-new"`), `Ещё раз` (`for="f-new2"`) с `class="field-label"`; полям — `id` и `class="field"`.
5. `templates/admin_operators.html:28-35`: подписи → `<label for="f-op-name" class="field-label">Имя оператора</label>`, `<label for="f-op-pass" class="field-label">Пароль для входа</label>`; полям — `id` и `class="field"`.
6. `templates/admin_scripts.html:28-31`: у `input name="title"` и `textarea name="text"` замените `class` на `class="field"`.
7. `templates/upload.html:36`: `class="block text-sm font-medium text-slate-700 mb-2"` → `for="f-operator" class="field-label"`; `select` (строка 38-39): добавьте `id="f-operator"`, `class="field"`. Строка 45 `<div class="text-xs text-slate-500 mt-1.5">` → `<div class="field-hint">`.
8. Поиск: `analyses.html:35` и `my_cabinet.html:61` — `class="w-full max-w-sm border border-slate-300 focus:border-blue-400 rounded-2xl px-4 py-2 text-sm"` → `class="field field-sm max-w-sm"`; `admin.html:35` — `class="field field-sm"`.
9. `templates/dashboard.html` в `.rp-qa-form textarea { … }` замените `border: 1px solid #D9D6CE;` на `border: 1px solid var(--line-strong);`.

## Границы

Не менять тексты подписей, кроме регистра. Не добавлять новые видимые подписи (у полей скриптов их нет — это решение владельца). Не трогать кнопки, радио-карточки «Роль в переписке» (`upload.html:70,77`), дропзону.

## Проверка

- `grep -rn "tracking-widest text-slate-500 block\|ЛОГИН\|ПАРОЛЬ\|ЕЩЁ РАЗ\|ИМЯ ОПЕРАТОРА" templates` → пусто.
- `grep -rn "border-slate-200 focus\|border-slate-300 focus" templates` → пусто.
- В DevTools у любого `.field` `border-color` = `rgb(138, 133, 123)`; клик по подписи «Логин» ставит фокус в поле; Tab по форме входа даёт синюю обводку 2px на каждом поле.
- Страницы для глаз: `/login`, `/setup` (только без админа), `/settings`, `/admin/operators`, `/admin/scripts`, `/upload`, `/analyses`, `/my`, `/admin`, отчёт группы продажника (форма вопроса к ИИ). Иконки в полях входа не наезжают на текст.
- Если Tailwind-утилиты побеждают `.field` по порядку стилей — в полях не должно остаться ни одного `border-slate-*`, `px-*`, `py-*` (шаги заменяют `class` целиком).
