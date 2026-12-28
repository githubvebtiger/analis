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

function scan() {
  const wrappers = firstMatches(SELECTORS.bubbles, document.body, 3);
  if (!wrappers.length) return;
  const peer = interlocutorName();
  for (const el of wrappers) {
    const text = messageText(el);
    if (!text) continue;
    const h = hash(text);
    if (known.has(h)) continue;
    known.add(h);
    let side = classSide(el);
    if (!side && peer) {
      const author = normName(authorName(el));
      side = author && (author.includes(peer) || peer.includes(author)) ? 'cl' : 'op';
    }
    collected.push({side, text});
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

function updateCount() {
  if (!button) return;
  const b = button.querySelector('#analis-live-go');
  b.textContent = collected.length ? 'Анализ диалога · ' + collected.length : 'Анализ диалога';
}

function mountButton() {
  if (button) { updateCount(); return; }
  button = document.createElement('div');
  button.id = 'analis-live-btn';
  button.innerHTML = '<button id="analis-live-go" style="' +
    'position:fixed;right:18px;bottom:18px;z-index:99999;background:#2b5fea;color:#fff;' +
    'border:none;border-radius:24px;padding:10px 18px;font:600 14px system-ui;cursor:pointer;' +
    'box-shadow:0 4px 14px rgba(0,0,0,.25)">Анализ диалога</button>';
  document.body.appendChild(button);
  button.querySelector('#analis-live-go').addEventListener('click', analyze);
  updateCount();
}

function renderResult(res) {
  closePanel();
  panel = document.createElement('div');
  panel.id = 'analis-live-panel';
  panel.style.cssText = 'position:fixed;right:18px;bottom:64px;z-index:99999;max-width:420px;' +
    'background:#fff;color:#222;border-radius:12px;padding:14px;font:14px system-ui;' +
    'box-shadow:0 6px 20px rgba(0,0,0,.3);max-height:70vh;overflow:auto;';
  if (!res.ok) {
    panel.textContent = 'Ошибка: ' + (res.error || 'неизвестная');
  } else {
    const d = res.data;
    let html = '<div style="font-weight:600;margin-bottom:8px">';
    if (d.phase) html += 'Фаза: ' + d.phase + (d.phase_why ? ' — ' + d.phase_why : '');
    if (d.state) html += '<br>Состояние: ' + d.state + (d.state_why ? ' — ' + d.state_why : '');
    html += '</div>';
    if (d.signals && d.signals.length) {
      html += '<div style="margin-bottom:8px">Сигналы: ' + d.signals.map((s) => '«' + s + '»').join(', ') + '</div>';
    }
    html += '<div style="font-weight:600;margin-bottom:6px">Варианты ответа:</div>';
    (d.variants || []).forEach((v, i) => {
      html += '<div style="margin-bottom:10px"><div style="white-space:pre-wrap">' + esc(v.text) + '</div>' +
        (v.why ? '<div style="color:#777;font-size:12px">' + esc(v.why) + '</div>' : '') +
        '<button data-copy="' + i + '" style="margin-top:4px;border:1px solid #bbb;border-radius:8px;' +
        'padding:6px 12px;cursor:pointer;background:#f6f6f6">Копировать</button></div>';
    });
    html += '<button id="analis-close" style="border:1px solid #bbb;border-radius:8px;padding:6px 12px;' +
      'cursor:pointer;background:#f6f6f6">Закрыть</button>';
    panel.innerHTML = html;
    panel.querySelectorAll('[data-copy]').forEach((b) => b.addEventListener('click', () => {
      navigator.clipboard.writeText((d.variants[+b.dataset.copy] || {}).text || '');
      b.textContent = 'Скопировано ✓';
    }));
    panel.querySelector('#analis-close').addEventListener('click', closePanel);
  }
  document.body.appendChild(panel);
}

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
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
