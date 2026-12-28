/* Аналис: сборщик диалога VK + кнопка «Анализ диалога».
 *
 * Диалог копится инкрементально: MutationObserver следит за сообщениями и дописывает только новые.
 * Кнопка отправляет собранный текст на сервер (через background) и показывает ответ:
 * фазу, состояние, сигналы и варианты следующего сообщения с кнопками «Копировать».
 *
 * Вёрстка (проверено 28.12.2026, новый интерфейс VK, классы ConvoMessage*):
 *   сообщение      — .ConvoMessageWithoutBubble__wrapper (обёртка строки)
 *   текст          — .ConvoMessageWithoutBubble__text / .MessageText
 *   автор          — .ConvoMessageHeader__authorLink (имя автора сообщения)
 *   дата/статус    — .ConvoMessageInfoWithoutBubbles__date (не нужен, игнорируем)
 * Если VK поменяет вёрстку — правьте только SELECTORS ниже.
 *
 * Кто автор («наш» продажник или «клиент»): в новой вёрстке класса out/in нет, поэтому
 * имя из authorLink сверяется с именем собеседника со страницы (заголовок вкладки / шапка
 * диалога). Совпало — это клиент, не совпало — это оператор. Имя не распознано — сторона
 * остаётся пустой: сервер всё равно видит порядок и тексты сообщений.
 */

// Маркер инжекта: если строка появилась в консоли страницы VK — расширение дошло до страницы
console.log('[analis] live-assist v' + chrome.runtime.getManifest().version + ' — инжект на странице');

const SELECTORS = {
  // Обёртки сообщений: первый сработавший селектор побеждает (новый интерфейс → старый)
  bubbles: [
    '[class*="ConvoMessageWithoutBubble__wrapper"]',
    '[class*="ConvoMessage"][class*="wrapper"]',
    '.im-MessageBubble',
    '[class*="MessageBubble"]',
    '[class*="im-msg"]',
  ],
  // Текст сообщения внутри обёртки
  text: ['.ConvoMessageWithoutBubble__text', '.MessageText', '[class*="MessageText"]', '[class*="__text"]'],
  // Имя автора сообщения
  author: ['.ConvoMessageHeader__authorLink', '[class*="authorLink"]', '.im-msg-chat'],
  // Шапка диалога: имя собеседника (запасной источник после document.title)
  header: ['.ConversationHeader', '[class*="DialogHeader"]', '.im-DialogChatHeader', '[class*="messHeader"]'],
  // Контейнер ленты (нужен только для запасного пути «весь текст подряд»)
  container: ['.im-Dialog', '[class*="MessageContainer"]', '[class*="msg_container"]', '#messages'],
  // Подстроки классов «наше»/«чужое» — для старого интерфейса VK
  ours: ['im-msg-out', 'msg-out', 'message--out', 'outgoing', 'sent'],
  theirs: ['im-msg-in', 'msg-in', 'message--in', 'incoming'],
};

const MAX_MESSAGES = 400;          // хвост диалога, который храним и отправляем
const RESCAN_DEBOUNCE_MS = 800;

let collected = [];                // [{side: 'op'|'cl'|'', text}]
let known = new Set();             // хэши уже собранных сообщений (от дублей при перерисовке)
let dialogKey = '';                // ключ хранилища: страница диалога
let panel = null;                  // элемент панели ответа
let button = null;

function hash(s) {
  let h = 5381;
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) >>> 0;
  return h.toString(36) + ':' + s.length;
}

function norm(s) {
  return (s || '').replace(/\s+/g, ' ').trim();
}

function normName(s) {
  return norm(s).toLowerCase().replace(/ё/g, 'е');
}

function firstMatch(selectors, root) {
  for (const sel of selectors) {
    const el = root.querySelector(sel);
    if (el) return el;
  }
  return null;
}

function firstMatches(selectors, root, min) {
  for (const sel of selectors) {
    const list = Array.from(root.querySelectorAll(sel));
    if (list.length >= min) return list;
  }
  return [];
}

/* ── Кто собеседник: заголовок вкладки или шапка диалога ─────────────────── */

function interlocutorName() {
  // VK: «Иван Петров — Сообщения | VK» / «Название сообщества | VK» и похожие варианты
  const title = norm(document.title || '');
  const cleaned = title.replace(/\s*\|\s*VK\s*$/i, '').replace(/\s*\|\s*В Контакте\s*$/i, '');
  const parts = cleaned.split(/\s+[—|]\s+/);
  if (parts.length > 1 && parts[0].length > 2) return normName(parts[0]);
  const header = firstMatch(SELECTORS.header, document.body);
  const hText = header ? norm(header.innerText || '') : '';
  const firstLine = hText.split('\n')[0] || '';
  return firstLine.length > 2 && firstLine.length < 60 ? normName(firstLine) : '';
}

/* ── Сбор сообщений ──────────────────────────────────────────────────────── */

function messageText(wrapper) {
  const el = firstMatch(SELECTORS.text, wrapper);
  const t = el ? norm(el.innerText || '') : norm(wrapper.innerText || '');
  return t.length > 2 && t.length < 4000 ? t : '';
}

function authorName(wrapper) {
  const el = firstMatch(SELECTORS.author, wrapper);
  const t = el ? norm(el.innerText || '') : '';
  return t.length > 1 && t.length < 60 ? t : '';
}

function classSide(wrapper) {
  // Старый интерфейс: «наше»/«чужое» по подстрокам в классах
  let node = wrapper;
  for (let up = 0; up < 4 && node; up++) {
    const lower = ((node.className || '') + '').toLowerCase();
    if (SELECTORS.ours.some((s) => lower.includes(s))) return 'op';
    if (SELECTORS.theirs.some((s) => lower.includes(s))) return 'cl';
    node = node.parentElement;
  }
  return '';
}

function toMsg(el, text, peer) {
  let side = classSide(el);
  if (!side && peer) {
    const author = normName(authorName(el));
    side = author && (author.includes(peer) || peer.includes(author)) ? 'cl' : 'op';
  }
  return {side, text};
}

function scan() {
  const wrappers = firstMatches(SELECTORS.bubbles, document.body, 3);
  if (!wrappers.length) return;
  const peer = interlocutorName();
  // ВК рисует диалог «окном»: при прокрутке вверх сверху появляются СТАРЫЕ сообщения.
  // Поэтому свежие вставляем не в конец, а по позиции: выше уже собранного — в начало,
  // ниже — в конец. Иначе после прокрутки порядок диалога ломается.
  const fresh = [];
  let firstKnownEl = null;
  for (const el of wrappers) {
    const text = messageText(el);
    if (!text) continue;
    const h = hash(text);
    if (known.has(h)) {
      if (firstKnownEl === null) firstKnownEl = el;
      continue;
    }
    known.add(h);
    fresh.push({el, msg: toMsg(el, text, peer)});
  }
  if (!fresh.length) { save(); updateCount(); return; }
  if (firstKnownEl === null) {
    // первая сборка — всё подряд, порядок как в DOM
    collected.push(...fresh.map((f) => f.msg));
  } else {
    const top = [], bottom = [];
    for (const f of fresh) {
      const above = (f.el.compareDocumentPosition(firstKnownEl) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
      (above ? top : bottom).push(f.msg);
    }
    collected.unshift(...top);
    collected.push(...bottom);
  }
  if (collected.length > MAX_MESSAGES) {
    collected = collected.slice(-MAX_MESSAGES);
    known = new Set(collected.map((m) => hash(m.text)));
  }
  save();
  updateCount();
}

function dialogText() {
  // Пустой сборщик (вёрстка не подошла) — берём весь контейнер как есть, лучше чем ничего
  if (!collected.length) {
    const container = firstMatch(SELECTORS.container, document.body);
    const raw = container ? norm(container.innerText || '') : '';
    return raw.length >= 20 ? raw : '';
  }
  return collected.map((m) => {
    const who = m.side === 'op' ? 'Оператор: ' : m.side === 'cl' ? 'Клиент: ' : '';
    return who + m.text;
  }).join('\n');
}

function save() {
  if (!dialogKey) return;
  chrome.storage.local.set({['dialog:' + dialogKey]: {messages: collected}});
}

function restore() {
  dialogKey = location.pathname + location.search;
  chrome.storage.local.get(['dialog:' + dialogKey], (data) => {
    const rec = data['dialog:' + dialogKey];
    if (rec && Array.isArray(rec.messages)) {
      collected = rec.messages.slice(-MAX_MESSAGES);
      known = new Set(collected.map((m) => hash(m.text)));
      updateCount();
    }
  });
}

/* ── Кнопка и панель ответа ─────────────────────────────────────────────── */

const STATE_COLORS = {
  'тёплый': '#1a7f37', 'застрял': '#b45309', 'сложный': '#b91c1c',
  'остывает': '#6b7280', 'новый': '#2b5fea',
};

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function pill(text, color) {
  return '<span style="display:inline-block;padding:3px 10px;border-radius:12px;margin-right:6px;' +
    'background:' + color + '14;color:' + color + ';border:1px solid ' + color + '55;' +
    'font-weight:600;font-size:12px">' + esc(text) + '</span>';
}

function updateCount() {
  if (!button) return;
  const b = button.querySelector('#analis-live-go');
  b.textContent = collected.length
    ? '🧠 Анализ диалога · ' + collected.length
    : '🧠 Анализ диалога';
}

function mountButton() {
  if (button) { updateCount(); return; }
  button = document.createElement('div');
  button.id = 'analis-live-btn';
  button.innerHTML = '<button id="analis-live-go" style="' +
    'position:fixed;right:18px;bottom:18px;z-index:99999;' +
    'background:linear-gradient(135deg,#3b6fe6,#1e40af);color:#fff;' +
    'border:none;border-radius:26px;padding:11px 20px;font:600 14px system-ui;cursor:pointer;' +
    'box-shadow:0 6px 18px rgba(30,64,175,.45);transition:transform .15s">🧠 Анализ диалога</button>';
  document.body.appendChild(button);
  const b = button.querySelector('#analis-live-go');
  b.title = 'Analis live-assist v' + chrome.runtime.getManifest().version;
  b.addEventListener('click', analyze);
  b.addEventListener('mouseenter', () => { b.style.transform = 'scale(1.05)'; });
  b.addEventListener('mouseleave', () => { b.style.transform = ''; });
  updateCount();
}

function renderResult(res) {
  closePanel();
  panel = document.createElement('div');
  panel.id = 'analis-live-panel';
  panel.style.cssText = 'position:fixed;right:18px;bottom:66px;z-index:99999;width:400px;' +
    'background:#fff;color:#1f2937;border-radius:14px;padding:16px;font:14px system-ui;line-height:1.45;' +
    'box-shadow:0 10px 32px rgba(0,0,0,.28);border:1px solid #e5e7eb;max-height:75vh;overflow:auto;';
  let html = '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px">' +
    '<div style="font-weight:700;font-size:15px">Разбор диалога</div>' +
    '<button id="analis-close" style="border:none;background:none;color:#9ca3af;cursor:pointer;font-size:13px">Закрыть ✕</button></div>';
  if (!res.ok) {
    html += '<div style="background:#fdecea;border:1px solid #f5c2c0;border-radius:10px;padding:10px;color:#b91c1c">' +
      esc(res.error || 'неизвестная ошибка') + '</div>';
  } else {
    const d = res.data;
    let badges = '';
    if (d.phase) badges += pill('Фаза ' + d.phase, '#2b5fea');
    if (d.state) badges += pill(d.state, STATE_COLORS[d.state] || '#2b5fea');
    if (badges) html += '<div style="margin-bottom:8px">' + badges + '</div>';
    if (d.phase_why) html += '<div style="color:#6b7280;margin-bottom:4px;font-size:13px">' + esc(d.phase_why) + '</div>';
    if (d.state_why) html += '<div style="color:#6b7280;margin-bottom:4px;font-size:13px">' + esc(d.state_why) + '</div>';
    if (d.anchor) html += '<div style="color:#6b7280;margin-bottom:8px;font-size:13px">Отвечаем на: «' + esc(d.anchor) + '»</div>';
    if (d.signals && d.signals.length) {
      html += '<div style="margin-bottom:10px"><div style="font-weight:600;margin-bottom:5px;font-size:13px">Сигналы клиента</div>' +
        d.signals.map((s) => '<span style="display:inline-block;margin:2px 6px 2px 0;padding:3px 9px;border-radius:9px;' +
          'background:#f3f4f6;border:1px solid #e5e7eb;font-size:12px">' + esc(s) + '</span>').join('') + '</div>';
    }
    html += '<div style="font-weight:600;margin-bottom:6px;font-size:13px">Варианты ответа</div>';
    (d.variants || []).forEach((v, i) => {
      html += '<div style="background:#f8fafc;border:1px solid #e5e7eb;border-radius:10px;padding:10px;margin-bottom:8px">' +
        '<div style="font-weight:700;font-size:11px;color:#2b5fea;margin-bottom:4px;text-transform:uppercase;letter-spacing:.4px">Вариант ' + (i + 1) + '</div>' +
        '<div style="white-space:pre-wrap;margin-bottom:4px">' + esc(v.text) + '</div>' +
        (v.why ? '<div style="color:#6b7280;font-size:12px;margin-bottom:6px">' + esc(v.why) + '</div>' : '') +
        '<button data-copy="' + i + '" style="border:1px solid #d0d7de;border-radius:8px;padding:6px 12px;' +
        'cursor:pointer;background:#fff;font-size:12px;font-weight:500">📋 Копировать</button></div>';
    });
  }
  panel.innerHTML = html;
  const d = res.ok ? res.data : null;
  panel.querySelectorAll('[data-copy]').forEach((b) => b.addEventListener('click', () => {
    navigator.clipboard.writeText((d.variants[+b.dataset.copy] || {}).text || '');
    b.textContent = 'Скопировано ✓';
  }));
  panel.querySelector('#analis-close').addEventListener('click', closePanel);
  document.body.appendChild(panel);
}

function closePanel() {
  if (panel) { panel.remove(); panel = null; }
}

function analyze() {
  const text = dialogText();
  if (!text) {
    renderResult({ok: false, error: 'Не удалось собрать диалог. Если вёрстка VK изменилась — ' +
      'поправьте SELECTORS в content.js или вставьте текст вручную во всплывающем окне расширения.'});
    return;
  }
  button.querySelector('#analis-live-go').textContent = 'Анализирую…';
  chrome.runtime.sendMessage({type: 'analyze', text}, (res) => {
    updateCount();
    if (chrome.runtime.lastError) {
      renderResult({ok: false, error: 'Расширение не ответило: ' + chrome.runtime.lastError.message});
      return;
    }
    renderResult(res || {ok: false, error: 'пустой ответ'});
  });
}

/* ── Наблюдение за новыми сообщениями ───────────────────────────────────── */

let debounceTimer = null;
const observer = new MutationObserver(() => {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => { scan(); mountButton(); }, RESCAN_DEBOUNCE_MS);
});

function start() {
  restore();
  scan();
  mountButton();
  observer.observe(document.body, {childList: true, subtree: true});
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', start);
} else {
  start();
}
