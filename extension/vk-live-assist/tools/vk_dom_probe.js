// Команда для DevTools-консоли страницы VK (открыть диалог → F12 → Console).
// Вывод — список «сообщение-подобных» классов и сколько их на странице: по нему вписываются
// точные селекторы в SELECTORS внутри content.js.
//
// Дополнительно: пришлите HTML двух пузырей (правый клик по сообщению → Copy → Copy element):
// одного своего сообщения и одного от клиента — по ним определится, кто «наш», а кто «чужой».

(() => {
  const found = {};
  ['.im-MessageBubble', '[class*="Message"]', '[class*="msg"]', '[class*="im-"]', '[class*="bubble"]']
    .forEach(s => document.querySelectorAll(s).forEach(el => {
      const k = s + ' :: ' + (el.className || '');
      found[k] = (found[k] || 0) + 1;
    }));
  return Object.entries(found).map(([k, v]) => k + ' ×' + v).join('\n');
})()
