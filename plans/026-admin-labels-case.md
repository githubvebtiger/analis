# 026 — админка: подписи обычным регистром, без значка «Группа»

**Статус блокировки:** нет. Tailwind-классы только удаляются — пересборка CSS не обязательна.
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
Правила ST-5 (soft) — заглавные с разрядкой только там, где это стиль дизайн-системы; DEC-1 (hard) — элемент, без которого ничего не теряется, лишний. Важность: низкая.
В отчёте разрядка заглавными — системный класс `.rp-eyebrow`; в админке это разовые утилиты, не стиль системы:
```
templates/_admin_operator.html:7    <div class="text-xs uppercase tracking-wider text-slate-500">Медиана</div>
templates/_admin_operator.html:11   <div class="text-xs uppercase tracking-wider text-slate-500" title="…">Коэфф.</div>
templates/_admin_operator.html:15   <div class="text-xs uppercase tracking-wider text-slate-500" title="…">ИИ</div>
templates/admin.html:35             <div class="text-xs uppercase tracking-widest text-slate-600">Операторы</div>
templates/_admin_overview.html:118  <div class="text-xs uppercase tracking-widest text-slate-500 mb-2">Без переписок (…)</div>
```
На странице оператора «МЕДИАНА / КОЭФФ. / ИИ» повторяются в каждой строке (7 строк × 3 подписи на примере Vegas).
Значок «Группа» (`_admin_operator.html:42`) после появления названий загрузок ничего не сообщает: рядом уже стоит «N переписок · загрузка от …».

## 2. Цель
- В пяти строках убрать из `class` слова `uppercase`, `tracking-wider`, `tracking-widest`; остальное оставить.
- Удалить целиком элемент `<span class="text-xs font-semibold px-2 py-0.5 rounded-full bg-blue-100 text-blue-700 inline-flex items-center gap-1"><i data-lucide="layers" class="w-3 h-3"></i>Группа</span>` в `_admin_operator.html:42`.

## 3. Конвенции репозитория
Заголовки таблиц уже приведены к обычному регистру планом 009: `templates/base.html:61` `.data-table th { … text-transform: none; letter-spacing: normal; }`.

## 4. Шаги
1. Отредактировать пять строк из раздела 1.
2. Удалить `<span>…Группа</span>` в макросе `batch_group`.

## 5. Границы
Класс `.rp-eyebrow` и отчёт не трогать. Структуру строк (подписи над числами) не перестраивать: единая шапка колонок — отдельная задача.

## 6. Проверка
`grep -rn "uppercase" templates/admin.html templates/_admin_operator.html templates/_admin_overview.html` — пусто. `/admin/operator/<id>`: подписи «Медиана», «Коэфф.», «ИИ» обычным регистром, значка «Группа» нет, вёрстка строк не сдвинулась. `pytest tests -q` (если тест ищет текст «Группа» — обновить ожидание).
