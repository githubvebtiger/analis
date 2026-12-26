# 025 — кнопки ИИ без «искр»

**Статус блокировки:** нет.
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
Правило ST-2 (hard): действие ИИ называется тем, что оно делает; искра/звёздочка как общий знак «тут ИИ» — находка. Подписи кнопок уже называют действие, лишняя только иконка. Важность: низкая.
```
templates/_ai_group.html:302   <i data-lucide="sparkles" class="w-4 h-4"></i><span>Собрать сводку</span>
templates/_ai_panel.html:37    <i data-lucide="sparkles" class="w-4 h-4"></i><span>Сгенерировать разбор</span>
templates/attention.html:97    <span class="empty-ic"><i data-lucide="sparkles" class="w-6 h-6"></i></span>   (пустое состояние «Пока нет разборов ИИ»)
```

## 2. Цель
| Место | Было | Стало |
|---|---|---|
| `_ai_group.html:302` | `data-lucide="sparkles"` | `data-lucide="clipboard-list"` |
| `_ai_panel.html:37` | `data-lucide="sparkles"` | `data-lucide="file-search"` |
| `attention.html:97` | `data-lucide="sparkles"` | `data-lucide="inbox"` |

## 3. Конвенции репозитория
Иконки — только из Lucide (`static/vendor/lucide.min.js`, все три имени в сборке есть). Пустые состояния уже используют `inbox`: `templates/analyses.html` («Нет сохранённых анализов»).

## 4. Шаги
1. В каждой из трёх строк заменить значение атрибута `data-lucide` по таблице. Классы размеров не менять.

## 5. Границы
Тексты кнопок, формы и атрибуты `data-ai-*` не трогать. Иконки `refresh-cw` у «Повторить» и «Пересоздать» оставить.

## 6. Проверка
`grep -rn "sparkles" templates/` — пусто. Открыть отчёт загрузки без сводки (кнопка «Собрать сводку») и страницу «Внимание» без разборов — иконки отрисованы, не пустые квадраты. `pytest tests -q`.
