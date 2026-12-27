// Сортировка таблиц по клику на заголовок (на клиенте) — для table.js-sort.
// th[data-sort]: "num" — по числу из data-v ячейки, "key" — по строке из data-v (даты ISO), "text" — по тексту.
// Пустые значения всегда в конце.
document.querySelectorAll('table.js-sort').forEach(function (table) {
    if (table.dataset.sortReady) return;    // скрипт может загрузиться дважды (base + страница) — второй раз не привязываем
    table.dataset.sortReady = '1';
    var ths = table.querySelectorAll('th[data-sort]');
    ths.forEach(function (th) {
        th.setAttribute('aria-sort', 'none');
        th.title = (th.title ? th.title + '. ' : '') + 'Нажмите, чтобы отсортировать';
        th.insertAdjacentHTML('beforeend', '<span class="st-arrow" aria-hidden="true"></span>');
        th.addEventListener('click', function () {
            var dir = th.getAttribute('aria-sort') === 'ascending' ? -1 : 1;
            ths.forEach(function (o) { o.setAttribute('aria-sort', 'none'); o.querySelector('.st-arrow').textContent = ''; });
            th.setAttribute('aria-sort', dir === 1 ? 'ascending' : 'descending');
            th.querySelector('.st-arrow').textContent = dir === 1 ? '↑' : '↓';
            var idx = Array.prototype.indexOf.call(th.parentNode.children, th);
            var mode = th.dataset.sort;
            var tbody = table.tBodies[0];
            var rows = Array.prototype.slice.call(tbody.rows);
            rows.sort(function (a, b) {
                var ca = a.cells[idx], cb = b.cells[idx];
                var va = mode === 'text' ? ca.textContent.trim().toLowerCase() : (ca.dataset.v || '');
                var vb = mode === 'text' ? cb.textContent.trim().toLowerCase() : (cb.dataset.v || '');
                var ea = va === '' || va === '—', eb = vb === '' || vb === '—';
                if (ea || eb) return ea === eb ? 0 : (ea ? 1 : -1);
                if (mode === 'num') return (parseFloat(va) - parseFloat(vb)) * dir;
                return va.localeCompare(vb, 'ru') * dir;
            });
            rows.forEach(function (r) { tbody.appendChild(r); });
        });
    });
});
