// Закреплённые заголовки таблиц при прокрутке.
// Почему не CSS sticky: таблицы обёрнуты в overflow-x-auto — такая обёртка становится scroll-контейнером
// и sticky в ней привязан к обёртке, а не к странице; при вертикальной прокрутке заголовок уезжает.
// Поэтому клон thead держится position:fixed под навигацией, пока таблица у края вьюпорта.
(function () {
    var NAV_H = 64;                        // высота site-nav (h-16)
    var holders = [];
    var sub = document.querySelector('.sb-nav');   // закреплённое меню разделов (страница продажника) — шапка встаёт под ним

    function edge() {
        if (!sub || getComputedStyle(sub).position !== 'sticky') return NAV_H;
        return Math.max(NAV_H, Math.round(sub.getBoundingClientRect().bottom));
    }

    function sync(h) {
        var table = h._table, wrap = h._wrap, holder = h._el;
        var tw = wrap.getBoundingClientRect();
        var top = edge();
        // под шапкой должна помещаться хотя бы строка: иначе клон накрывает заголовок следующего раздела
        // по вертикали — сама таблица, а не обёртка: в одной обёртке бывает и вторая, свёрнутая в details
        var tr = table.getBoundingClientRect();
        var show = tr.top < top - 1 && tr.bottom > top + table.tHead.offsetHeight + 24 && tr.height > 0
            && !table.closest('details:not([open])');
        holder.classList.toggle('on', show);
        if (!show) return;
        holder.style.top = top + 'px';
        // видимая часть таблицы: обёртка обрезает, внутри клон сдвинут на горизонтальную прокрутку
        var left = Math.max(tw.left, tr.left), right = Math.min(tw.right, tr.right);
        holder.style.left = left + 'px';
        holder.style.width = Math.max(0, right - left) + 'px';
        h._clone.style.width = tr.width + 'px';
        h._clone.style.marginLeft = (tr.left - left) + 'px';
        if (h._w !== tr.width) {               // ширины столбцов — с настоящей шапки
            h._w = tr.width;
            var a = table.tHead.querySelectorAll('th'), b = h._clone.tHead.querySelectorAll('th');
            for (var i = 0; i < b.length && i < a.length; i++) b[i].style.width = a[i].getBoundingClientRect().width + 'px';
        }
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
        clone.style.margin = '0';
        clone.className = table.className.replace(/\bjs-sort\b/, '');   // сортировка — только у настоящей таблицы
        Array.prototype.slice.call(table.children).forEach(function (ch) {
            if (ch.tagName === 'COLGROUP' || ch.tagName === 'CAPTION' || ch === table.tHead) {
                clone.appendChild(ch.cloneNode(true));
            }
        });
        holder.appendChild(clone);
        document.body.appendChild(holder);

        var h = { _table: table, _wrap: wrap, _el: holder, _clone: clone };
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