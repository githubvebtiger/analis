// Закреплённые заголовки таблиц при прокрутке.
// Почему не CSS sticky: таблицы обёрнуты в overflow-x-auto — такая обёртка становится scroll-контейнером
// и sticky в ней привязан к обёртке, а не к странице; при вертикальной прокрутке заголовок уезжает.
// Поэтому клон thead держится position:fixed под навигацией, пока таблица у края вьюпорта.
(function () {
    var NAV_H = 64;                        // высота site-nav (h-16)
    var holders = [];

    function sync(h) {
        var table = h._table, wrap = h._wrap, holder = h._el;
        var tw = wrap.getBoundingClientRect();
        var show = tw.top < NAV_H - 1 && tw.bottom > NAV_H + 20 && tw.height > 0 && tw.top < window.innerHeight;
        holder.classList.toggle('on', show);
        if (!show) return;
        holder.style.top = NAV_H + 'px';
        holder.style.left = tw.left + 'px';
        holder.style.width = tw.width + 'px';
    }

    document.querySelectorAll('table.data-table thead').forEach(function (thead) {
        var table = thead.parentNode;
        if (!table.tBodies.length) return;
        var wrap = table.closest('.overflow-x-auto') || table.parentNode;
        if (wrap === document.body) return;

        var holder = document.createElement('div');
        holder.className = 'sticky-thead-holder';
        holder.setAttribute('aria-hidden', 'true');
        var clone = document.createElement('table');
        clone.className = table.className.replace(/\bjs-sort\b/, '');   // сортировка — только у настоящей таблицы
        Array.prototype.slice.call(table.children).forEach(function (ch) {
            if (ch.tagName === 'COLGROUP' || ch.tagName === 'CAPTION' || ch === table.tHead) {
                clone.appendChild(ch.cloneNode(true));
            }
        });
        holder.appendChild(clone);
        document.body.appendChild(holder);

        var h = { _table: table, _wrap: wrap, _el: holder };
        holders.push(h);
        // горизонтальная прокрутка обёртки сдвигает и клон — пересинхронизируем
        wrap.addEventListener('scroll', function () { sync(h); }, { passive: true });
    });

    if (!holders.length) return;
    var raf = 0;
    window.addEventListener('scroll', function () {
        if (raf) return;
        raf = requestAnimationFrame(function () {
            raf = 0;
            holders.forEach(sync);
        });
    }, { passive: true });
    window.addEventListener('resize', function () { holders.forEach(sync); }, { passive: true });
    holders.forEach(sync);
})();