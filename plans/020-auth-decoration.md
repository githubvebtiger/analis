# 020 — Экраны входа/установки: свечение, сетка и «стеклянная» карточка

## ⛔ REQUIRES-APPROVAL — решение владельца до шага 1

`base.html:214-230` определяет фон экранов входа и установки:
```css
.login-glow { … background: radial-gradient(40% 60% at 30% 20%, rgba(59,130,246,.18), transparent 70%),
                            radial-gradient(35% 55% at 75% 10%, rgba(29,78,216,.14), transparent 70%); }
.login-wrap::before { … background-image: linear-gradient(var(--line) 1px, transparent 1px), linear-gradient(90deg, var(--line) 1px, transparent 1px);
    background-size: 36px 36px; mask-image: radial-gradient(…); opacity: .5; }
```
Карточка формы (`login.html:13`, `setup.html:13`): `bg-white/95 backdrop-blur border border-slate-200 shadow-xl shadow-slate-300/40 rounded-[1.6rem] p-8`.

Голубое свечение — цвета Tailwind `blue-500/700`, не акцент бренда `--primary #2747C9`; сетка с радиальной маской и полупрозрачная карточка с размытием — узнаваемый шаблон сгенерированных лендингов (DEC-9, DEC-1). Тень + рамка у карточки, которая не лежит над контентом (DEC-4/KR-5). Это внутренний инструмент: экран входа видят только сотрудники.

**Решение:**
- **Вариант A — убрать декорацию.** Фон `--bg`, карточка `bg-white border` с `var(--line)`, без тени и размытия. Плюс: тот же язык, что внутри продукта. Минус: экран входа станет совсем спокойным.
- **Вариант B — оставить как фирменный элемент, но из DS.** Свечение перекрасить в `--primary` (`rgba(39,71,201,.14)` и `rgba(26,51,153,.10)`), сетку оставить, записать это как бренд-решение в `base.html` комментарием; у карточки убрать `backdrop-blur` и `bg-white/95` (над свечением фон всё равно светлый), тень оставить одну — `var(--shadow-pop)` из плана 007, рамку убрать.

`TOUCHES-DS`: `.login-glow`, `.login-wrap::before` в `templates/base.html`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-9** (hard), **DEC-1** (hard), **DEC-4** (hard), **KR-5** (hard) · judgement · источник UNSLOP.

## Вариант A — шаги

1. `login.html:5`, `setup.html:5`: удалите `<div class="login-glow" aria-hidden="true"></div>`.
2. `base.html`: удалите правила `.login-glow {…}` и `.login-wrap::before {…}`; `.login-wrap { overflow: hidden; width: 100%; max-width: 100%; }` оставить.
3. `login.html:13`, `setup.html:13`: `class="bg-white/95 backdrop-blur border border-slate-200 shadow-xl shadow-slate-300/40 rounded-[1.6rem] p-8"` → `class="bg-white border rounded-[1.6rem] p-8" style="border-color: var(--line)"` (радиус — по решению 2 плана 017, если оно уже принято).

## Вариант B — шаги

1. `base.html` `.login-glow`: `rgba(59,130,246,.18)` → `rgba(39,71,201,.14)`, `rgba(29,78,216,.14)` → `rgba(26,51,153,.10)`. Над правилом комментарий `/* Фирменный фон экранов входа (решение владельца, <дата>) */`.
2. `login.html:13`, `setup.html:13`: `class="…"` → `class="bg-white rounded-[1.6rem] p-8 pop"` (класс `.pop` из плана 007; если 007 не выполнен — `style="box-shadow: 0 16px 44px rgba(2,6,23,.17)"`).

## Границы

Форму, тексты, логотип (план 016), демо-плашку не трогать.

## Проверка

`/login` и `/setup` на 1440 и 1280px: A — ровный фон `#F5F4F0`, белая карточка с тонкой тёплой рамкой; B — свечение синее в тон кнопкам и ссылкам продукта, карточка без размытия и рамки. Скриншоты до/после владельцу.
