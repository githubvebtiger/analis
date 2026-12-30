/* Аналис: фоновый воркер расширения.
 * Хранит адрес сервера анализис и шлёт текст диалога на POST /live/analyze.
 * Авторизация: cookie сессии и csrf_token с того же домена — их подставляет браузер
 * (для хоста расширению дан доступ), csrf-токен дополнительно уходит заголовком x-csrf-token.
 */

const SERVER_KEY = 'serverUrl';
const CODE_KEY = 'agentKey';
const DEFAULT_SERVER = 'http://185.237.206.142:8082';   // наш прод; можно переопределить в popup

function tokenFromCode(raw) {
  // Поле «Код доступа» принимает и сам код, и полную ссылку вида …/a/<код>/… — берём код
  const s = (raw || '').trim();
  const m = s.match(/\/a\/([^/?#\s]+)/);
  return m ? m[1] : s;
}

async function getServer() {
  const data = await chrome.storage.local.get(SERVER_KEY);
  return (data[SERVER_KEY] || DEFAULT_SERVER).trim().replace(/\/+$/, '');
}

async function analyze(text, avoid, regen, chatId) {
  const base = await getServer();
  if (!base) {
    return {ok: false, error: 'Адрес сервера не задан. Откройте всплывающее окно расширения и сохраните адрес.'};
  }
  // Адрес сервера разрешён в manifest.json (host_permissions); чужой адрес — ошибка с пояснением
  const origin = new URL(base).origin;
  const granted = chrome.permissions && chrome.permissions.contains
    ? await chrome.permissions.contains({origins: [origin + '/*']}) : true;
  if (!granted) {
    return {ok: false, error: 'Этот адрес не разрешён расширением. В манифесте зашит только ' +
      DEFAULT_SERVER + ' — другой адрес добавляется правкой manifest.json (host_permissions).'};
  }
  const stored = await chrome.storage.local.get([SERVER_KEY, CODE_KEY]);
  const code = tokenFromCode(stored[CODE_KEY]);
  // Два входа на сервер: с кодом пропуска (вход на сайт не нужен) или по cookie сессии
  let url = base + '/live/analyze';
  const headers = {'Content-Type': 'application/json'};
  if (code) {
    url = base + '/a/' + code + '/live/analyze';
  } else {
    const csrf = await chrome.cookies.get({url: base, name: 'csrf_token'});
    headers['x-csrf-token'] = csrf ? csrf.value : '';
  }
  const payload = {text};
  if (avoid && avoid.length) payload.avoid = avoid;
  if (regen != null) payload.regen = regen;
  // Память чата на сервере: фаза фиксируется между вызовами, повторные ходы не предлагаются
  if (chatId && typeof chatId === 'string' && chatId.trim()) payload.chat_id = chatId.trim().slice(0, 200);
  const resp = await fetch(url, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
  }).catch((e) => ({status: 0, error: String(e)}));
  if (!resp || resp.status === 0) {
    return {ok: false, error: 'Сервер недоступен: ' + ((resp && resp.error) || 'сеть')};
  }
  // Сначала сообщения, которые объясняют ДЕЙСТВИЕ (код не сохранён, пропуск истёк),
  // потом текст ошибки сервера, потом общий код — если тело не разобрано.
  let data = null;
  try { data = await resp.json(); } catch (e) { /* тело не JSON */ }
  if (resp.status === 401 && !code) {
    return {ok: false, error: 'Запрос ушёл по сессии сайта — кода доступа нет. Откройте настройки ' +
      'расширения (попап), вставьте код из админки и нажмите «Сохранить код» — дождитесь надписи ' +
      '«Код сохранён». Если код уже сохранён — поставьте последнюю версию расширения.'};
  }
  if (resp.status === 403 && code) {
    return {ok: false, error: 'Код доступа недействителен или истёк — попросите новый пропуск в админке.'};
  }
  if (data && data.error) return {ok: false, error: data.error};
  if (!resp.ok || !data) {
    return {ok: false, error: 'Сервер ответил кодом ' + resp.status};
  }
  return {ok: true, data};
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === 'analyze') {
    analyze(msg.text || '', msg.avoid || null, msg.regen == null ? null : msg.regen, msg.chat_id || null).then(sendResponse);
    return true;                                 // ответ асинхронный
  }
  return false;
});
