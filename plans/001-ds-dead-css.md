# 001 — Убрать мёртвые и перекрытые правила из исходников дизайн-системы

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: `templates/base.html` (блок `<style>`), `templates/dashboard.html` (блок `<style>`).
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1e54e14f7d951242788a4a045cfd121d653147aa142980ee216ebcaf8` · правило US-004 (judgement) · источник UNSLOP.

## Проблема

`templates/base.html` — единственный источник общих стилей. В нём лежат классы, которые нигде не используются, и классы, объявленные дважды. Следующие планы (и любой агент) будут брать эти классы как образец. Видимых изменений этот план не даёт.

Классы без единого использования (grep по `templates/` и `app/`, проверено при аудите):
`.section-header`, `.quote-card` (обе копии и варианты `.relevance/.elaboration/.engagement/.slip`, `.client-quote`, `.operator-quote`, `details.quote-card.slip …`), `.block-number`, `.stat-value`, `.analysis-block`.

Устаревший комментарий: `base.html:170` `/* Аватар — фирменный градиент */` при `.avatar { background: var(--ink); }` (градиента нет). Шаблонный комментарий `base.html:105` `/* Enhanced professional dashboard styles */`.

В `templates/dashboard.html` правила объявлены и тут же перекрыты ниже:
- `dashboard.html:22-30` `.info-btn` (цвета Tailwind `#eff6ff/#2563eb/#bfdbfe`) перекрыт в `dashboard.html:371-372`;
- `dashboard.html:70` `.ai-report h3 { … color: #3730a3; … }` перекрыт `dashboard.html:78` `.ai-report h3 { color: var(--ink); }`;
- `dashboard.html:76-77` `.ai-report th/td` (`#e2e8f0`, `#f8fafc`) перекрыты `dashboard.html:79-80`.

## Цель

Каждый класс объявлен один раз, итоговые значения не меняются.

## Соглашения репозитория

Стили компонентов живут в `<style>` в `base.html` (пример: `.btn-primary`, `base.html:179`), стили отчёта — в `<style>` в `dashboard.html` и используют токены `var(--ink)`, `var(--line)`, `var(--primary)`.

## Шаги

Ищите по тексту, а не по номерам строк: номера могли сдвинуться.

1. В `templates/base.html` удалите целиком правила: `.section-header {…}`, оба блока `.quote-card {…}`, `.quote-card:hover {…}`, четыре строки `.quote-card.relevance/.elaboration/.engagement/.slip`, комментарий `/* Improved quote pair styling for Уместность */` и правила `.quote-card .client-quote`, `.quote-card .operator-quote`, `details.quote-card.slip summary::-webkit-details-marker`, `details.quote-card.slip[open]`, а также `.block-number {…}`, `.stat-value {…}`, `.analysis-block {…}`.
2. Там же удалите строку-комментарий `/* Enhanced professional dashboard styles */`. Блоки `.metric-card` и `.section-card` **не трогайте** (их убирают планы 007 и 012).
3. Замените `/* Аватар — фирменный градиент */` на `/* Аватар */`.
4. В `templates/dashboard.html` слейте `.info-btn`: в первом блоке (`.info-btn {` около строки 22) замените `background: #eff6ff; color: #2563eb; border: 1px solid #bfdbfe;` на `background: #EEF1FC; color: var(--primary); border: 1px solid #C9D3F5;`. Строку `.info-btn:hover { background: #2563eb; color: #fff; transform: translateY(-1px); box-shadow: 0 4px 12px rgba(37,99,235,.35); }` замените на `.info-btn:hover { background: var(--primary); color: #fff; transform: translateY(-1px); box-shadow: 0 4px 12px rgba(37,99,235,.35); }` (тень убирает план 007). `.info-tip.open .info-btn { background: #2563eb; color: #fff; }` → `.info-tip.open .info-btn { background: var(--primary); color: #fff; }`. Затем удалите две строки около 371-372: `.info-btn { background: #EEF1FC; …}` и `.info-btn:hover, .info-tip.open .info-btn { background: var(--primary); }`.
5. В `dashboard.html` в `.ai-report h3 { font-size: 1rem; font-weight: 700; color: #3730a3; margin: .9rem 0 .35rem; }` замените `#3730a3` на `var(--ink)` и удалите строку `.ai-report h3 { color: var(--ink); }`.
6. В `.ai-report th, .ai-report td { border: 1px solid #e2e8f0; …}` замените `#e2e8f0` на `#ECEAE4`; в `.ai-report th { background: #f8fafc; …}` замените `#f8fafc` на `#F7F6F2`; удалите строки `.ai-report th { background: #F7F6F2; }` и `.ai-report th, .ai-report td { border-color: #ECEAE4; }`.

## Границы

Не менять разметку, не трогать `.metric-card`, `.section-card`, `.kpi-number`, `.font-mono`, кнопки. Не менять значения, которые сейчас побеждают в каскаде.

## Проверка

- `grep -rn "quote-card\|block-number\|section-header\|stat-value\|analysis-block" templates app` → пусто.
- `grep -c "^\s*\.info-btn {" templates/dashboard.html` → `1`; `grep -c "\.ai-report h3" templates/dashboard.html` → `1`.
- Отчёт группы (`/analysis/<id>`): подсказка ⓘ — светло-синий кружок с цветом `--primary`, на hover заливка `--primary`; заголовки h3 в «Полном тексте сводки» тёмные (`#17191E`), рамки таблиц тёплые `#ECEAE4`. До/после визуально совпадают.
- Не покрыто: печать PDF (не меняется, но не проверялась).
