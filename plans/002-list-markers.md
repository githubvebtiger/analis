# 002 — Вернуть маркеры спискам после сброса Tailwind

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: компонент `.ai-report` в `templates/dashboard.html` (используется в отчёте, «Вопросах к ИИ», «Полном тексте сводки»).
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · правило **XP-31** (hard, judgement) · источник UNSLOP.

## Проблема

Tailwind (`static/vendor/tailwind.js`) включает preflight `menu,ol,ul{list-style:none;margin:0;padding:0}` (найдено в бандле). Правила ниже возвращают отступ, но не маркер — списки читаются как сдвинутые абзацы, а у нумерованных пропадают номера.

1. `templates/methodology.html:49`
   ```css
   .methodology-doc ul, .methodology-doc ol { margin: 0.5rem 0 0.8rem; padding-left: 1.4rem; }
   ```
   Методичка — markdown; все её списки без маркеров и без номеров.
2. `templates/dashboard.html:253` — `<ol class="rp-top">` («Лучшие диалоги — как образец», `_ai_group.html:185`):
   ```css
   .rp-top { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 12px; … }
   ```
   Нумерованный рейтинг без номеров (`li` остаются `list-item`, номера пропадают из-за `list-style:none`).
3. `templates/dashboard.html:72` задаёт `.ai-report ul`, но `.ai-report ol` нигде не задан (кроме частного `.rp-verdict-more.ai-report ol`, строка 148). Нумерованные списки в ответах ИИ выводятся без номеров и без отступа.

## Цель

```css
.methodology-doc ul { list-style: disc; }  .methodology-doc ol { list-style: decimal; }
.rp-top { list-style: decimal; }
.ai-report ol { list-style: decimal; padding-left: 1.3rem; margin: .5rem 0; }
```

## Соглашения репозитория

Образец — `dashboard.html:72` `.ai-report ul { list-style: disc; padding-left: 1.3rem; margin: .5rem 0; }` и `dashboard.html:148` `.rp-verdict-more.ai-report ol { list-style: decimal; … }`.

## Шаги

1. В `templates/methodology.html` сразу после строки `.methodology-doc ul, .methodology-doc ol { … }` добавьте:
   `    .methodology-doc ul { list-style: disc; } .methodology-doc ol { list-style: decimal; }`
2. В `templates/dashboard.html` в правиле `.rp-top { margin: 0; padding-left: 20px; …` добавьте `list-style: decimal;` сразу после `padding-left: 20px;`.
3. В `templates/dashboard.html` сразу после строки `.ai-report ul { list-style: disc; padding-left: 1.3rem; margin: .5rem 0; }` добавьте строку:
   `    .ai-report ol { list-style: decimal; padding-left: 1.3rem; margin: .5rem 0; }`

## Границы

Не трогать `.rp-verdict-more.ai-report ul` (там маркеры нарисованы псевдоэлементом намеренно), навигационные списки, `.rp-list`, `.rp-vparts ul`, `.rp-crit-text ul` (у них `disc` уже есть).

## Проверка

- `/methodology`: маркированные пункты с точками, нумерованные — с номерами «1.», «2.» в обеих вкладках (Набивщик/Продажник).
- Отчёт группы набивщика с блоком «Лучшие диалоги — как образец»: перед именами стоят номера 1, 2, 3.
- Любой ответ ИИ с нумерованным списком («Вопросы к ИИ» или «Полный текст сводки»): номера видны, отступ как у маркированных.
- В DevTools у `li` внутри этих списков `list-style-type` = `disc`/`decimal`.
- Рендер при аудите не проверялся (браузер был занят) — вывод сделан по CSS и preflight в бандле. Проверить глазами обязательно.
