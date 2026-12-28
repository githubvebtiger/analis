/* Аналис: сборщик диалога VK + кнопка «Что сказать?».
 *
 * Диалог копится инкрементально: MutationObserver следит за сообщениями и дописывает только новые.
 * Кнопка «Анализ» отправляет собранный текст на сервер (через background) и показывает ответ:
 * фазу, состояние, сигналы и варианты следующего сообщения с кнопками «Копировать».
 *
 * Если VK поменяет вёрстку — правьте только SELECTORS ниже: там описано, как найти сообщения.
 * Кто автор сообщения определяется по подстрокам в классах («out»/«in» и похожие) — это самое
 * хрупкое место; при сомнении сервер всё равно видит порядок и тексты сообщений.
 */

const SELECTORS = {
  // Контейнер ленты сообщений: первый сработавший селектор побеждает
  container: ['.im-Dialog', '[class*="MessageContainer"]', '[class*="msg_container"]', '#messages'],
  // Пузыри сообщений внутри контейнера
  bubbles: ['.im-MessageBubble', '[class*="MessageBubble"]', '[class*="im-msg"]', '.msg_container'],
  // Подстроки классов: «наше» сообщение (продажник) и «чужое» (клиент)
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
  // простой хэш строки: достаточно для дедупликации Within одного диалога
  let h = 5381;
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) >>> 0;
  return h.toString(36) + ':' + s.length;
}

function normText(el) {
  const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
  return t.length > 2 && t.length < 4000 ? t : '';
}

function findContainer() {
  for (const sel of SELECTORS.container) {
    const el = document.querySelector(sel);
    if (el) return el;
  }
  return null;
}

function findBubbles(container) {
  for (const sel of SELECTORS.bubbles) {
    const list = container.querySelectorAll(sel);
    if (list.length >= 3) return Array.from(list);
  }
  return [];
}

function detectSide(el) {
  // Класс пузыря и его родителей: ищем «наше»/«чужое» по подстрокам
  let node = el;
  for (let up = 0; up < 4 && node; up++) {
    const cls = (node.className || '') + '';
    const lower = cls.toLowerCase();
    if (SELECTORS.ours.some((s) => lower.includes(s))) return 'op';
    if (SELECTORS.theirs.some((s) => lower.includes(s))) return 'cl';
    node = node.parentElement;
  }
  return '';
}

function scan() {
  const container = findContainer();
  if (!container) return;
  for (const el of findBubbles(container)) {
    const text = normText(el);
    if (!text) continue;
    const h = hash(text);
    if (known.has(h)) continue;
    known.add(h);
    collected.push({side: detectSide(el), text});
  }
  if (collected.length > MAX_MESSAGES) {
    collected = collected.slice(-MAX_MESSAGES);
    known = new Set(collected.map((m) => hash(m.text)));
  }
  save();
}

function dialogText() {
  // Пустой сборщик (вёрстка не подошла) — берём весь контейнер как есть, лучше чем ничего
  if (!collected.length) {
    const container = findContainer();
    const raw = container ? (container.innerText || '').trim() : '';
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
    }
  });
}

/* ── Кнопка и панель ответа ─────────────────────────────────────────────── */

function mountButton() {
  if (button || !findContainer()) return;
  button = document.createElement('div');
  button.id = 'analis-live-btn';
  button.innerHTML = '<button id="analis-live-go" style="' +
    'position:fixed;right:18px;bottom:18px;z-index:99999;background:#2b5fea;color:#fff;' +
    'border:none;border-radius:24px;padding:10px 18px;font:600 14px system-ui;cursor:pointer;' +
    'box-shadow:0 4px 14px rgba(0,0,0,.25)">Анализ диалога</button>';
  document.body.appendChild(button);
  button.querySelector('#analis-live-go').addEventListener('click', analyze);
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
    button.querySelector('#analis-live-go').textContent = 'Анализ диалога';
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
  const target = findContainer() || document.body;
  observer.observe(target, {childList: true, subtree: true});
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', start);
} else {
  start();
}
