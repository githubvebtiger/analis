// Команда для DevTools-консоли страницы VK (открыть диалог → F12 → Console).
// Вывод — список «сообщение-подобных» классов и сколько их на странице: по нему вписываются
// точные селекторы в SELECTORS внутри content.js.
//
// Дополнительно: пришлите HTML двух пузырей (правый клик по сообщению → Copy → Copy element):
// одного своего сообщения и одного от клиента — по ним определится, кто «наш», а кто «чужой».

(() => {
  const out = [];
  // 1) классы «сообщение-подобных» элементов
  const found = {};
  ['.im-MessageBubble', '[class*="Message"]', '[class*="msg"]', '[class*="im-"]', '[class*="bubble"]']
    .forEach(s => document.querySelectorAll(s).forEach(el => {
      const k = s + ' :: ' + (el.className || '');
      found[k] = (found[k] || 0) + 1;
    }));
  out.push('=== СООБЩЕНИЯ ===');
  out.push(Object.entries(found).map(([k, v]) => k + ' ×' + v).join('\n'));

  // 2) кандидаты в разделители дней: короткие элементы с «датой» в тексте.
  //    По ним впишем точный селектор в SELECTORS.dateSep (content.js).
  const dateRe = /^(сегодня|вчера|завтра|позавчера|\d{1,2}\s*(январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)|\d{1,2}[./]\d{1,2}([./]\d{2,4})?)\b/i;
  const seps = {};
  document.querySelectorAll('div, span, time, p').forEach(el => {
    const t = (el.textContent || '').trim();
    if (t && t.length < 40 && dateRe.test(t)) {
      const k = (el.className || '(без класса)') + ' :: ' + t;
      seps[k] = (seps[k] || 0) + 1;
    }
  });
  out.push('=== РАЗДЕЛИТЕЛИ ДАТ (кандидаты) ===');
  out.push(Object.keys(seps).length
    ? Object.entries(seps).map(([k, v]) => k + ' ×' + v).join('\n')
    : '(ничего не найдено — пришлите HTML элемента «14 октября»: правый клик → Copy element)');
  return out.join('\n\n');
})()
