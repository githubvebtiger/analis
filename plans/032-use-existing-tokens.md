# 032 — тень и рамка заданы числами, хотя токены есть

**Статус блокировки:** нет. Не трогает источник дизайн-системы (только использует существующие токены).
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
US-004 / DEC-4: тень у всплывающего окна оправдана (настоящий слой), но её значение придумано заново, а в base.html есть `--shadow-pop` — им пользуются остальные всплывающие окна (base.html:120, :171). Пунктир у точки «Ещё не определено» — цвет `#8A857B`, это ровно `--line-strong` (base.html:22). Важность: низкая.
```
templates/outcome_set.html:20  .st-rename-pop { … border-radius: 14px; box-shadow: 0 8px 24px rgba(15,23,42,.10); }
templates/reasons.html:16      .rs-dot.none { background: none; border: 1.5px dashed #8A857B; }
```

## 2. Цель
- `box-shadow: 0 8px 24px rgba(15,23,42,.10)` → `box-shadow: var(--shadow-pop)`
- `border: 1.5px dashed #8A857B` → `border: 1.5px dashed var(--line-strong)`

## 3. Конвенции
`templates/base.html:171` — `.pop { box-shadow: var(--shadow-pop); }`.

## 4. Шаги
1. В `outcome_set.html:20` заменить значение box-shadow.
2. В `reasons.html:16` заменить цвет пунктира.

## 5. Границы
Остальные свойства правил не менять.

## 6. Проверка
Страница набора → «Переименовать»: окно с тенью как у меню профиля. Страница причин: точка у «Ещё не определено» не изменилась визуально.
