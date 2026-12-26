# 011 — Индикатор у раскрывающегося меню «Выдержка PDF»

**Статус блокировки:** нет `REQUIRES-APPROVAL`, нет `TOUCHES-DS`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **J-12** (hard) · judgement · источник UNSLOP.

## Проблема

`templates/dashboard.html:428-429`:
```html
<details class="relative digest-menu">
    <summary class="btn-secondary list-none cursor-pointer"><i data-lucide="file-down" class="w-4 h-4"></i><span>Выдержка PDF</span></summary>
```
Стандартный маркер убран (`list-none`), а шеврона нет: кнопка выглядит как прямое скачивание, хотя открывает меню из двух вариантов.

## Цель

Шеврон справа, поворачивается на 180° при открытии — так же, как у раскрывашек отчёта (`dashboard.html:219-220`: `.rp-full summary .chev { transition: transform .15s ease; display: inline-flex; }`, `.rp-full[open] summary .chev { transform: rotate(180deg); }`).

## Шаги

1. В `summary` после `<span>Выдержка PDF</span>` добавьте `<span class="chev" aria-hidden="true"><i data-lucide="chevron-down" class="w-4 h-4"></i></span>`.
2. В `<style>` `dashboard.html` рядом с правилами `.rp-full summary .chev` добавьте:
   ```css
   .digest-menu summary::-webkit-details-marker { display: none; }
   .digest-menu .chev { display: inline-flex; transition: transform .15s ease; }
   .digest-menu[open] .chev { transform: rotate(180deg); }
   ```

## Границы

Не менять пункты меню, ссылки, поведение закрытия.

## Проверка

Отчёт продажника (`cur_stage == 2`): у «Выдержка PDF» справа шеврон вниз; клик — меню открыто, шеврон вверх; второй клик — закрыто. В Safari нет второго треугольника-маркера.
