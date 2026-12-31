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
  // Дата/время сообщения («сегодня в 14:32», «вчера», «22 декабря») — для контекста и порядка
  date: ['.ConvoMessageInfoWithoutBubbles__date', '[class*="MessageInfo"][class*="date"]', '[class*="__date"]', '[class*="date"]'],
  // Разделители дней между сообщениями («14 октября», «сегодня», «вчера») — отдельный элемент,
  // не часть обёртки. По ним проставляем дату каждой реплике, иначе дни сливаются в «скопом».
  dateSep: [
    '[class*="ConvoDateSeparator"]', '[class*="DateSeparator"]', '[class*="date-separator"]',
    '[class*="DateDivider"]', '[class*="ConvoDate"]', '[class*="DateLayer"]', '.im-date',
  ],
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
let lastPeer = '';                 // последнее имя собеседника — ловим переключение на другой диалог
let lastUrl = '';                  // последний URL страницы — ловим переключение и уход по смене адреса (SPA)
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

/* ── Стабильный ключ хранилища ─────────────────────────────────────────────
 * У ВК query-параметры страницы меняются от визита к визиту, поэтому «pathname+search»
 * — плохой ключ: после перезагрузки профиль и диалог «теряются» под новым ключом.
 * Ключ = путь страницы + имя собеседника (из заголовка вкладки); имя подтянется,
 * когда страница догрузится (ensureDialogKey пересоберёт ключ и перенесёт данные). */
function stableDialogKey() {
  const peer = interlocutorName();
  return location.pathname + (peer ? '|' + peer : location.search);
}

function ensureDialogKey(peer) {
  const want = location.pathname + (peer ? '|' + peer : location.search);
  if (!dialogKey || want === dialogKey) return;
  const have = dialogKey;
  // переносим собранный диалог под новый стабильный ключ
  chrome.storage.local.get('dialog:' + have, (data) => {
    if (data['dialog:' + have]) {
      chrome.storage.local.set({['dialog:' + want]: data['dialog:' + have]});
      chrome.storage.local.remove('dialog:' + have);
    }
  });
  dialogKey = want;
}

/* Переключение на другой диалог без перезагрузки (ВК — SPA): сохраняем текущий
 * диалог под его ключом, сбрасываем сбор и подтягиваем сохранённое состояние нового.
 * Иначе сообщения старого диалога смешиваются с новым (collected не сбрасывался). */
async function switchDialog(peer) {
  save();                                         // текущий диалог — под прежним ключом
  collected = [];
  known = new Set();
  collectionComplete = false;                     // полнота сбора — под новый диалог
  clearTimeout(autoUpdateTimer);                  // отменить авто-обновление старого диалога
  lastAnalyzedCount = 0;
  dialogKey = location.pathname + '|' + peer;     // новый ключ; перенос данных не нужен
  const key = 'dialog:' + dialogKey;
  const data = await chrome.storage.local.get(key);
  const rec = data[key];
  if (rec && Array.isArray(rec.messages)) {       // подтянуть сохранённый диалог этого собеседника
    collected = rec.messages.slice(-MAX_MESSAGES);
    known = new Set(collected.map((m) => hash(m.text)));
  }
  updateCount();
  // панель/профиль/история — под новый диалог
  lastResult = null; lastProfile = null; lastHistory = [];
  const stored = await loadPanelState();
  if (stored && stored.open && stored.result) {
    lastResult = stored.result;
    currentTab = stored.tab || 'razbor';
    panelOpen = true;
    renderPanel();
  } else if (panelOpen) {
    renderPanel();
  }
  updateCount();                                    // бейдж фазы/состояния под новый диалог
}

/* ── Сбор сообщений ──────────────────────────────────────────────────────── */

function messageText(wrapper) {
  const el = firstMatch(SELECTORS.text, wrapper);
  const t = el ? norm(el.innerText || '') : norm(wrapper.innerText || '');
  // Короткие осмысленные ответы («да», «ок», «не») сохраняем — это ключевые сигналы;
  // отбрасываем только совсем пустые/одиночные символы-мусор.
  return t.length >= 2 && t.length < 4000 ? t : '';
}

function authorName(wrapper) {
  const el = firstMatch(SELECTORS.author, wrapper);
  const t = el ? norm(el.innerText || '') : '';
  return t.length > 1 && t.length < 60 ? t : '';
}

// Дата/время сообщения. Ищем внутри обёртки, затем рядом (у ВК дата может быть
// отдельным элементом в той же строке). Приводим к короткому человеку-формату.
function messageDate(wrapper) {
  const el = firstMatch(SELECTORS.date, wrapper);
  let t = el ? norm(el.innerText || '') : '';
  if (!t && wrapper.parentElement) {
    const near = firstMatch(SELECTORS.date, wrapper.parentElement);
    t = near ? norm(near.innerText || '') : '';
  }
  // «Сегодня в 14:32» / «Вчера в 09:10» / «22 декабря 2026» — оставляем как есть,
  // но режем хвосты-мусор (статусы «прочитано», галочки) если они прилипли
  t = t.replace(/\s+( прочитано|прочитана|доставлено)\s*$/i, '').trim();
  return t.length > 0 && t.length < 40 ? t : '';
}

// Первый селектор из списка, который реально во что-то попал на странице
function firstWorkingSelector(selectors) {
  for (const sel of selectors) {
    if (document.querySelector(sel)) return sel;
  }
  return null;
}

// Текст похож на дату-разделитель? («14 октября», «сегодня», «вчера», «22.12.2026»)
// Якорь ^ — чтобы текст сообщения вроде «встретимся 14 октября» не попался.
function isDateText(t) {
  return /^(сегодня|вчера|завтра|позавчера|\d{1,2}\s*(январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)|\d{1,2}[./]\d{1,2}([./]\d{2,4})?)\b/i.test((t || '').trim());
}

// Разделители дней в порядке документа. Сначала по классам; если ничего не найдено —
// дешёвый запасной ход: листовой элемент с чистым датой-текстом (textContent без reflow).
function dateSeparators() {
  const sel = firstWorkingSelector(SELECTORS.dateSep);
  const seps = [];
  if (sel) {
    for (const el of document.querySelectorAll(sel)) {
      const t = norm(el.innerText || '');
      if (t && t.length < 40 && isDateText(t)) seps.push({el, text: t});
    }
  }
  if (!seps.length) {
    const container = scrollContainer() || document.body;
    for (const el of container.querySelectorAll('*')) {
      const t = (el.textContent || '').trim();
      if (t && t.length < 40 && el.children.length === 0 && isDateText(t)) seps.push({el, text: norm(t)});
    }
  }
  return seps;
}

// Последние (то есть ближайшее) дата-разделитель перед сообщением el
function lastPrecedingDate(seps, el) {
  let result = '';
  for (const s of seps) {
    // s.el стоит перед el → el следует за s.el (бит FOLLOWING)
    if ((s.el.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0) result = s.text;
  }
  return result;
}

// Склеиваем дату раздела и время реплики, не дублируя («сегодня сегодня в 17:12» — нельзя)
function combineWhen(date, time) {
  if (!date) return time;
  if (!time) return date;
  if (/^(сегодня|вчера|завтра|позавчера)/i.test(time) || time.toLowerCase().includes(date.toLowerCase())) return time;
  return date + ' ' + time;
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
  return {side, text, when: messageDate(el)};
}

function scan() {
  const urlKey = location.pathname + location.search;
  const peer = interlocutorName();
  // Переключение между диалогами/экранами без перезагрузки (ВК — SPA): имя собеседника
  // сменилось ИЛИ адрес страницы сменился — сохраняем прежний диалог, сбрасываем сбор,
  // подтягиваем сохранённое новое (иначе счётчик и сообщения висят со старого экрана)
  const peerChanged = !!(peer && lastPeer && normName(peer) !== normName(lastPeer));
  const urlChanged = !!(lastUrl && lastUrl !== urlKey);
  if (peerChanged || urlChanged) {
    lastPeer = peer || '';
    lastUrl = urlKey;
    switchDialog(peer || '');
    return;
  }
  // имя обновляем только когда оно реально видно: пустой переход (заголовок ВК ещё
  // не перерисовался) не должен стирать последнее имя — иначе переключение теряется
  if (peer) lastPeer = peer;
  lastUrl = urlKey;
  const wrappers = firstMatches(SELECTORS.bubbles, document.body, 3);
  if (!wrappers.length) {
    // Ушли с экрана диалога (список/лента): счётчик сбрасываем, чтобы он не висел
    // с прошлого диалога. Хранилище прежнего диалога не трогаем — при возврате подтянется.
    if (collected.length) {
      collected = [];
      known = new Set();
      collectionComplete = false;
      updateCount();
    }
    return;
  }
  ensureDialogKey(peer);
  // ВК рисует диалог сплошным «окном» в DOM: сверху старые, снизу новые, порядок — правильный.
  // Поэтому порядок НЕ дописываем инкрементально, а пересобираем на каждом скане:
  // видимое окно идёт как есть, а сообщения, уехавшие из окна, склеиваются вокруг него
  // по прежним позициям (что было до окна — остаётся до, что после — после).
  const rendered = [];
  const renderedHashes = new Set();
  for (const el of wrappers) {
    const text = messageText(el);
    if (!text) continue;
    const h = hash(text);
    rendered.push({h, el, msg: toMsg(el, text, peer)});
    renderedHashes.add(h);
  }
  if (!rendered.length) return;
  // проставляем каждой реплике дату дня: берём ближайший разделитель «14 октября» перед ней
  // и склеиваем со временем самой реплики («14 октября 17:12»). Иначе дни сливаются в «скопом».
  const seps = dateSeparators();
  if (seps.length) {
    for (const r of rendered) {
      const d = lastPrecedingDate(seps, r.el);
      if (d) r.msg.when = combineWhen(d, r.msg.when);
    }
  }
  if (!collected.length) {
    // первая сборка — всё окно как есть
    collected = rendered.map((r) => r.msg);
  } else {
    const oldIdx = new Map();
    collected.forEach((m, i) => { if (!oldIdx.has(hash(m.text))) oldIdx.set(hash(m.text), i); });
    const firstIdx = oldIdx.get(rendered[0].h);
    const lastIdx = oldIdx.get(rendered[rendered.length - 1].h);
    const older = [], newer = [];
    for (const m of collected) {
      const h = hash(m.text);
      if (renderedHashes.has(h)) continue;            // в окне — пересоберём из DOM
      const i = oldIdx.get(h);
      // диалог открывается с конца (хвост — текущий момент); прокруткой вверх подгружаются
      // старые. Уехавшее сообщение НИЖЕ нового окна = новее его (i > lastIdx), ВЫШЕ = старше.
      if (lastIdx !== undefined && i > lastIdx) newer.push(m);
      else if (firstIdx !== undefined && i < firstIdx) older.push(m);
      else older.push(m);                             // окно совсем новое — держим хвост старым
    }
    const merged = older.concat(rendered.map((r) => r.msg)).concat(newer);
    // автоочистка partial-дублей: сообщение вне окна, текст которого целиком вошло
    // в текст свежего из окна, — это огрызок перерисовки, убираем
    collected = merged.filter((m) => renderedHashes.has(hash(m.text)) ||
      !rendered.some((r) => r.msg.text !== m.text && r.msg.text.includes(m.text)));
  }
  if (collected.length > MAX_MESSAGES) {
    collected = collected.slice(-MAX_MESSAGES);
  }
  known = new Set(collected.map((m) => hash(m.text)));
  save();
  updateCount();
  maybeAutoUpdate();
}

function dialogText() {
  // Пустой сборщик (вёрстка не подошла) — берём весь контейнер как есть, лучше чем ничего
  if (!collected.length) {
    const container = firstMatch(SELECTORS.container, document.body);
    const raw = container ? norm(container.innerText || '') : '';
    return raw.length >= 20 ? raw : '';
  }
  return collected.map((m) => {
    const who = m.side === 'op' ? 'Оператор' : m.side === 'cl' ? 'Клиент' : '';
    // дату ставим в скобках после роли — ИИ видит свежесть реплик и заметит затишье
    const parts = [];
    if (who) parts.push(who);
    if (m.when) parts.push('[' + m.when + ']');
    const prefix = parts.length ? parts.join(' ') + ': ' : '';
    return prefix + m.text;
  }).join('\n');
}

function save() {
  if (!dialogKey) return;
  chrome.storage.local.set({['dialog:' + dialogKey]: {messages: collected}});
}

function restore() {
  dialogKey = stableDialogKey();
  const newKey = 'dialog:' + dialogKey;
  const oldKey = 'dialog:' + location.pathname + location.search;   // старый нестабильный ключ
  chrome.storage.local.get([newKey, oldKey], (data) => {
    const rec = data[newKey] && Array.isArray(data[newKey].messages) ? data[newKey]
      : (data[oldKey] && Array.isArray(data[oldKey].messages) ? data[oldKey] : null);
    if (rec && !collected.length) {
      collected = rec.messages.slice(-MAX_MESSAGES);
      known = new Set(collected.map((m) => hash(m.text)));
      if (oldKey !== newKey) {                       // перенос под стабильный ключ
        chrome.storage.local.set({[newKey]: rec});
        chrome.storage.local.remove(oldKey);
      }
      updateCount();
    }
  });
}

/* ── Кнопка и панель ответа ─────────────────────────────────────────────── */

/* Дизайн в стиле сайта анализис: Golos Text, цвета и радиусы из base.html */
const STATE_TONES = {
  'тёплый':   ['#E7F4EE', '#0F5C45'],     // win: фон/текст как у метки «купил»
  'спокойный':['#E7F4EE', '#0F5C45'],     // зелёная шкала: разговор идёт ровно
  'застрял':   ['#FBEFD9', '#6B3F00'],     // amber
  'обычный':  ['#EFEDE7', '#5B606B'],     // нейтральное состояние — самый тихий бейдж
  'сложный':  ['#FBECEA', '#8A1F17'],     // lose: фон/текст как у метки «отказался»
  'горячий':  ['#FBDCC4', '#9A3E00'],     // тёплый огонь: клиент прогрет, nearing сделка
  'остывает': ['#EFEDE7', '#5B606B'],     // bg-soft
  'новый':    ['#EEF1FC', '#1A3399'],     // tint-blue
};
const TONE_BLUE = ['#EEF1FC', '#1A3399'];

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function pill(text, tone) {
  return '<span class="an-pill" style="background:' + tone[0] + ';color:' + tone[1] + '">' + esc(text) + '</span>';
}

/* Тип ключевого момента по сигналу клиента: [фон, текст, рамка, подпись].
 * Покупательский интерес — зелёный, возражение — красный, пауза/затихание — янтарный. */
function signalTone(s) {
  const t = (s || '').toLowerCase();
  if (/(хочу|беру|возьму|сколько стоит|сколько стоит|как купить|оформлю|готов|согласен|согласна|интерес|хочу так же|залечу|вложу)/.test(t))
    return ['#E7F4EE', '#0F5C45', '#BFE3D2', 'сигнал покупки — можно подвести к сделке'];
  if (/(дорого|не доверяю|доверия нет|скам|сомнение|сомнева|подозр|не верю|возраж|обман|мошенник|рискован|не видно|подделать|фейк)/.test(t))
    return ['#FBECEA', '#8A1F17', '#EE9E95', 'возражение — отработать доводом'];
  if (/(не отвечает|не ответ|затих|пропал|пропа|молчит|молча|пауза|тишин|замер|завис|отвал)/.test(t))
    return ['#FBEFD9', '#6B3F00', '#EAD9B8', 'пауза/затихание — мягко вернуть контакт'];
  return ['#EFEDE7', '#33373F', '#E4E2DC', 'сигнал собеседника'];
}

function ensureStyle() {
  if (document.getElementById('analis-live-style')) return;
  const st = document.createElement('style');
  st.id = 'analis-live-style';
  st.textContent = `
    @import url('https://fonts.googleapis.com/css2?family=Golos+Text:wght@400;500;600;700&display=swap');
    #analis-live-btn button, #analis-live-panel { font-family: 'Golos Text', system-ui, sans-serif; }
    #analis-live-btn button { position: fixed; right: 18px; bottom: 18px; z-index: 99999;
      background: #2747C9; color: #fff; border: none; border-radius: 9999px; padding: 11px 20px;
      font-weight: 600; font-size: 14px; cursor: pointer; box-shadow: 0 6px 18px rgba(39,71,201,.35);
      transition: background .15s, transform .15s; }
    #analis-live-btn button:hover { background: #1A3399; transform: scale(1.04); }
    #analis-live-panel { position: fixed; right: 18px; bottom: 66px; z-index: 99999; width: 560px;
      background: #fff; color: #33373F; border-radius: 16px; font-size: 14px;
      line-height: 1.5; box-shadow: 0 16px 44px rgba(2,6,23,.17); border: 1px solid #E4E2DC;
      box-sizing: border-box; overflow: hidden; }
    /* прокрутка живёт внутри .an-body, а ручки — на внешней оболочке: иначе absolute-дети
       уезжали вместе с контентом (верхняя таблетка пряталась под шапку, уголок — за экран) */
    .an-body { height: 100%; overflow: auto; padding: 16px 18px; box-sizing: border-box; }
    /* resize-ручки: верхний край — высота, левый край — ширина, правый нижний уголок — оба;
       двойной клик по любой ручке — сброс к размеру по умолчанию; размер запоминается */
    .an-rz-top { position: absolute; left: 16px; right: 16px; top: 0; height: 8px; cursor: ns-resize; z-index: 3; }
    .an-rz-left { position: absolute; top: 16px; bottom: 16px; left: 0; width: 8px; cursor: ew-resize; z-index: 3; }
    .an-rz-top::after { content: ''; position: absolute; left: 50%; top: 2px; transform: translateX(-50%);
      width: 56px; height: 4px; border-radius: 2px; background: #D8D6CF; }
    .an-rz-left::after { content: ''; position: absolute; top: 50%; left: 2px; transform: translateY(-50%);
      width: 4px; height: 56px; border-radius: 2px; background: #D8D6CF; }
    .an-rz-top:hover::after, .an-rz-left:hover::after { background: #2747C9; }
    .an-resize { position: absolute; right: 0; bottom: 0; width: 22px; height: 22px; cursor: nwse-resize; z-index: 3; }
    .an-resize::after { content: ''; position: absolute; right: 4px; bottom: 4px; width: 10px; height: 10px;
      border-right: 2px solid #9AA0AA; border-bottom: 2px solid #9AA0AA; border-radius: 0 0 4px 0; }
    .an-resize:hover::after { border-color: #2747C9; }
    /* широкий режим: разбор слева, а карта фаз и профиль клиента всегда рядом справа */
    .an-cols { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 14px; align-items: start; }
    .an-side { border-left: 1px solid #E4E2DC; padding-left: 14px; min-width: 0; }
    .an-side-title { font-size: 11px; font-weight: 600; color: #5B606B; text-transform: uppercase;
      letter-spacing: .4px; margin: 0 0 6px; }
    .an-h { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }
    /* шапка: отрицательные поля гасят паддинг .an-body, чтобы полоса шла к самому верхнему краю.
       Без sticky — скроллится вместе с контентом, ничего не залипает */
    .an-sticky { background: #fff;
      margin: -16px -18px 0; padding: 14px 18px 8px; border-bottom: 1px solid #EFEDE7; }
    .an-h b { font-size: 15px; font-weight: 700; color: #17191E; letter-spacing: -.01em; }
    .an-tools { display: flex; align-items: center; }
    .an-tool { border: 1px solid #E4E2DC; border-radius: 8px; padding: 5px 10px; font: 500 12px 'Golos Text', system-ui, sans-serif;
      background: #fff; color: #17191E; cursor: pointer; margin-left: 6px; font-family: inherit; }
    .an-tool:hover { background: #EFEDE7; }
    .an-analyze { border: none; border-radius: 8px; padding: 6px 12px; margin-left: 6px; cursor: pointer;
      background: #2747C9; color: #fff; font: 600 12px 'Golos Text', system-ui, sans-serif; font-family: inherit; }
    .an-analyze:hover { background: #1A3399; }
    .an-analyze[disabled] { opacity: .55; cursor: default; }
    .an-bar { height: 4px; border-radius: 2px; background: #EFEDE7; overflow: hidden; margin-top: 8px; }
    .an-bar-in { height: 100%; width: 40%; background: #2747C9; border-radius: 2px;
      animation: anrun 1.1s linear infinite; }
    @keyframes anrun { 0% { margin-left: -40%; } 100% { margin-left: 100%; } }
    .an-close { border: none; background: none; color: #8A8F9A; cursor: pointer; font-size: 15px;
      line-height: 1; padding: 4px 8px; border-radius: 8px; font-family: inherit; }
    .an-close:hover { color: #17191E; background: #EFEDE7; }
    /* вкладки: одна строка; при узкой панели — горизонтальный скролл без полосы прокрутки */
    .an-tabs { display: flex; gap: 6px; margin: 8px 0 10px; flex-wrap: nowrap; overflow-x: auto;
      scrollbar-width: none; }
    .an-tabs::-webkit-scrollbar { display: none; }
    .an-tab { flex: 0 0 auto; border: 1px solid #E4E2DC; border-radius: 9999px; padding: 4px 12px; font: 500 13px 'Golos Text', system-ui, sans-serif;
      background: #fff; color: #5B606B; cursor: pointer; font-family: inherit; }
    .an-tab:hover { background: #EFEDE7; }
    .an-tab.on { background: #EEF1FC; color: #1A3399; border-color: #C9D3F5; font-weight: 600; }
    .an-tab .an-count { font-size: 11px; color: #6B7280; margin-left: 4px; }
    /* строка действий: сбор — вторичный и уже, анализ — главный и широкий */
    .an-toolbar { display: flex; gap: 8px; margin: 0 0 12px; }
    .an-toolbar .an-tool { flex: 0 0 38%; margin: 0; text-align: center;
      padding: 8px 12px; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .an-toolbar .an-analyze { flex: 1; margin: 0; text-align: center;
      padding: 8px 12px; font-size: 13px; white-space: nowrap; }
    /* закреплённая сводка: фаза + состояние + «отвечаем на» остаются при прокрутке */
    .an-summary { position: sticky; top: 0; z-index: 3; background: #fff; padding: 6px 0 8px;
      border-bottom: 1px solid #E4E2DC; margin-bottom: 6px; }
    /* сворачиваемые секции разбора */
    .an-details { border: 1px solid #E4E2DC; border-radius: 12px; background: #FAF9F6; margin-bottom: 8px; }
    .an-details > summary { cursor: pointer; padding: 9px 12px; font-weight: 600; font-size: 13px;
      color: #17191E; list-style: none; display: flex; align-items: center; gap: 6px; }
    .an-details > summary::-webkit-details-marker { display: none; }
    .an-details > summary::before { content: '▸'; color: #5B606B; font-size: 11px; transition: transform .15s; }
    .an-details[open] > summary::before { transform: rotate(90deg); }
    .an-details > .an-details-body { padding: 4px 12px 12px; }
    .an-meta { color: #6B7280; font-size: 12px; }
    .an-in { width: 100%; box-sizing: border-box; border: 1px solid #E4E2DC; border-radius: 10px;
      padding: 8px 10px; font: 14px 'Golos Text', system-ui, sans-serif; background: #fff; color: #17191E; margin: 4px 0; }
    .an-in:focus { outline: 2px solid #2747C9; border-color: #2747C9; }
    /* видимый фокус для клавиатурной навигации */
    .an-in:focus-visible, .an-tool:focus-visible, .an-analyze:focus-visible, .an-tab:focus-visible,
    .an-copy:focus-visible, .an-close:focus-visible, .an-sent:focus-visible {
      outline: 2px solid #2747C9; outline-offset: 2px; }
    /* меньше движения по запросу системы */
    @media (prefers-reduced-motion: reduce) {
      .an-bar-in { animation: none; width: 100%; }
      .an-details > summary::before { transition: none; }
    }
    textarea.an-in { height: 70px; }
    .an-pill { display: inline-block; padding: 3px 10px; border-radius: 9999px; font-size: 13px;
      font-weight: 500; margin-right: 6px; white-space: nowrap; }
    .an-hint { color: #5B606B; font-size: 13px; margin: 4px 0; }
    .an-sec { font-weight: 600; font-size: 13px; color: #17191E; margin: 10px 0 6px; }
    .an-chip { display: inline-block; margin: 2px 6px 2px 0; padding: 3px 9px; border-radius: 9999px;
      background: #EFEDE7; border: 1px solid #E4E2DC; font-size: 12px; color: #33373F; }
    .an-card { background: #FAF9F6; border: 1px solid #E4E2DC; border-radius: 12px; padding: 10px 12px; margin-bottom: 8px; }
    .an-k { font-size: 11px; font-weight: 600; color: #1A3399; text-transform: uppercase; letter-spacing: .4px; margin-bottom: 4px; }
    .an-item { font-size: 14px; color: #33373F; margin: 2px 0; }
    .an-new { display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: 9999px;
      background: #EEF1FC; color: #1A3399; font-size: 11px; font-weight: 500; }
    .an-why { color: #6B7280; font-size: 12px; margin-top: 4px; }
    .an-copy { font-weight: 500; font-size: 12px; border: 1px solid #E4E2DC; border-radius: 8px;
      padding: 6px 12px; cursor: pointer; background: #fff; color: #17191E; margin-top: 6px; font-family: inherit; }
    .an-copy:hover { background: #EFEDE7; }
    /* конструктор ответа: фразы вариантов кликабельны */
    .an-sents { margin-top: 6px; border-top: 1px dashed #E4E2DC; padding-top: 6px; }
    .an-sent { font-size: 13px; color: #1A3399; cursor: pointer; padding: 3px 6px; border-radius: 6px; margin: 2px 0; }
    .an-sent:hover { background: #EEF1FC; }
    .an-err { background: #FBECEA; border: 1px solid #EE9E95; border-radius: 10px; padding: 10px;
      color: #8A1F17; font-size: 14px; }
    /* карта фаз: вертикальный маршрут с статусами */
    .an-phase { border: 1px solid #E4E2DC; border-radius: 12px; padding: 10px 12px; margin-bottom: 8px; background: #fff; }
    .an-phase-cur { border-color: #C9D3F5; background: #F7F9FE; }
    .an-phase-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
    .an-phase-head b { font-size: 14px; color: #17191E; }
    .an-phase-ic { font-size: 15px; font-weight: 700; }
    .an-moves { margin-top: 6px; }
    .an-moves .an-item { font-size: 13px; margin: 3px 0; }
    /* превью в чате: пузыри как в переписке VK — как ответ будет выглядеть собеседнику */
    .an-prev { display: flex; flex-direction: column; gap: 6px; align-items: flex-end; margin-top: 4px; }
    .an-prev-msg { max-width: 88%; padding: 8px 12px; border-radius: 14px; font-size: 13px;
      white-space: pre-wrap; word-break: break-word; }
    .an-prev-cl { background: #EFEDE7; color: #33373F; border-bottom-right-radius: 4px; align-self: flex-start; }
    .an-prev-op { background: #4A66D6; color: #fff; border-bottom-left-radius: 4px; }
    .an-prev-empty { background: #EFEDE7; color: #6B7280; font-style: italic; }
    /* метки источника фраз: ИИ — сгенерировано под этот диалог, база — из сохранённых переписок */
    .an-src { display: inline-block; margin-left: 6px; padding: 1px 7px; border-radius: 9999px;
      font-size: 10px; font-weight: 600; vertical-align: middle; }
    .an-src-ai { background: #EEF1FC; color: #1A3399; }
    .an-src-base { background: #E7F4EE; color: #0F5C45; }
    /* ситуация, на которую фразу из базы было ответом — под фразой, мелким шрифтом */
    .an-ctx { font-size: 11px; color: #6B7280; margin: 2px 0 0 4px; }
    /* ── иерархия v2: сводка разбора, пузыри диалога, тихие метки, сворачиваемое ── */
    .an-sum { display: flex; gap: 8px; align-items: flex-start; font-size: 13px; color: #33373F; margin: 5px 0; }
    .an-sum-ic { flex: 0 0 auto; line-height: 1.55; }
    .an-sum b { color: #17191E; font-weight: 600; }
    /* вкладка «Диалог»: пузыри как в VK — оператор справа, клиент слева, метка тихая */
    .an-dlg-list { display: flex; flex-direction: column; gap: 6px; margin: 8px 0; }
    .an-dlg { max-width: 88%; padding: 7px 11px; border-radius: 12px; background: #FAF9F6;
      border: 1px solid #E4E2DC; font-size: 13px; color: #33373F; }
    .an-dlg-op { align-self: flex-end; background: #EEF1FC; border-color: #C9D3F5; border-bottom-right-radius: 4px; }
    .an-dlg-cl { align-self: flex-start; border-bottom-left-radius: 4px; }
    .an-dlg-meta { font-size: 10px; color: #8A8F9A; margin-bottom: 2px; }
    .an-dlg-text { white-space: pre-wrap; word-break: break-word; }
    /* счётчик «N новых» в заголовке секции профиля — вместо бейджа на каждой строке */
    .an-newsum { display: inline-block; margin-left: 8px; padding: 1px 8px; border-radius: 9999px;
      background: #EEF1FC; color: #1A3399; font-size: 10px; font-weight: 600; }
    .an-prev-label { font-size: 11px; color: #8A8F9A; margin-top: 10px; }
    /* инструкция черновика — свёрнута по умолчанию, не ест место */
    .an-hintbox { border: 1px dashed #E4E2DC; border-radius: 10px; padding: 5px 10px; margin: 4px 0 6px; background: #fff; }
    .an-hintbox > summary { cursor: pointer; font-size: 12px; color: #6B7280; list-style: none; }
    .an-hintbox > summary::-webkit-details-marker { display: none; }
    .an-hintbox > summary::before { content: '❔ '; }
    .an-hintbox .an-hint { font-size: 12px; }
    /* строка «＋ фразы» варианта — сворачивается: тело карточки и так показывает текст */
    .an-sents-wrap { margin-top: 6px; border-top: 1px dashed #E4E2DC; }
    .an-sents-wrap > summary { cursor: pointer; font-size: 12px; color: #6B7280; padding: 5px 0 0; list-style: none; }
    .an-sents-wrap > summary::-webkit-details-marker { display: none; }
    .an-sents-wrap > summary::before { content: '＋ '; color: #1A3399; font-weight: 600; }
    .an-sents-wrap[open] > summary { color: #1A3399; }
    /* плавающий переход к вариантам: липнет к низу панели, ведёт к секции «Что отправить» */
    .an-jump { position: sticky; bottom: 6px; display: block; margin: 8px 0 0 auto; border: 1px solid #C9D3F5;
      border-radius: 9999px; background: #EEF1FC; color: #1A3399; font: 600 12px 'Golos Text', system-ui, sans-serif;
      font-family: inherit; padding: 6px 14px; cursor: pointer; box-shadow: 0 4px 14px rgba(39,71,201,.18); }
    .an-jump:hover { background: #DDE4FA; }
  `;
  document.head.appendChild(st);
}

/* ── Состояние панели: открыта ли, какая вкладка, последний результат ─────── */
let panelOpen = false;
let analyzing = false;            // идёт ли сейчас анализ — панель показывает прогресс
let currentTab = 'razbor';
let lastResult = null;          // {ok, data|error} последнего разбора
let lastProfile = null;         // {profile, marks} профиля клиента
let lastHistory = [];           // последние разборы этого диалога (до 10)

const panelKey = () => 'panel:' + dialogKey;
const historyKey = () => 'history:' + dialogKey;

/* ── Черновик ответа: combine фраз разных вариантов в своё сообщение ───────── */
let draftText = '';               // собранный черновик (хранится под каждый диалог)
const draftKey = () => 'draft:' + dialogKey;

/* Превью в чате: как собранный ответ будет выглядеть в переписке — последнее сообщение
 * клиента и наш пузырь оператора. Обновляется при каждом изменении черновика. */
function previewHtml() {
  const cl = collected.filter((m) => m.side === 'cl').slice(-1)[0];
  const t = (draftText || '').trim();
  return '<div class="an-prev-label">превью в чате — как ответ выглядит в переписке</div>' +
    '<div class="an-prev">' +
    (cl ? '<div class="an-prev-msg an-prev-cl" title="последнее сообщение клиента">' +
      esc(cl.text.length > 240 ? cl.text.slice(0, 240) + '…' : cl.text) + '</div>' : '') +
    '<div class="an-prev-msg an-prev-op' + (t ? '' : ' an-prev-empty') + '" id="an-preview">' +
    esc(t || 'пусто — соберите ответ выше') + '</div>' +
    '</div>';
}

function refreshPreview() {
  const el = panel && panel.querySelector('#an-preview');
  if (!el) return;
  const t = (draftText || '').trim();
  el.textContent = t || 'пусто — соберите ответ выше';
  el.classList.toggle('an-prev-empty', !t);
}

/* Разбить вариант на фразы: по предложениям и по строкам — для конструктора */
function splitSentences(t) {
  const lines = String(t || '').split(/\n+/);
  const out = [];
  for (const line of lines) {
    const parts = line.split(/(?<=[.!?…])\s+/).map((s) => s.trim()).filter(Boolean);
    for (const p of parts) out.push(p);
  }
  return out;
}

/* ── Размер панели: больше по умолчанию, тянется за уголок, запоминается ─────── */
const PANEL_MIN_W = 380, PANEL_MIN_H = 320;
const PANEL_WIDE_MIN = 700;                // с этой ширины — двухколоночная раскладка
const sizeKey = 'panelSize';
let panelSize = null;                      // {w, h} — подтянутый из хранилища

function defaultPanelSize() {
  return {w: 560, h: Math.max(360, Math.min(Math.round(window.innerHeight * 0.75), window.innerHeight - 90))};
}

function applyPanelSize() {
  if (!panel) return;
  const s = panelSize || defaultPanelSize();
  panel.style.width = Math.min(s.w, window.innerWidth - 36) + 'px';
  panel.style.height = Math.min(s.h, window.innerHeight - 84) + 'px';
}

async function loadPanelSize() {
  const s = (await chrome.storage.local.get(sizeKey))[sizeKey];
  if (s && s.w && s.h) panelSize = {w: s.w, h: s.h};
}

async function savePanelState() {
  await chrome.storage.local.set({[panelKey()]: {open: panelOpen, tab: currentTab, result: lastResult}});
}

function updateCount() {
  if (!button) return;
  const b = button.querySelector('#analis-live-go');
  const n = collected.length ? ' · ' + collected.length : '';
  const d = lastResult && lastResult.ok ? lastResult.data : null;
  const ver = 'Analis live-assist v' + chrome.runtime.getManifest().version +
    ' — клик открывает/закрывает панель. Анализ показывает: фазу диалога, состояние разговора, ' +
    'сигналы клиента и 2–3 варианта следующего сообщения оператора.';
  if (d && (d.phase || d.state)) {
    // Бейдж фазы и состояния прямо на кнопке: видно без открытия панели
    b.textContent = '🧠 ' + [d.phase, d.state].filter(Boolean).join(' · ') + n;
    b.title = ver + '; фаза и состояние — из последнего разбора этого диалога';
  } else {
    b.textContent = collected.length ? '🧠 Анализ диалога' + n : '🧠 Анализ диалога';
    b.title = ver;
  }
}

/* ── Авто-обновление разбора: при новых сообщениях переанализ (с дебаунсом) ──
 * Только после первого разбора и когда панель открыта — guidance свежий без флуда запросов. */
const AUTO_UPDATE_MS = 15000;
let autoUpdateTimer = null;
let lastAnalyzedCount = 0;

function maybeAutoUpdate() {
  if (!panelOpen || !lastResult || !lastResult.ok) return;
  if (analyzing || collecting) return;
  if (collected.length <= lastAnalyzedCount) return;      // новых сообщений нет
  clearTimeout(autoUpdateTimer);
  autoUpdateTimer = setTimeout(() => {
    if (panelOpen && !analyzing && !collecting && lastResult && lastResult.ok) analyze();
  }, AUTO_UPDATE_MS);
}

/* ── Автосбор: сами прокручиваем диалог вверх, пока ВК успевает отрисовать всё ──
 * Быстрая ручная прокрутка пропускает сообщения (виртуальный список рисует только
 * видимое окно). Поэтому сборщик сам идёт вверх по шагам с паузами на отрисовку,
 * а в конце возвращается к текущему моменту (низ). */
let collecting = false;
let collectStatus = '';
let collectionComplete = false;    // дошёл ли автосбор до самого начала диалога (полнота сбора)

function wait(ms) { return new Promise((r) => setTimeout(r, ms)); }

function scrollContainer() {
  // контейнер прокрутки: поднимаемся от первого сообщения до скроллящегося предка
  const w = firstMatch(SELECTORS.bubbles, document.body);
  if (!w) return null;
  let node = w.parentElement;
  while (node && node !== document.body) {
    const st = getComputedStyle(node).overflowY;
    if ((st === 'auto' || st === 'scroll' || st === 'overlay') && node.scrollHeight > node.clientHeight + 20) return node;
    node = node.parentElement;
  }
  node = w.parentElement;                       // запасной путь: любой «высокий» предок
  while (node && node !== document.body) {
    if (node.scrollHeight > node.clientHeight + 20) return node;
    node = node.parentElement;
  }
  return null;
}

async function autoScrollCollect(manual) {
  if (collecting) return;
  const el = scrollContainer();
  if (!el) {
    collectStatus = 'Не нашёл контейнер прокрутки — прокрутите диалог вручную, соберу что отрисовано';
    if (panelOpen) renderPanel();
    return;
  }
  collecting = true;
  collectStatus = 'Собираю весь диалог…';
  const b = button && button.querySelector('#analis-live-go');
  if (b) b.textContent = '⬆ Собираю диалог…';
  if (panelOpen) renderPanel();
  // Адаптивный сбор: крупный шаг (быстро). Если в шаге появилось новое сообщение — регион
  // плотный, замедляемся (мельче шаг + пауза), чтобы ничего не пропустить; если пусто — идём быстро.
  const bigStep = Math.max(300, Math.floor(el.clientHeight * 0.85));
  let step = bigStep;
  let steps = 0;
  let reachedTop = false;
  while (steps < 150) {
    const before = el.scrollTop;
    const beforeCount = collected.length;
    el.scrollTop = Math.max(0, before - step);
    if (el.scrollTop === before) { reachedTop = true; break; }   // упёрлись в потолок — это самое начало диалога
    await wait(300);                             // даём ВК отрисовать пачку сообщений
    scan();
    steps++;
    const grew = collected.length - beforeCount;
    if (grew > 0) {                             // плотный регион — следующий шаг мельче и с паузой
      step = Math.max(250, Math.floor(el.clientHeight * 0.5));
      await wait(150);
    } else {
      step = bigStep;                           // пусто/верх — крупный шаг, быстрее
    }
    if (el.scrollTop <= 0) { reachedTop = true; break; }
    collectStatus = 'Собираю весь диалог… ' + collected.length + ' сообщений';
    if (steps % 2 === 0 && panelOpen) renderPanel();
  }
  collectionComplete = reachedTop;               // дошли до начала — сбор полный; иначе мог что-то пропустить
  await wait(300);
  el.scrollTop = el.scrollHeight;                // вернуться к текущему моменту (низ)
  await wait(450);
  scan();
  collecting = false;
  collectStatus = '';
  save();
  updateCount();
  chrome.storage.local.set({['full:' + dialogKey]: Date.now()});
  if (panelOpen) renderPanel();
}

function mountButton() {
  if (button) { updateCount(); return; }
  ensureStyle();
  button = document.createElement('div');
  button.id = 'analis-live-btn';
  button.innerHTML = '<button id="analis-live-go">🧠 Анализ диалога</button>';
  document.body.appendChild(button);
  const b = button.querySelector('#analis-live-go');
  b.title = 'Analis live-assist v' + chrome.runtime.getManifest().version + ' — клик открывает/закрывает панель';
  b.addEventListener('click', togglePanel);
  updateCount();
}

/* ── Профиль клиента: копит известные факты между анализами одного диалога ── */
const PROFILE_LABELS = {
  facts: 'Известно о клиенте',
  objections: 'Возражения и сомнения',
  agreements: 'Договорённости и важное',
};

async function mergeProfile(fresh) {
  const key = 'profile:' + dialogKey;
  const prev = (await chrome.storage.local.get(key))[key] || {};
  const out = {}, marks = {};
  for (const k of Object.keys(PROFILE_LABELS)) {
    const known = prev[k] || [];
    const items = [];
    marks[k] = [];
    for (const s of fresh[k] || []) {
      if (!items.includes(s)) {
        items.push(s);
        if (!known.includes(s)) marks[k].push(s);   // новое в этом разборе — пометим
      }
    }
    for (const s of known) if (!items.includes(s)) items.push(s);
    out[k] = items;
  }
  await chrome.storage.local.set({[key]: out});
  return {profile: out, marks};
}

function profileSectionHtml(profile, marks) {
  let html = '';
  for (const k of Object.keys(PROFILE_LABELS)) {
    const items = profile[k] || [];
    if (!items.length) continue;
    // счётчик новых — в заголовке; бейдж на строке только когда новых мало (≤3), иначе шум
    const news = items.filter((s) => (marks[k] || []).includes(s));
    const badge = news.length && news.length <= 3;
    html += '<div class="an-card"><div class="an-k">' + PROFILE_LABELS[k] +
      (news.length ? '<span class="an-newsum">' + news.length + ' новых</span>' : '') + '</div>' +
      items.map((s) => '<div class="an-item">• ' + esc(s) +
        (badge && news.includes(s) ? '<span class="an-new" title="добавлено в этом разборе">новое</span>' : '') +
        '</div>').join('') + '</div>';
  }
  return html || '<div class="an-hint">Профиль появится после первого разбора.</div>';
}

/* ── Карта фаз (сценарий по гайдам): что пройдено, что ещё нужно ──────────────
 * Старт с Ф2: Ф1 (знакомство) заранее считается пройденной (prePassed). Статус Ф2–Ф4
 * выводится из разбора: текущая фаза = самая дальняя пройденная, ниже неё — пройдены,
 * выше — впереди (что нужно сделать). Ориентир верных ходов. */
const PHASE_MAP = [
  { id: 'Ф1', name: 'Ф1 · Знакомство', goal: 'Первый контакт; мягко о работе', prePassed: true,
    moves: ['Установить первый контакт.', 'Мягкий вопрос о работе: «нравится тебе твоя работа?»'] },
  { id: 'Ф2', name: 'Ф2 · Доверие и цели', goal: 'Свой рассказ + вопросы о целях и деньгах',
    moves: ['Делиться своей историей (запар, семья, ипотека) — вызывает откровенность.',
      'Нативно спросить о целях и деньгах: «ты сам для чего стараешься то?», «вот тебе сколько нужно для комфортной жизни?»',
      'Отзеркаливать стиль собеседника; не спешить — вести фазу до конца.'] },
  { id: 'Ф3', name: 'Ф3 · Возражения и пруфы', goal: 'Разбить возражения, дать пруфы',
    moves: ['Не оставлять возражение необработанным: уточнить + довод по сути.',
      'Пруфы: скрин инсайдов с датой и временем внутри ВК + совет кодера (бывший яндексист).',
      'Вести клиента к выводу «подделать такую дату нельзя»; довести до вердикта.'] },
  { id: 'Ф4', name: 'Ф4 · Желание купить', goal: 'Нативно подвести к желанию купить',
    moves: ['Оператор сам берёт инсайд (пятница→суббота) и делится результатом.',
      'Приём «я же правильно понимаю, что я заработал?» — ждать реакцию клиента.',
      'Вытянуть вывод о везении; перевести на Прода (старт ~45 тыс).'] },
];

/* Каким фразам корпуса какая фаза подходит: подбор по ключевым словам — фазе соответствующие
 * фразы поднимаются наверх панели. Корпус взят из вторых половин сделок, поэтому Ф3/Ф4
 * покрывают чаще всего; Ф1/Ф2 — фразы про контакт, работу, цели и личное. */
const PHASE_CORPUS_WORDS = {
  'Ф1': /(работ|занят|как дела|отдых|привет|познаком|встреч|увидел)/,
  'Ф2': /(семь|дет|ипотек|цел|мечт|план|запар|устал|коп|деньг|зарат|стрем|хочу)/,
  'Ф3': /(рис|довер|подтвер|пруф|дат|скам|сомнен|поддел|провер|откаж|безопас)/,
  'Ф4': /(куп|оформ|депозит|прибыл|заработ|суббот|пятниц|беру|возьму|залечу|вложу|инсай)/,
};

function corpusSectionHtml(d) {
  const raw = d.corpus && d.corpus.length ? d.corpus : [];
  if (!raw.length) return '';
  // элементы могут быть объектами {text, ctx} (с ситуацией) или обычными строками (старый формат)
  const corpus = raw.map((x) => (typeof x === 'string'
    ? {text: x, ctx: ''}
    : {text: String((x && x.text) || ''), ctx: String((x && x.ctx) || '')}));
  const words = PHASE_CORPUS_WORDS[d.phase] || null;
  const ranked = corpus
    .map((it, i) => ({it, i, fit: words ? words.test(String(it.text).toLowerCase()) : false}))
    .sort((a, b) => (b.fit ? 1 : 0) - (a.fit ? 1 : 0));
  return '<details class="an-details"><summary>Готовые фразы из базы (' + corpus.length + ')' +
    '<span class="an-src an-src-base" title="фразы из сохранённых переписок операторов">база</span></summary>' +
    '<div class="an-details-body">' +
    '<div class="an-hint">Слова операторов из сохранённых переписок — образцы хода и стиля. Каждая ' +
    'фраза привязана к ситуации своего диалога: показано, на какую реплику клиента она была ответом ' +
    '(«было ответом на…») — бери её только когда в текущем диалоге похожая ситуация: тот же тип ' +
    'возражения или интереса; ситуация другая — напиши своё, не натягивай пример. Когда купивших ' +
    'сделок мало, добавлены фразы из незакрытых (отказ/пропал): бери из них стиль, но не сами ходы. ' +
    'Клик по фразе — она уходит в черновик; дословно не копируй, адаптируй под тон этого диалога. ' +
    'Если под фазу в базе ничего нет — ответ всё равно напишет ИИ по тексту этого диалога и сценарию ' +
    '(база лишь образцы, не обязательный источник). ' +
    (words
      ? '● — фразы, подходящие фазе ' + d.phase + ' (подняты наверх).'
      : 'Проанализируй диалог — фразы отсортируются под текущую фазу.') + '</div>' +
    ranked.map((r) => '<div class="an-sent" role="button" tabindex="0" data-corpus="' + r.i + '" title="взять фразу в черновик">' +
      '<span class="an-src an-src-base">база</span>' + (r.fit ? ' ● ' : ' ＋ ') + esc(r.it.text) +
      (r.it.ctx ? '<div class="an-ctx">было ответом на: «' + esc(r.it.ctx) + '»</div>' : '') + '</div>').join('') +
    '</div></details>';
}

function phaseMapHtml() {
  const d = lastResult && lastResult.ok ? lastResult.data : null;
  const cur = d && d.phase ? d.phase : '';
  const idx = PHASE_MAP.findIndex((p) => p.id === cur);
  const STATUS = {
    passed:  ['✓', 'пройдена', ['#E7F4EE', '#0F5C45']],
    current: ['●', 'идёт сейчас', ['#EEF1FC', '#1A3399']],
    needed:  ['○', 'впереди — что нужно', ['#EFEDE7', '#5B606B']],
  };
  let html = '<div class="an-hint">Карта сценария продажника: что пройдено и что ещё нужно. ' +
    (cur ? 'Текущая фаза определена по разбору диалога.' : 'Нажмите «▶ Проанализировать», чтобы увидеть статус фаз.') + '</div>';
  // движение по сценарию across разборов: как менялась фаза (старые → новые), уникальные переходы
  const phases = (lastHistory || []).map((h) => (h.data || {}).phase).filter(Boolean).reverse();
  const journey = phases.filter((p, i) => i === 0 || p !== phases[i - 1]);
  if (journey.length > 1) {
    html += '<div class="an-hint" style="margin-bottom:6px">Движение по сценарию: ' +
      journey.map((p) => esc(p)).join(' → ') + ' — видно продвижение по фазам.</div>';
  }
  html += PHASE_MAP.map((p, i) => {
    const status = p.prePassed ? 'passed'
      : idx === -1 ? 'needed' : (i < idx ? 'passed' : i === idx ? 'current' : 'needed');
    const [icon, label, tone] = STATUS[status];
    const isCur = status === 'current';
    return '<div class="an-phase' + (isCur ? ' an-phase-cur' : '') + '">' +
      '<div class="an-phase-head"><span class="an-phase-ic" style="color:' + tone[1] + '">' + icon + '</span>' +
      '<b>' + esc(p.name) + '</b>' +
      '<span class="an-pill" style="background:' + tone[0] + ';color:' + tone[1] + '">' + label + '</span></div>' +
      '<div class="an-hint">' + esc(p.goal) + '</div>' +
      (status !== 'passed'
        ? '<div class="an-moves">' + p.moves.map((m) => '<div class="an-item">• ' + esc(m) + '</div>').join('') + '</div>'
        : '') +
      '</div>';
  }).join('');
  return html;
}

/* ── Вкладки панели ───────────────────────────────────────────────────────── */
const TABS = [['razbor', 'Разбор'], ['karta', 'Карта фаз'], ['profil', 'Профиль'], ['dialog', 'Диалог'], ['istoriya', 'История']];

function fmtTime(at) {
  const d = new Date(at);
  const p = (n) => String(n).padStart(2, '0');
  return p(d.getDate()) + '.' + p(d.getMonth() + 1) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

function razborHtml() {
  if (collecting) {
    // идёт сбор: показываем прогресс (сколько сообщений уже собрано)
    return '<div class="an-card"><div class="an-k">Сбор диалога</div>' +
      '<div class="an-item">' + esc(collectStatus || 'Собираю весь диалог…') + '</div>' +
      '<div class="an-bar"><div class="an-bar-in"></div></div></div>';
  }
  if (analyzing) {
    // визуальное подтверждение, что анализ пошёл: полоса-прогресс, кнопка заблокирована
    return '<div class="an-card"><div class="an-k">Анализ пошёл</div>' +
      '<div class="an-item">Анализирую диалог… обычно 10–30 секунд</div>' +
      '<div class="an-bar"><div class="an-bar-in"></div></div></div>';
  }
  if (!lastResult) return '<div class="an-card"><div class="an-k">Как это работает — 3 шага</div>' +
    '<div class="an-item" style="margin:6px 0"><b>1 · Собрать весь диалог</b> — подтянем всю переписку сверху донизу.</div>' +
    '<div class="an-item" style="margin:6px 0"><b>2 · ▶ Проанализировать</b> — фаза сценария, состояние разговора, сигналы клиента.</div>' +
    '<div class="an-item" style="margin:6px 0"><b>3 · Взять вариант</b> — клик по фразе кладёт её в черновик, черновик — в чат (есть превью).</div>' +
    (collected.length
      ? '<div class="an-hint" style="margin-top:8px">Диалог уже собран (' + collected.length +
        ' сообщений) — можно сразу нажимать «▶ Проанализировать».</div>'
      : '<div class="an-hint" style="margin-top:8px">Совет: можно вставить текст вручную — вкладка «Диалог».</div>') +
    '</div>';
  if (!lastResult.ok) return '<div class="an-err">' + esc(lastResult.error || 'неизвестная ошибка') + '</div>';
  const d = lastResult.data;
  // закреплённая сводка: фаза + состояние + на что отвечаем — не уезжают при прокрутке
  let badges = '';
  if (d.phase) badges += pill('Фаза ' + d.phase, TONE_BLUE);
  if (d.state) badges += pill(d.state, STATE_TONES[d.state] || TONE_BLUE);
  let html = '<div class="an-summary">' +
    (badges ? '<div style="margin-bottom:6px">' + badges + '</div>' : '') +
    (d.anchor ? '<div class="an-sum"><span class="an-sum-ic">💬</span><div><b>Отвечаем на:</b> «' + esc(d.anchor) + '»</div></div>' : '') +
    (d.scenario_step ? '<div class="an-sum"><span class="an-sum-ic">✅</span><div><b>Отработано:</b> ' + esc(d.scenario_step) + '</div></div>' : '') +
    (d.next_step ? '<div class="an-sum"><span class="an-sum-ic">➡️</span><div><b>Дальше по сценарию:</b> ' + esc(d.next_step) + '</div></div>' : '') +
    '</div>';
  // секция «Диагноз» — почему такая фаза и состояние
  if (d.phase_why || d.state_why) {
    html += '<details class="an-details" open><summary>Диагноз</summary><div class="an-details-body">' +
      (d.phase_why ? '<div class="an-hint">' + esc(d.phase_why) + '</div>' : '') +
      (d.state_why ? '<div class="an-hint">' + esc(d.state_why) + '</div>' : '') +
      '</div></details>';
  }
  // секция «Сигналы клиента» — ключевые моменты подсвечены по типу
  if (d.signals && d.signals.length) {
    html += '<details class="an-details" open><summary>Сигналы клиента</summary><div class="an-details-body">' +
      d.signals.map((s) => {
        const tn = signalTone(s);
        return '<span class="an-chip" style="background:' + tn[0] + ';color:' + tn[1] + ';border-color:' + tn[2] + '" ' +
          'title="' + esc(tn[3]) + '">' + esc(s) + '</span>';
      }).join('') +
      '</div></details>';
  }
  // секция «Что отправить» — конструктор: фразы вариантов кликабельны + готовые варианты.
  // Источник каждой фразы помечен: ИИ — сгенерировано под этот диалог, база — из сохранённых переписок
  if (d.variants && d.variants.length) {
    html += '<details class="an-details" id="an-variants" open><summary>Что отправить</summary><div class="an-details-body">' +
      '<div class="an-card"><div class="an-k">Ваш черновик — соберите свой ответ</div>' +
      '<details class="an-hintbox"><summary>как собирать ответ — 2 способа</summary>' +
      '<div class="an-hint">Кликните «＋» под фразой ИЛИ выделите любой кусок мышкой ' +
      'в вариантах ниже и нажмите «взять выделенное» — основу одного и конец другого. ' +
      'Метки источников: <span class="an-src an-src-ai">ИИ</span> — сгенерировано моделью под этот диалог, ' +
      '<span class="an-src an-src-base">база</span> — фраза из сохранённых переписок операторов.</div></details>' +
      '<textarea class="an-in" id="an-draft" aria-label="Черновик ответа" placeholder="Собранный ответ появится здесь…">' + esc(draftText) + '</textarea>' +
      '<button class="an-copy" id="an-draft-grab" style="width:100%;margin-bottom:6px">✂ ＋ взять выделенное мышкой</button>' +
      '<div style="display:flex;gap:8px">' +
      '<button class="an-copy" id="an-draft-copy" style="flex:1">📋 Копировать черновик</button>' +
      '<button class="an-copy" id="an-draft-clear" style="flex:1">🗑 Очистить</button>' +
      '</div>' +
      previewHtml() +
      '</div>' +
      '<button class="an-copy" id="an-regen" style="width:auto;margin:0 0 8px">⟳ Перегенерировать — другие подходы</button>' +
      d.variants.map((v, i) => '<div class="an-card"><div class="an-k">Вариант ' + (i + 1) +
        '<span class="an-src an-src-ai" title="источник: сгенерировано моделью под этот диалог">истч: ИИ</span></div>' +
        '<div class="an-item" style="white-space:pre-wrap">' + esc(v.text) + '</div>' +
        (v.why ? '<div class="an-why">' + esc(v.why) + '</div>' : '') +
        '<details class="an-sents-wrap"><summary>фразы — собирать ответ по кускам</summary>' +
        '<div class="an-sents" style="border-top:none;padding-top:4px">' + splitSentences(v.text).map((s, j) =>
          '<div class="an-sent" role="button" tabindex="0" data-sent="' + i + '|' + j + '" title="взять фразу в черновик">＋ ' + esc(s) + '</div>').join('') +
        '</div></details>' +
        '<div style="display:flex;gap:8px">' +
        '<button class="an-copy" data-copy="' + i + '" style="flex:1">📋 Копировать</button>' +
        '<button class="an-copy" data-regen="' + i + '" style="flex:1" title="Сгенерировать заново только этот вариант (другой подход и формулировки); остальные сохранятся">⟳ Перегенерировать этот</button></div></div>').join('') +
      '</div></details>';
  }
  // фразы из базы (сохранённые переписки) как образцы хода — подбор под текущую фазу
  html += corpusSectionHtml(d);
  return html;
}

function istoriyaHtml() {
  if (!lastHistory.length) return '<div class="an-hint">Пока ни одного разбора по этому диалогу.</div>';
  return lastHistory.map((h, i) => {
    const d = h.data || {};
    let badges = '';
    if (d.phase) badges += pill('Фаза ' + d.phase, TONE_BLUE);
    if (d.state) badges += pill(d.state, STATE_TONES[d.state] || TONE_BLUE);
    return '<div class="an-card"><div class="an-meta">' + fmtTime(h.at) + ' · ' +
      (h.count ? h.count + ' сообщений' : 'диалог не собран') + '</div>' +
      '<div style="margin:4px 0">' + badges + '</div>' +
      '<button class="an-copy" data-show="' + i + '">Показать этот разбор</button></div>';
  }).join('');
}

/* ── Ручной ввод текста (запасной путь, если сборщик что-то пропустил) ────── */
function manualSectionHtml(open) {
  return '<details class="an-details"' + (open ? ' open' : '') + '><summary>Вставить текст вручную</summary>' +
    '<div class="an-details-body">' +
    '<div class="an-hint">Если сборщик что-то пропустил — вставьте переписку сюда ' +
    '(«Оператор: …» / «Клиент: …», с новой строки).</div>' +
    '<textarea class="an-in" id="an-manual" aria-label="Текст диалога для разбора" placeholder="Оператор: …\nКлиент: …"></textarea>' +
    '<button class="an-analyze" id="an-manual-go" style="width:100%">▶ Проанализировать текст</button>' +
    '</div></details>';
}

/* ── Вкладка «Диалог»: что именно собрано и в каком порядке — для проверки ── */
function dialogTabHtml() {
  // пузыри как в VK: оператор справа (синеватые), клиент слева; метка стороны тихая,
  // у реплик без метки — только время, без капс-«БЕЗ МЕТКИ СТОРОНЫ» на каждую строку
  const meta = (m) => {
    const label = m.side === 'op' ? 'Оператор' : m.side === 'cl' ? 'Клиент' : '';
    return (label ? label + (m.when ? ' · ' : '') : '') + (m.when ? esc(m.when) : '');
  };
  if (!collected.length) {
    return '<div class="an-hint">Диалог пока не собран. Нажмите «⬆ Собрать весь диалог» выше — ' +
      'или вставьте текст вручную ниже.</div>' + manualSectionHtml(true);
  }
  const complete = collectionComplete
    ? '<span class="an-chip" style="background:#E7F4EE;color:#0F5C45;border-color:#BFE3D2">✓ весь диалог собран</span>'
    : '<span class="an-chip" style="background:#FBEFD9;color:#6B3F00;border-color:#EAD9B8">⚠ возможен пропуск — нажмите «Собрать весь диалог»</span>';
  return '<div class="an-meta">Собрано сообщений: ' + collected.length + ' ' + complete +
    ' — порядок как в диалоге (сверху старые, снизу свежие).</div>' +
    '<div class="an-dlg-list">' + collected.map((m) =>
      '<div class="an-dlg' + (m.side === 'op' ? ' an-dlg-op' : m.side === 'cl' ? ' an-dlg-cl' : '') + '">' +
      (meta(m) ? '<div class="an-dlg-meta">' + meta(m) + '</div>' : '') +
      '<div class="an-dlg-text">' + esc(m.text) + '</div></div>').join('') + '</div>' +
    manualSectionHtml(false);
}

/* ── Сборка панели: шапка + вкладки (со счётчиками) + тулбар + содержимое ──── */
function renderPanel() {
  ensureStyle();
  if (!panel) {
    panel = document.createElement('div');
    panel.id = 'analis-live-panel';
    document.body.appendChild(panel);
  }
  applyPanelSize();
  const busy = collecting || analyzing;
  // шапка: название + закрытие (кнопки действий ушли в тулбар под вкладками);
  // весь блок липнет к верху при прокрутке — вкладки и кнопки всегда под рукой;
  // .an-body — единственный скроллируемый слой, ручки живут на внешней оболочке панели
  const prevBody = panel.querySelector('.an-body');
  const keepScroll = prevBody ? prevBody.scrollTop : 0;
  let html = '<div class="an-body"><div class="an-sticky"><div class="an-h"><b>Analis · разбор диалога</b>' +
    '<button class="an-close" id="analis-close" aria-label="Закрыть панель" title="Закрыть панель">✕</button></div>' +
    '<div class="an-tabs">' + TABS.map(([id, name]) => {
      const count = id === 'dialog' ? collected.length : id === 'istoriya' ? lastHistory.length : 0;
      const cnt = count ? '<span class="an-count">(' + count + ')</span>' : '';
      return '<button class="an-tab' + (currentTab === id ? ' on' : '') + '" data-tab="' + id + '">' +
        name + cnt + '</button>';
    }).join('') + '</div>' +
    // тулбар действий: две кнопки на всю ширину, без переносов
    '<div class="an-toolbar">' +
    '<button class="an-tool" id="an-collect"' + (busy ? ' disabled' : '') + '>⬆ Собрать весь диалог</button>' +
    '<button class="an-analyze" id="an-analyze"' + (busy ? ' disabled' : '') + '>▶ Проанализировать</button>' +
    '</div></div>';
  const wide = panel.offsetWidth >= PANEL_WIDE_MIN;
  const main = currentTab === 'razbor' ? razborHtml()
    : currentTab === 'karta' ? phaseMapHtml()
    : currentTab === 'profil' ? profileSectionHtml((lastProfile || {}).profile || {}, (lastProfile || {}).marks || {})
    : currentTab === 'dialog' ? dialogTabHtml()
    : istoriyaHtml();
  if (wide && currentTab === 'razbor') {
    // широкий режим: разбор слева, справа — карта фаз и профиль под рукой
    html += '<div class="an-cols"><div class="an-main">' + main + '</div>' +
      '<div class="an-side">' +
      '<div class="an-side-title">Карта фаз</div>' + phaseMapHtml() +
      '<div class="an-side-title" style="margin-top:12px">Профиль клиента</div>' +
      profileSectionHtml((lastProfile || {}).profile || {}, (lastProfile || {}).marks || {}) +
      '</div></div>';
  } else {
    html += main;
  }
  // плавающий переход к вариантам: в длинном разборе они далеко — кнопка липнет к низу
  const nv = lastResult && lastResult.ok && lastResult.data && Array.isArray(lastResult.data.variants)
    ? lastResult.data.variants.length : 0;
  if (currentTab === 'razbor' && !collecting && !analyzing && nv) {
    html += '<button class="an-jump" id="an-jump" title="перейти к вариантам ответа">↓ ' +
      nv + ' варианта</button>';
  }
  html += '</div>';   // закрыть .an-body
  html += '<div class="an-rz-top" data-rz="top" title="потяни за край — высота"></div>' +
    '<div class="an-rz-left" data-rz="left" title="потяни за край — ширина"></div>' +
    '<div class="an-resize" data-rz="corner" title="уголок — тяни от панели: больше"></div>';
  panel.innerHTML = html;
  panel.querySelector('.an-body').scrollTop = keepScroll;   // перерисовка не сбрасывает прокрутку
  bindPanelHandlers();
}

async function bindPanelHandlers() {
  panel.querySelectorAll('[data-tab]').forEach((b) => b.addEventListener('click', () => {
    currentTab = b.dataset.tab;
    renderPanel();
    savePanelState();
  }));
  panel.querySelector('#analis-close').addEventListener('click', closePanel);
  const col = panel.querySelector('#an-collect');
  if (col) col.addEventListener('click', () => autoScrollCollect(true));
  panel.querySelector('#an-analyze').addEventListener('click', () => analyze());
  // ручной ввод (запасной путь): взять текст из textarea и проанализировать его
  const mg = panel.querySelector('#an-manual-go');
  if (mg) mg.addEventListener('click', () => {
    const ta = panel.querySelector('#an-manual');
    const t = (ta ? ta.value.trim() : '');
    if (!t) {
      lastResult = {ok: false, error: 'Вставьте текст диалога в поле выше'};
      renderPanel();
      return;
    }
    analyze(t);
  });
  const d = lastResult && lastResult.ok ? lastResult.data : null;
  panel.querySelectorAll('[data-copy]').forEach((b) => b.addEventListener('click', () => {
    navigator.clipboard.writeText((d.variants[+b.dataset.copy] || {}).text || '');
    b.textContent = 'Скопировано ✓';
  }));
  // перегенерация ответов: прошлые варианты уходят в avoid, чтобы сервер их не повторял
  const rg = panel.querySelector('#an-regen');
  if (rg) rg.addEventListener('click', () => {
    const prev = d && d.variants ? d.variants.map((v) => v.text) : [];
    analyze(dialogText(), prev);
  });
  // перегенерация одного варианта: только эта позиция, остальные не трогаем
  panel.querySelectorAll('[data-regen]').forEach((b) => b.addEventListener('click', () => {
    const i = +b.dataset.regen;
    const prev = d && d.variants && d.variants[i] ? [d.variants[i].text] : [];
    analyze(dialogText(), prev, i);
  }));
  // конструктор: клик «＋» на фразе — добавить в черновик; черновик редактируем и сохраняется
  const draftTa = panel.querySelector('#an-draft');
  panel.querySelectorAll('.an-sent[data-sent]').forEach((b) => b.addEventListener('click', () => {
    const [vi, si] = b.dataset.sent.split('|').map(Number);
    const v = d && d.variants ? d.variants[vi] : null;
    if (!v) return;
    const sent = splitSentences(v.text)[si];
    if (!sent) return;
    draftText = draftText ? draftText + ' ' + sent : sent;
    if (draftTa) draftTa.value = draftText;
    chrome.storage.local.set({[draftKey()]: draftText});
    refreshPreview();
    b.textContent = '✓ взято';
    setTimeout(() => { b.textContent = '＋ ' + sent; }, 1200);
  }));
  // готовые фразы корпуса: клик — фраза уходит в черновик (образец хода, адаптируй под тон)
  panel.querySelectorAll('[data-corpus]').forEach((b) => b.addEventListener('click', () => {
    const it = d && d.corpus ? d.corpus[+b.dataset.corpus] : null;
    const t = it ? (typeof it === 'string' ? it : String(it.text || '')) : '';
    if (!t) return;
    const orig = b.textContent;
    draftText = draftText ? draftText + ' ' + t : t;
    if (draftTa) draftTa.value = draftText;
    chrome.storage.local.set({[draftKey()]: draftText});
    refreshPreview();
    b.textContent = '✓ взято';
    setTimeout(() => { b.textContent = orig; }, 1200);
  }));
  // клавиатурная доступность фраз: Enter/Space — взять в черновик
  panel.querySelectorAll('.an-sent').forEach((b) => b.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); b.click(); }
  }));
  if (draftTa) draftTa.addEventListener('input', () => {
    draftText = draftTa.value;
    chrome.storage.local.set({[draftKey()]: draftText});
    refreshPreview();
  });
  const dc = panel.querySelector('#an-draft-copy');
  if (dc) dc.addEventListener('click', () => {
    navigator.clipboard.writeText(draftText || '');
    dc.textContent = 'Скопировано ✓';
  });
  const dz = panel.querySelector('#an-draft-clear');
  if (dz) dz.addEventListener('click', () => {
    draftText = '';
    if (draftTa) draftTa.value = '';
    chrome.storage.local.set({[draftKey()]: ''});
    refreshPreview();
  });
  // полная вариативность: любой фрагмент, выделенный мышкой в вариантах, — в черновик.
  // слушаем pointerdown (до клика), чтобы выделение ещё живо
  const dg = panel.querySelector('#an-draft-grab');
  if (dg) dg.addEventListener('pointerdown', () => {
    const sel = window.getSelection();
    const txt = sel ? String(sel.toString()).trim() : '';
    if (!txt) {
      dg.textContent = 'ничего не выделено — выдели кусок в варианте';
      setTimeout(() => { dg.textContent = '✂ ＋ взять выделенное мышкой'; }, 1500);
      return;
    }
    draftText = draftText ? draftText + ' ' + txt : txt;
    if (draftTa) draftTa.value = draftText;
    chrome.storage.local.set({[draftKey()]: draftText});
    sel.removeAllRanges();
    refreshPreview();
    dg.textContent = '✓ взято: ' + txt.slice(0, 40);
    setTimeout(() => { dg.textContent = '✂ ＋ взять выделенное мышкой'; }, 1500);
  });
  panel.querySelectorAll('[data-show]').forEach((b) => b.addEventListener('click', () => {
    const h = lastHistory[+b.dataset.show];
    if (!h) return;
    lastResult = {ok: true, data: h.data};
    currentTab = 'razbor';
    renderPanel();
    savePanelState();
  }));
  // плавающая кнопка: раскрыть секцию «Что отправить» и прокрутить к ней
  const jm = panel.querySelector('#an-jump');
  if (jm) jm.addEventListener('click', () => {
    const t = panel.querySelector('#an-variants');
    if (!t) return;
    t.open = true;
    t.scrollIntoView({behavior: 'smooth', block: 'start'});
  });
  refreshPreview();                            // превью сразу показывает текущий черновик
  bindResizeHandles();
}

/* ── Ресайз панели: верхний край — высота, левый — ширина, уголок — оба.
   Двойной клик по ручке сбрасывает размер, изменение окна браузера
   зажимает панель обратно (иначе она уезжала бы за край). ─────────────────── */
let rzWinBound = false;

function bindResizeHandles() {
  if (!panel) return;
  panel.querySelectorAll('[data-rz]').forEach((h) => {
    h.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      const mode = h.dataset.rz;               // 'top' | 'left' | 'corner'
      const sx = e.clientX, sy = e.clientY;
      const sw = panel.offsetWidth, sh = panel.offsetHeight;
      const move = (ev) => {
        const s = {w: sw, h: sh};
        if (mode === 'top') {
          // верхний край: тянем вверх — панель растёт, вниз — убывает
          s.h = Math.max(PANEL_MIN_H, Math.min(sh + (sy - ev.clientY), window.innerHeight - 84));
        }
        if (mode === 'left') {
          // левый край: тянем влево — растёт, вправо — убывает
          s.w = Math.max(PANEL_MIN_W, Math.min(sw + (sx - ev.clientX), window.innerWidth - 36));
        }
        if (mode === 'corner') {
          // уголок стоит у правого нижнего (панель закреплена за bottom/right):
          // тянем ОТ панели (вниз-вправо) — больше, К панели (вверх-влево) — меньше.
          // Раньше была та же формула что у верхнего края — вниз-вправо давало «меньше», и
          // казалось, что панель только растёт.
          s.h = Math.max(PANEL_MIN_H, Math.min(sh + (ev.clientY - sy), window.innerHeight - 84));
          s.w = Math.max(PANEL_MIN_W, Math.min(sw + (ev.clientX - sx), window.innerWidth - 36));
        }
        panel.style.width = s.w + 'px';
        panel.style.height = s.h + 'px';
        panelSize = s;
      };
      const up = () => {
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', up);
        if (panelSize) chrome.storage.local.set({[sizeKey]: panelSize});
        renderPanel();                          // пересобрать раскладку: wide ↔ узкая
      };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
    });
    // dblclick-сброс убран: таблетка выглядит как кнопка, и случайное двойное нажатие
    // прыгало на дефолтный размер («окно само стало больше»)
  });
}

function bindResizeWindowClamp() {
  if (rzWinBound) return;
  rzWinBound = true;
  window.addEventListener('resize', () => { if (panelOpen && panel) applyPanelSize(); });
}

/* ── Подтянуть сохранённое состояние панели (разбор, вкладка, профиль, история) ── */
async function loadPanelState() {
  const pk = panelKey();
  const hk = historyKey();
  const profKey = 'profile:' + dialogKey;
  const dk = draftKey();
  const stored = await chrome.storage.local.get([pk, hk, profKey, dk]);
  const panelState = stored[pk];
  lastProfile = stored[profKey] || null;
  lastHistory = stored[hk] || [];
  draftText = stored[dk] || '';
  return panelState;
}

/* ── Общая кнопка только открывает/закрывает панель; анализ — по кнопке внутри ── */
async function togglePanel() {
  if (panel && panelOpen) { closePanel(); return; }
  await loadPanelSize();
  const stored = await loadPanelState();
  lastResult = (stored && stored.result) || null;   // есть прошлый разбор — показать его
  currentTab = (stored && stored.tab) || 'razbor';
  updateCount();                                    // бейдж фазы/состояния подтянуть
  panelOpen = true;
  renderPanel();                                    // нет разбора — панель пустая, запуск по кнопке
}

function closePanel() {
  if (panel) { panel.remove(); panel = null; }
  panelOpen = false;
  savePanelState();
}

async function handleResult(res) {
  analyzing = false;
  lastResult = res;
  lastAnalyzedCount = collected.length;   // этот сбор уже разобран — авто-обновление ждёт новых сообщений
  panelOpen = true;
  currentTab = 'razbor';
  if (res.ok && res.data) {
    const hist = (await chrome.storage.local.get(historyKey()))[historyKey()] || [];
    hist.unshift({at: Date.now(), count: collected.length, data: res.data});
    lastHistory = hist.slice(0, 10);
    chrome.storage.local.set({[historyKey()]: lastHistory});
  }
  renderPanel();
  savePanelState();
  updateCount();                        // бейдж фазы/состояния на кнопке
}

function analyze(text, avoid, regen) {
  const t = text || dialogText();
  if (!t) {
    // Пустой сбор имеет две разные причины: на странице нет диалога или селекторы не совпали
    const onDialog = firstMatches(SELECTORS.bubbles, document.body, 1).length > 0;
    lastResult = {ok: false, error: onDialog
      ? 'Не удалось собрать диалог: сообщения на странице видны, но селекторы не совпали с вёрсткой VK — ' +
        'поправьте SELECTORS в content.js или вставьте текст вручную во всплывающем окне расширения.'
      : 'На этой странице нет открытого диалога (список или лента). Откройте переписку и нажмите ' +
        '«Анализ диалога» снова — или вставьте текст вручную во всплывающем окне расширения.'};
    panelOpen = true;
    renderPanel();
    savePanelState();
    return;
  }
  if (button) {
    const b = button.querySelector('#analis-live-go');
    if (b) b.textContent = 'Анализирую…';
  }
  analyzing = true;
  panelOpen = true;
  renderPanel();                          // панель сразу показывает «анализ пошёл»
  chrome.runtime.sendMessage({type: 'analyze', text: t, avoid: avoid || null, regen: regen == null ? null : regen, chat_id: dialogKey || null}, async (res) => {
    updateCount();
    analyzing = false;
    if (chrome.runtime.lastError) {
      handleResult({ok: false, error: 'Расширение не ответило: ' + chrome.runtime.lastError.message});
      return;
    }
    const r = res || {ok: false, error: 'пустой ответ'};
    if (r.ok && r.data && r.data.profile) {
      lastProfile = await mergeProfile(r.data.profile);
    }
    // Перегенерация одного варианта: заменяем только позицию regen, остальные сохраняем
    if (regen != null && r.ok && r.data && Array.isArray(r.data.variants) && r.data.variants.length) {
      const oldV = lastResult && lastResult.ok && lastResult.data && lastResult.data.variants
        ? lastResult.data.variants.slice() : [];
      const merged = oldV.slice();
      if (regen >= 0 && regen < oldV.length) merged[regen] = r.data.variants[0];
      else merged.push(r.data.variants[0]);            // индекс вне старых вариантов — дописываем, без «дыр»
      lastResult = {ok: true, data: Object.assign({}, r.data, {variants: merged})};
      analyzing = false;
      renderPanel();
      savePanelState();
      return;
    }
    handleResult(r);
  });
}

/* ── Наблюдение за новыми сообщениями ───────────────────────────────────── */

let debounceTimer = null;
const observer = new MutationObserver(() => {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => { scan(); mountButton(); }, RESCAN_DEBOUNCE_MS);
});

async function start() {
  restore();
  scan();
  mountButton();
  await loadPanelSize();
  // если панель была открыта для этого диалога — восстановить с последним результатом
  const stored = await loadPanelState();
  if (stored && stored.open && stored.result) {
    lastResult = stored.result;
    currentTab = stored.tab || 'razbor';
    panelOpen = true;
    renderPanel();
    updateCount();                                 // бейдж фазы/состояния после восстановления
  }
  observer.observe(document.body, {childList: true, subtree: true});
  bindResizeWindowClamp();                     // ресайз окна браузера — зажать панель обратно в экран
  // автосбор НЕ запускается сам — только по кнопке «⬆ Собрать весь диалог» в панели,
  // чтобы не дергать прокруткой без запроса пользователя
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', start);
} else {
  start();
}
