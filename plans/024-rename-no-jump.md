# 024 — «Все анализы»: переименование без скачка строки

**Статус блокировки:** нет.
Канон: public-2026.11.06-1, checksum `2ff9cedd3abd8868acb8ea7c4fffa3b32cd6ed6971788ad3aca4a1a8d19ab78f`, источник UNSLOP; проверка — judgement (детекторных привязок для этого checksum нет).

## 1. Проблема
Правило ST-4 (hard): при смене состояния соседние элементы не прыгают. Важность: средняя.
`templates/analyses.html`: по клику на карандаш строка таблицы вырастает с 74.5px до 126px (замер, 1280 и 1440px), все строки ниже сдвигаются на 52px. Причина — форма переносит кнопки под поле:
```
52:  .an-title-form { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
54:  .an-title-form input[type=text] { flex: 1 1 100%; min-width: 0; }
```
а строка с собеседниками (`.an-sub`) остаётся под формой.

## 2. Цель
Форма занимает ровно место блока «название + строка собеседников» (46px): поле и кнопки в одну линию, строка `.an-sub` на время правки скрыта. Ширина первой колонки на десктопе 460px: поле ≈ 260px, «Сохранить» 99px, «Отмена» 44px.
```
        .an-title-form { display: flex; flex-wrap: nowrap; align-items: center; gap: 8px; min-height: 46px; }
        .an-title-form input[type=text] { flex: 1 1 auto; min-width: 160px; }
```

## 3. Конвенции репозитория
Скрытие через атрибут `hidden`, как уже сделано для `[data-title-view]` и `[data-title-form]` в том же скрипте (`view.hidden = true; form.hidden = false;`).

## 4. Шаги
1. В блоке `<style>` файла `templates/analyses.html` заменить два правила из раздела 1 на два правила из раздела 2 (правило `.an-title-form[hidden] { display: none; }` между ними оставить).
2. В `<script>` в конце файла, внутри `document.querySelectorAll('[data-title-edit]').forEach(function (btn) { ... })`:
   - после строки `const input = form.querySelector('input[name="title"]');` добавить `const sub = cell.querySelector('.an-sub');`
   - в функции `close` добавить в начало `if (sub) sub.hidden = false;`
   - в обработчике клика по `btn` добавить в начало `if (sub) sub.hidden = true;`

## 5. Границы
Не менять маршрут `/analysis/{id}/title`, поля формы, ширины колонок (`<colgroup>`). Мобильную вёрстку не прорабатывать.

## 6. Проверка
В браузере на `/analyses` при 1280 и 1440px: `row.getBoundingClientRect().height` до и после клика по карандашу отличается не больше чем на 1px; «Отмена» и Escape возвращают название и строку собеседников; сохранение работает. `pytest tests -q` без падений.
