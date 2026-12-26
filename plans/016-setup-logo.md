# 016 — Экран установки: настоящий логотип вместо градиентной плитки

**Статус блокировки:** нет `REQUIRES-APPROVAL`, нет `TOUCHES-DS`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · **DEC-9** (hard) · judgement · источник UNSLOP.

## Проблема

`setup.html:8-10`:
```html
<div class="w-10 h-10 rounded-2xl flex items-center justify-center shadow-inner" style="background: linear-gradient(135deg,#3b82f6,#1d4ed8)">
    <i data-lucide="bar-chart-3" class="w-5 h-5 text-white"></i>
</div>
```
Сине-голубой градиент не из DS (акцент DS — `--primary: #2747C9`, градиентов нет), иконка из библиотеки вместо логотипа. На входе (`login.html:9`) и в шапке (`base.html:243`) стоит `static/logo.svg`.

## Цель / соглашение

Как на `login.html:9`: `<img src="/static/logo.svg" width="44" height="44" alt="" class="w-11 h-11">`.

## Шаги

1. Замените три строки `setup.html:8-10` на `<img src="/static/logo.svg" width="44" height="44" alt="" class="w-11 h-11">`.

## Границы

Остальную разметку `setup.html` не трогать (фон и карточка — план 020).

## Проверка

`/setup` (доступен, пока нет администратора; иначе — временно отрисовать шаблон локально): шапка «логотип + Analis» совпадает с `/login`.
