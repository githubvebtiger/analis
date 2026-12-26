# 015 — Ориентир `<main>` в общем макете

**Статус блокировки:** нет `REQUIRES-APPROVAL`. `TOUCHES-DS`: каркас страницы в `templates/base.html`.
**Канон:** public-2026.10.14-1 · checksum `8e7ed6f1…ebcaf8` · канон-правила нет; детектор **B-8a** (×9, unbound) · judgement (доступность) · источник UNSLOP detector.

## Проблема

`base.html:380` оборачивает контент в `<div class="…">{% block content %}{% endblock %}</div>`. У `/statistics`, `/analyses`, `/my`, `/upload`, `/settings`, `/methodology`, `/admin/operators`, `/admin/scripts`, `/login` нет ориентира `main` — скринридер не может перейти к содержимому. При этом два шаблона ставят свой `<main>` внутрь: `dashboard.html:451` `<main class="rp-stack-main">`, `admin.html:60` `<main class="min-w-0">`.

## Цель

Один `<main>` на странице — в `base.html`; вложенные `main` заменены на `div`.

## Шаги

1. `base.html:380-382`: `<div class="{% if is_auth_page %}…{% endif %}">` → `<main class="{% if is_auth_page %}…{% endif %}">` и закрывающий `</div>` (строка 382, сразу после `{% block content %}{% endblock %}`) → `</main>`. Значение `class` не менять.
2. `dashboard.html:451`: `<main class="rp-stack-main">` → `<div class="rp-stack-main">`; парный `</main>` (строка ~634, перед `</div>` и `{% if analysis.results %}<script>`) → `</div>`.
3. `admin.html:60`: `<main class="min-w-0">` → `<div class="min-w-0">`; `admin.html:62` `</main>` → `</div>`.
4. `grep -c "<main" templates/*.html` → `1` только у `base.html`.

## Границы

Стили не трогать (`.rp-stack-main` — класс, не тег).

## Проверка

На любой странице `document.querySelectorAll('main').length === 1`; вёрстка отчёта и админки не сдвинулась (сравнить скриншоты до/после).
