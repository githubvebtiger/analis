/* Автохват ссылки доступа (тестовый режим).
 * Открыли ссылку-пропуск вида …/a/<код>/ на сайте — код сам сохраняется в расширение,
 * копировать его в попап каждый раз не нужно. Показываем короткое подтверждение на странице. */
(function () {
  const m = location.pathname.match(/^\/a\/([^/?#\s]+)/);
  if (!m) return;
  const code = m[1];
  chrome.storage.local.set({agentKey: code}, () => {
    const toast = document.createElement('div');
    toast.textContent = 'Код доступа сохранён в расширении ✓';
    toast.style.cssText = 'position:fixed;left:18px;bottom:18px;z-index:99999;background:#0F5C45;' +
      'color:#fff;padding:10px 16px;border-radius:10px;font:500 13px system-ui,sans-serif;' +
      'box-shadow:0 6px 18px rgba(2,6,23,.25)';
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 4000);
  });
})();