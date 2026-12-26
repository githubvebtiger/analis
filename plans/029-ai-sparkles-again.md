# 029 — снова «искры» на кнопках ИИ (наборы и сравнение)

**Статус блокировки:** нет. Не трогает дизайн-систему.
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
ST-2 (hard): действие ИИ называется тем, что делает; искра как общий знак «тут ИИ» — находка. В плане 025 (выполнен 2026-11-23, решение владельца) искры уже убраны со всех кнопок ИИ; новые страницы вернули их. Важность: средняя (повтор уже исправленного).
```
templates/_set_report.html:17   <button type="submit" class="{{ cls }}"><i data-lucide="sparkles" class="w-4 h-4"></i><span>{{ label }}</span></button>
templates/_set_report.html:108  <button type="button" class="{{ 'btn-secondary' if latest_report else 'btn-primary' }} sr-off" disabled aria-disabled="true"><i data-lucide="sparkles" class="w-4 h-4"></i><span>{{ label }}</span></button>
templates/compare.html:289      <button type="submit" class="btn-primary"><i data-lucide="sparkles" class="w-4 h-4"></i><span>Сравнить с помощью ИИ</span></button>
```

## 2. Цель
| Место | Было | Стало |
|---|---|---|
| `_set_report.html:17` | `data-lucide="sparkles"` | `data-lucide="layers"` |
| `_set_report.html:108` | `data-lucide="sparkles"` | `data-lucide="layers"` |
| `compare.html:289` | `data-lucide="sparkles"` | `data-lucide="git-compare"` |

## 3. Конвенции
Иконки только Lucide (`static/vendor/lucide.min.js`; `Layers` и `GitCompare` в сборке есть). Образец — `templates/_ai_panel.html:37` (`file-search` у «Сгенерировать разбор»).

## 4. Шаги
1. В трёх строках заменить значение `data-lucide` по таблице. Классы не менять.

## 5. Границы
Подписи кнопок, формы, `data-confirm` не трогать. Шаблоны подхватываются без рестарта.

## 6. Проверка
`grep -rn "sparkles" templates/` — пусто. Открыть страницу набора (кнопка «Разобрать набор») и сравнение двух переписок — иконки нарисованы, не пустые места. `venv/bin/python -m pytest -q tests/test_outcomes.py`.
