# 012 — Убрать hover у некликабельных карточек «Личного кабинета»

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: удаление класса `.metric-card` из `templates/base.html`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **KR-21** (hard), **DEC-4** (hard) · judgement · источник UNSLOP.

## Проблема

1. `my_cabinet.html:28` и `my_cabinet.html:37` — KPI «Переписок проанализировано» / «Уникальных клиентов» с классом `metric-card`. В `base.html`:
   ```css
   .metric-card { transition: transform 0.2s …, box-shadow 0.2s …; }
   .metric-card:hover { transform: translateY(-2px); box-shadow: 0 10px 15px -3px rgb(0 0 0 / 0.1), 0 4px 6px -4px rgb(0 0 0 / 0.1); }
   …
   .metric-card { box-shadow: 0 1px 3px 0 rgb(0 0 0 / 0.05), 0 1px 2px -1px rgb(0 0 0 / 0.05); }
   ```
   Карточка подпрыгивает и отбрасывает тень, но клик ничего не делает; тень у не-слоя.
2. `my_cabinet.html:105` — карточки клиентов `… rounded-3xl p-5 hover:border-slate-300 transition-colors`: рамка темнеет при наведении, страницы клиента нет.

Строки таблиц с hover — отдельное решение (план 021).

## Цель

Никакой реакции на наведение у этих элементов; класс `.metric-card` удалён.

## Шаги

1. `base.html`: удалите оба правила `.metric-card { … }` и правило `.metric-card:hover { … }`.
2. `my_cabinet.html:28` и `my_cabinet.html:37`: удалите `metric-card ` из `class`.
3. `my_cabinet.html:105`: удалите ` hover:border-slate-300 transition-colors` из `class`.
4. `grep -rn "metric-card" templates app` → пусто.

## Границы

Иконки `stat-icon`, вид KPI, рамки и радиусы — не трогать (план 018). Ссылки и кнопки на странице не трогать.

## Проверка

`/my` под оператором: наведение на KPI и карточки клиентов ничего не меняет (ни сдвига, ни тени, ни цвета рамки); KPI выглядят как KPI на `/statistics` (без тени).
