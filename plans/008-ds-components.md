# 008 — Пользоваться компонентами DS вместо самодельных; добавить `.btn-danger` и `.alert`

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` — новые варианты `.btn-danger`, `.alert` + `.alert-ok/-error/-info/-warn`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **US-004** (hard) · judgement · источник UNSLOP.

## Проблема

**Компонент есть, но собран заново:**
- `admin_operators.html:37-38` — `class="w-full bg-blue-600 hover:bg-blue-700 text-white py-3 text-sm font-semibold rounded-3xl transition-all mt-1 modern-btn"` вместо `.btn-primary` (цвет `blue-600`, а основная кнопка в DS — `var(--ink)`).
- `methodology.html:10` — `class="text-sm px-4 py-2.5 border rounded-2xl hover:bg-white whitespace-nowrap"` вместо `.btn-secondary`.
- Пустые состояния `_admin_overview.html:100` и `_admin_operator.html:100` — `bg-white border border-dashed border-slate-200 rounded-3xl p-10 text-center text-slate-600` вместо `.empty-state` (`base.html:204`).

**Компонента нет, поэтому три-четыре варианта:**
- Удаление: `analyses.html:63` (красная обводка, `rounded-2xl`, hover — заливка red-600), `admin_operators.html:98` (заливка `bg-red-100`, `rounded-xl`, иконка), `admin_scripts.html:43` (текстовая ссылка).
- Сообщения: `bg-emerald-100 text-emerald-700` без рамки (`analyses.html:20`, `admin_operators.html:47,57`, `admin_scripts.html:17,19`), `bg-emerald-50 border border-emerald-100` (`settings.html:9`), `bg-red-100 text-red-700` (`admin_operators.html:52`, `admin_scripts.html:21`), `bg-red-50 border border-red-100` (`login.html:27`, `setup.html:19`, `settings.html:12`, `upload.html:26`), `bg-blue-50 border border-blue-100 text-blue-800` (`login.html:20`, `upload.html:20`), `bg-amber-50 border border-amber-100 text-amber-800` (`upload.html:47`), инлайн-рамка `_ai_panel.html:23`.

В отчёте уже есть эталонные плашки: `.rp-error { color: #8A1F17; background: #FCE7E5; border-radius: 12px; padding: 12px 16px; }`, `.rp-notice { background: #FBEFD9; color: #6B3F00; … }`, `.rp-busy { color: var(--primary); background: #EEF1FC; … }`, `.chip-achieved { background: #E3F2EC; color: #0F4F3C; }` (`dashboard.html:97,122-123,286`).

## Цель

В `<style>` `base.html` после `.btn-primary:focus-visible, .btn-secondary:focus-visible {…}`:

```css
.btn-danger {
    display: inline-flex; align-items: center; gap: .375rem; white-space: nowrap;
    padding: .45rem .8rem; font-size: .75rem; font-weight: 500; line-height: 1;
    color: #B42318; background: #fff; border: 1px solid #F1C7C2; border-radius: 10px; cursor: pointer;
    transition: background .12s ease, transform .12s ease;
}
.btn-danger:hover { background: #FCE7E5; }
.btn-danger:active { transform: scale(.96); }
.btn-danger:focus-visible { outline: 2px solid #B42318; outline-offset: 2px; }

.alert { display: flex; gap: .5rem; align-items: flex-start; padding: 12px 16px; border-radius: 12px; font-size: 14px; line-height: 1.5; }
.alert-ok    { background: #E3F2EC; color: #0F4F3C; }
.alert-error { background: #FCE7E5; color: #8A1F17; }
.alert-info  { background: #EEF1FC; color: var(--primary-700); }
.alert-warn  { background: #FBEFD9; color: #6B3F00; }
```

## Шаги

1. Добавьте правила из «Цели» в `templates/base.html`.
2. `admin_operators.html:37-38`: `class="…modern-btn"` → `class="btn-primary w-full justify-center py-3 mt-1"`. После этого `grep -rn "modern-btn" templates` — если пусто, удалите правила `.modern-btn {…}` и `.modern-btn:hover {…}` из `base.html`.
3. `methodology.html:10`: `class="text-sm px-4 py-2.5 border rounded-2xl hover:bg-white whitespace-nowrap"` → `class="btn-secondary"`.
4. `_admin_overview.html:100` и `_admin_operator.html:100`: `class="bg-white border border-dashed border-slate-200 rounded-3xl p-10 text-center text-slate-600"` → `class="empty-state text-sm text-slate-600"`. Текст не менять.
5. Кнопки удаления — заменить `class` у `<button>`:
   - `analyses.html:63` → `class="btn-danger"`;
   - `admin_operators.html:98` → `class="btn-danger"` (иконку `trash-2` оставить);
   - `admin_scripts.html:43` → `class="btn-danger"`.
6. Сообщения — заменить `class` у внешнего `<div>`, внутреннее содержимое (иконки, текст) оставить:
   - зелёные (`analyses.html:20`, `admin_operators.html:47`, `admin_operators.html:57`, `admin_scripts.html:17`, `admin_scripts.html:19`, `settings.html:9`) → `class="alert alert-ok mb-4"` (в `settings.html` — `mb-5`);
   - красные (`admin_operators.html:52`, `admin_scripts.html:21` → `mb-4`; `login.html:27`, `setup.html:19`, `settings.html:12` → `mb-5`; `upload.html:26` → `mb-6`) → `class="alert alert-error mb-…"`;
   - синие `login.html:20` → `class="alert alert-info mb-5 flex-col gap-0"` (там два блока друг под другом); `upload.html:20` → `class="alert alert-info mt-3 mb-5"`;
   - янтарная `upload.html:47` → `class="alert alert-warn"`;
   - `_ai_panel.html:23`: `<div class="rp-muted" style="border: 1px dashed #D9D6CE; border-radius: 12px; padding: 16px">` → `<div class="alert alert-warn">`.
7. Проверить: у иконок внутри `.alert` остались `mt-0.5`/`mt-px` — оставить как есть.

## Границы

Тексты сообщений, условия `{% if %}`, `onsubmit="return confirm(…)"` не трогать. Кнопки «Открыть отчёт» и прочие `.btn-*` не трогать. Плашки отчёта `.rp-error/.rp-notice/.rp-busy` не переименовывать.

## Проверка

- `grep -rn "bg-emerald-100\|bg-emerald-50\|bg-red-100\|bg-red-50\|bg-blue-50 border\|bg-amber-50" templates` → пусто (кроме `hover:bg-red-50` в меню выхода `base.html:324`).
- Вызвать каждое состояние: `/analyses?deleted=1`, `/admin/operators?created=1`, `?deleted_op=1`, `?error=delete_failed`, `/admin/scripts?added=1`, `?deleted=1`, `?error=short`, неверный пароль на `/login`, `/settings` с ошибкой и успехом, `/upload` с ошибкой и `?operator=…&stage=2`. Все плашки одного радиуса 12px, без рамок, цвета как у плашек отчёта.
- Кнопки «Удалить» на `/analyses` (под админом), `/admin/operators`, `/admin/scripts` выглядят одинаково; подтверждение `confirm` срабатывает.
- `/admin/operators`: «Создать аккаунт оператора» — тёмная кнопка как «Загрузить переписки» на `/my`.
