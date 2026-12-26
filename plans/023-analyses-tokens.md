# 023 — «Все анализы»: цвета из токенов вместо холодных hex

**Статус блокировки:** нет. Не REQUIRES-APPROVAL, не TOUCHES-DS (используются уже существующие токены из `templates/base.html`).
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
Правила: DEC-6 (hard) — приглушённый текст не ниже 4.5:1; US-004/US-008 — не заводить параллельные значения рядом с дизайн-системой (план 022 уже убирал холодные hex); KR-10 (hard) — нажатие кнопки даёт `scale(0.96)`. Важность: средняя.

Файл `templates/analyses.html`, блок `<style>` в начале `{% block content %}`. Сейчас:
```
36:  .an-month-head span { font-size: 13px; color: #6B7280; }
46:  .an-name a.untitled { font-weight: 500; color: #6B7280; }
47:  .an-edit { all: unset; cursor: pointer; display: inline-flex; padding: 5px; border-radius: 6px; color: #9CA3AF; flex: none; }
48:  .an-edit:hover { color: #1F2937; background: #F1F0EC; }
49:  .an-edit:focus-visible { outline: 2px solid #2563EB; outline-offset: 1px; }
50:  .an-sub { font-size: 12px; color: #6B7280; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
54:  .an-cancel { all: unset; cursor: pointer; font-size: 12px; color: #6B7280; }
55:  .an-cancel:hover { color: #1F2937; text-decoration: underline; }
```
Замер в браузере (1280px): счётчик месяца `.an-month-head span` — 4.39:1 на фоне страницы `#F5F4F0` (нужно 4.5:1); иконка-карандаш `.an-edit` — 2.54:1 на белом (для элемента управления нужно 3:1). У `.an-edit` и `.an-cancel` из-за `all: unset` нет отклика на нажатие.

## 2. Цель
| Было | Стало |
|---|---|
| `#6B7280` (4 места: строки 36, 46, 50, 54) | `var(--muted)` |
| `#9CA3AF` (строка 47) | `var(--muted)` |
| `#1F2937` (строки 48, 55) | `var(--ink)` |
| `#F1F0EC` (строка 48) | `#EFEDE7` |
| `#2563EB` (строка 49) | `var(--primary)` |

Добавить после строки 49 одну строку:
```
        .an-edit:active, .an-cancel:active { transform: scale(.96); }
```

## 3. Конвенции репозитория
Токены объявлены в `templates/base.html:15-23` (`--primary`, `--ink`, `--muted`). Тёплый фон наведения — `#EFEDE7`, пример: `templates/dashboard.html:119` `.btn-ghost:hover { background: #EFEDE7; color: var(--ink); }`. Нажатие: `templates/base.html:99` `.btn-primary:active, .btn-secondary:active { transform: scale(.96); }`.

## 4. Шаги
1. Открыть `templates/analyses.html`, найти блок `<style>` (первые ~60 строк).
2. Заменить значения по таблице выше — только внутри этого блока `<style>`.
3. Добавить строку `:active` после правила `.an-edit:focus-visible`.
4. Tailwind-классы не менялись — `deploy/build_css.sh` не нужен. Шаблоны подхватываются без рестарта.

## 5. Границы
Не трогать разметку таблицы, JS, другие шаблоны и `static/app.css`. Размеры шрифта не менять.

## 6. Проверка
- `grep -n "#6B7280\|#9CA3AF\|#1F2937\|#F1F0EC\|#2563EB" templates/analyses.html` — пусто.
- В браузере на `/analyses`: `getComputedStyle` у `.an-month-head span` и `.an-edit` даёт `rgb(91, 96, 107)`; контраст счётчика месяца ≥ 4.5:1, карандаша ≥ 3:1.
- `venv/bin/python -m pytest tests -q` — без падений.
