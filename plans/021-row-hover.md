# 021 — Подсветка строк при наведении без клика по строке

## ⛔ REQUIRES-APPROVAL — решение владельца до шага 1

KR-21: строка, меняющая цвет при наведении, должна что-то делать по клику. Сейчас подсвечиваются, но по клику ничего не делают:

| Место | Что внутри строки |
|---|---|
| `analyses.html:51` `<tr class="hover:bg-slate-50 transition-colors group">` | кнопки «Открыть отчёт» и «Удалить» |
| `my_cabinet.html:77` `<tr class="hover:bg-slate-50">` | кнопка «Открыть» |
| `statistics.html:58` и `:88` `<tr class="border-t border-slate-100 hover:bg-slate-50">` | ссылка на имени клиента |
| `admin_operators.html:83` `<tr class="hover:bg-slate-50">` | ссылка на имени, кнопка «Удалить» |
| `_admin_operator.html:23` строка переписки `… hover:border-blue-300 hover:bg-slate-50/60 transition-colors` | кнопка «Открыть» |

В репозитории есть оба образца кликабельной строки: `_admin_overview.html:79` (`<tr … cursor-pointer onclick="window.location=…">` — без клавиатуры) и `dashboard.html:481` (вся строка — `<button class="rp-tr">` с фокусом).

**Решение:**
- **Вариант A — убрать подсветку.** Плюс: честно, механически, без риска для кнопок «Удалить» внутри строк. Минус: в длинных таблицах глазу труднее держать строку.
- **Вариант B — сделать строку целиком ссылкой на отчёт** (для таблиц с одним очевидным адресом: `/my`, `/statistics`, `_admin_operator` строки) и убрать подсветку там, где в строке есть «Удалить» (`/analyses`, `/admin/operators`). Плюс: быстрее открывать. Минус: больше изменений, надо следить, чтобы клик по «Удалить» не открывал отчёт.

`TOUCHES-DS`: нет.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **KR-21** (hard) · judgement · источник UNSLOP.

## Вариант A — шаги

1. Удалите `hover:bg-slate-50` (и `transition-colors`, ` group`, если остаются без пары) из `class` у `tr` в `analyses.html:51`, `my_cabinet.html:77`, `statistics.html:58`, `statistics.html:88`, `admin_operators.html:83`.
2. `_admin_operator.html:23`: удалите ` hover:border-blue-300 hover:bg-slate-50/60 transition-colors`.

## Вариант B — шаги

1. Как A для `analyses.html:51` и `admin_operators.html:83`.
2. `_admin_operator.html:23` (макрос `perepiska_row`): внешний `<div …>` → `<a href="/analysis/{{ p.id }}" class="flex flex-col gap-3 md:flex-row md:items-center md:justify-between p-4 border border-slate-200 rounded-2xl hover:border-blue-300 hover:bg-slate-50/60 transition-colors">`, закрывающий `</div>` → `</a>`; внутреннюю ссылку-кнопку «Открыть» (`<a href="/analysis/{{ p.id }}" class="btn-primary …">…</a>`) замените на `<span class="btn-primary shrink-0 text-sm">Открыть <i data-lucide="arrow-right" class="w-4 h-4"></i></span>` (вложенная ссылка в ссылке недопустима). Образец — строки группы `_admin_operator.html:54` (уже `<a>` целиком).
3. `my_cabinet.html:77` и `statistics.html:58,88`: строки таблиц ссылкой не сделать без JS; добавьте к `tr` `class="… cursor-pointer" onclick="if(!event.target.closest('a,button'))location='/analysis/{{ a.id }}'"`; в первой ячейке имя оставить ссылкой (для клавиатуры). В `statistics.html` у `client_profiles` (строка 117) подсветки нет — не трогать.

## Границы

Не менять колонки, тексты, кнопки «Удалить», `_admin_overview.html:79` (там клик уже есть).

## Проверка

- A: наведение на строки перечисленных таблиц ничего не меняет; ссылки и кнопки работают.
- B: клик по пустому месту строки на `/my`, `/statistics` открывает отчёт; клик по «Удалить» на `/analyses` открывает только `confirm`; Tab по `_admin_operator` строкам — фокус на всей строке, Enter открывает отчёт.
