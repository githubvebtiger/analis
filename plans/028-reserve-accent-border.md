# 028 — «Главное, что улучшить»: убрать цветную полосу слева

**Статус блокировки:** нет.
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
Правила DEC-1 и DEC-2 (hard): линию убирают, когда тот же край уже отмечен двумя другими признаками. Скруглённая плашка с цветной полосой по левому краю — один из самых узнаваемых признаков сгенерированного интерфейса. Важность: низкая.
`templates/dashboard.html:174`:
```
.rp-reserve { display: flex; gap: 14px; align-items: flex-start; margin-top: 14px; padding: 16px 18px; border-radius: 12px; background: #EEF1FC; border-left: 3px solid var(--primary); }
```
Блок уже выделен цветным фоном, иконкой и заголовком; полоса — третий признак того же.

## 2. Цель
```
.rp-reserve { display: flex; gap: 14px; align-items: flex-start; margin-top: 14px; padding: 16px 18px; border-radius: 12px; background: #EEF1FC; }
```

## 3. Конвенции репозитория
Соседние плашки «Сильные стороны» / «Что мешает результату» — фон без полос.

## 4. Шаги
1. В `templates/dashboard.html:174` удалить `border-left: 3px solid var(--primary);`.

## 5. Границы
`button.rp-tr.on { box-shadow: inset 3px 0 0 var(--primary); }` (строка 294) не трогать: это отметка выбранной строки, состояние. Иконку и тексты блока не менять.

## 6. Проверка
Отчёт со сводкой: у `.rp-reserve` `border-left-width: 0`, блок по-прежнему читается как главный совет; режим спора («Не согласен») в блоке работает.
