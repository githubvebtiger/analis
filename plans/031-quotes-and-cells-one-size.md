# 031 — цитата в разборе набора и таблица наборов остались мелкими

**Статус блокировки:** нет. Не трогает дизайн-систему.
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
US-001 (требование владельца 2026-12-18: «слишком мелко», новые страницы — 15–16px, как «Внимание»). Ячейку исхода увеличили (цитата 17px), но рядом остались старые размеры — одна и та же цитата клиента выглядит по-разному на одной странице набора, а таблица списка наборов мельче таблицы состава. Важность: низкая.
```
templates/_set_report.html:49   .sr-quote { display: block; margin-top: 8px; padding: 6px 10px; border-left: 3px solid var(--line); background: #FAF9F6; border-radius: 0 8px 8px 0; font-size: 15px; color: #33373F; overflow-wrap: anywhere; }
templates/_outcome_styles.html:30 .oc-quote { display: block; padding: 10px 14px; border-left: 3px solid #D9D5CC; background: #FAF9F6; border-radius: 0 10px 10px 0; font-size: 17px; line-height: 1.5; color: #33373F; overflow-wrap: anywhere; }
templates/outcome_sets.html:12  .st-table td { font-size: 15px; }
templates/outcome_set.html:33   .st-table td { font-size: 16px; }
```

## 2. Цель
- `_set_report.html:49` → `.sr-quote { display: block; margin-top: 8px; padding: 10px 14px; border-left: 3px solid #D9D5CC; background: #FAF9F6; border-radius: 0 10px 10px 0; font-size: 16px; line-height: 1.5; color: #33373F; overflow-wrap: anywhere; }` (16px, а не 17: в разборе цитата вторична к пункту 16px).
- `outcome_sets.html:12` → `.st-table td { font-size: 16px; }` и следом строка `.st-table td .btn-secondary { font-size: 14px; }`.

## 3. Конвенции
Образец — `templates/outcome_set.html:33-34`.

## 4. Шаги
1. Заменить строку 49 в `_set_report.html` по цели.
2. Заменить строку 12 в `outcome_sets.html` и добавить под ней правило для кнопки.

## 5. Границы
`.cmp-quote` (страница сравнения) не трогать. `.sr-quote b` оставить.

## 6. Проверка
Список наборов при 1512px: название, состав и дата одного размера с таблицей на странице набора. Разбор набора: цитаты в колонках «Что помогло / Что помешало» с отступом 10/14px, без переноса раскладки колонок.
