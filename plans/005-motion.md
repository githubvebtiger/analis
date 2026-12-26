# 005 — Движение: отклик нажатия, точечные transition, reduced motion, меню на transition

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` (кнопки `.btn-primary/.btn-secondary`, `.nav-link`, `.modern-btn`, `.user-dropdown`), `templates/dashboard.html` (`.btn-ghost`, `.btn-accent`).
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **KR-10** (hard), **KR-13** (hard), **KR-16** (hard) · judgement; детектор G-4 (×8), G-9 (×1) — unbound · источник UNSLOP.

## Проблема

1. KR-10 — нет отклика нажатия. `base.html:187` `.btn-primary:active { transform: translateY(0); }` лишь отменяет подъём при hover; у `.btn-secondary`, `.btn-ghost` (`dashboard.html:94`), `.btn-accent` (`dashboard.html:350`) `:active` нет.
2. `transition: all` (G-4): `base.html:86` `.nav-link { transition: all 0.1s ease; }`, `base.html:155` `.modern-btn { transition: all 0.1s cubic-bezier(0.4, 0, 0.2, 1); }`; классы `transition-all` в `admin_operators.html:38`, `analyses.html:63`, `upload.html:56`, `base.html:331`; `methodology.html:62` `.mth-tab { … transition: all .12s ease; }`.
3. KR-13 — меню пользователя открывается keyframe-анимацией `base.html:175-176` (`.user-dropdown { animation: dropIn .12s ease; }`), закрывается мгновенно (`display:none`), прервать нельзя.
4. G-9 — в проекте нет `prefers-reduced-motion`, при этом есть подъёмы на hover, вращающийся `.ai-spinner` (`dashboard.html:65-67`), выпадение меню.

## Цель

```css
.btn-primary:active, .btn-secondary:active, .btn-ghost:active, .btn-accent:active { transform: scale(.96); }
@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; animation-iteration-count: 1 !important; }
    .ai-spinner { animation: ai-spin 1.6s linear infinite !important; }
}
```
Меню — через `opacity/visibility/transform` transition 120 мс.

## Соглашения репозитория

Точечные свойства уже используются: `.btn-secondary { transition: background .12s ease, border-color .12s ease, transform .12s ease; }` (`base.html:192`); `.info-pop` открывается transition-ом по opacity/transform/visibility (`dashboard.html:39-45`) — образец для меню.

## Шаги

1. `base.html`: `.btn-primary:active { transform: translateY(0); }` → `.btn-primary:active, .btn-secondary:active { transform: scale(.96); }`.
2. `dashboard.html`: после строки `.btn-ghost:hover { … }` добавьте `.btn-ghost:active { transform: scale(.96); }`; в `.btn-ghost { … }` добавьте `transition: background .12s ease, color .12s ease, transform .12s ease;` (если `transition` уже есть — замените). После `.btn-accent:hover { … }` добавьте `.btn-accent:active { transform: scale(.96); }` и в `.btn-accent { … }` — `transition: background .12s ease, transform .12s ease;`.
3. `base.html`: `.nav-link { transition: all 0.1s ease; }` → `.nav-link { transition: color .1s ease, background-color .1s ease; }`; `.modern-btn { transition: all 0.1s cubic-bezier(0.4, 0, 0.2, 1); }` → `.modern-btn { transition: background-color .12s ease, transform .12s ease; }`.
4. Замените класс `transition-all` на `transition-colors` в `admin_operators.html:38`, `analyses.html:63`, `upload.html:56`, `base.html:331`. В `methodology.html:62` `transition: all .12s ease;` → `transition: color .12s ease, background-color .12s ease, box-shadow .12s ease;`.
5. Меню пользователя, `base.html`. Замените три строки
   ```css
   .user-menu.open .user-dropdown { display: block; }
   …
   .user-dropdown { animation: dropIn .12s ease; }
   @keyframes dropIn { from { opacity: 0; transform: translateY(-4px); } to { opacity: 1; transform: translateY(0); } }
   ```
   на
   ```css
   .user-dropdown { display: block; opacity: 0; visibility: hidden; transform: translateY(-4px); pointer-events: none;
       transition: opacity .12s ease, transform .12s ease, visibility .12s; }
   .user-menu.open .user-dropdown { opacity: 1; visibility: visible; transform: translateY(0); pointer-events: auto; }
   ```
   и в разметке `base.html:309` удалите класс `hidden` у `<div class="user-dropdown hidden …">` (иначе Tailwind `display:none` перебьёт). Строку `.user-menu.open .user-caret { transform: rotate(180deg); }` оставить.
6. В конец `<style>` `base.html` добавьте блок `@media (prefers-reduced-motion: reduce) {…}` из «Цели».

## Границы

Не убирать hover-подъём `translateY(-1px)` у кнопок (канон его не требует убирать), не менять длительности существующих точечных transition, не трогать JS меню (класс `open` переключается как раньше).

## Проверка

- `grep -rn "transition: all\|transition-all" templates` → пусто.
- Зажать мышь на «Загрузить переписки» (`/my`), «Открыть отчёт» (`/analyses`), «Пересоздать отчёт» (отчёт) — кнопка сжимается до 96 %, отпускание возвращает.
- Меню пользователя: открытие плавное, повторный клик во время анимации разворачивает её обратно; клик вне меню закрывает; Tab по пунктам меню при закрытом меню **не** попадает в скрытые ссылки (`visibility: hidden`).
- DevTools → Rendering → `prefers-reduced-motion: reduce`: hover-подъёмы и выпадение меню мгновенные, спиннер ИИ крутится медленно.
