/* Аналис: фоновый воркер расширения.
 * Хранит адрес сервера анализис и шлёт текст диалога на POST /live/analyze.
 * Авторизация: cookie сессии и csrf_token с того же домена — их подставляет браузер
 * (для хоста расширению дан доступ), csrf-токен дополнительно уходит заголовком x-csrf-token.
 */

const SERVER_KEY = 'serverUrl';
const DEFAULT_SERVER = 'http://185.237.206.142:8082';   // наш прод; можно переопределить в popup

async function getServer() {
  const data = await chrome.storage.local.get(SERVER_KEY);
  return (data[SERVER_KEY] || DEFAULT_SERVER).trim().replace(/\/+$/, '');
}

async function analyze(text) {
  const base = await getServer();
  if (!base) {
    return {ok: false, error: 'Адрес сервера не задан. Откройте всплывающее окно расширения и сохраните адрес.'};
  }
  // Адрес сервера разрешён в manifest.json (host_permissions); чужой адрес — ошибка с пояснением
  const origin = new URL(base).origin;
  const granted = await chrome.permissions.contains({origins: [origin + '/*']});
  if (!granted) {
    return {ok: false, error: 'Этот адрес не разрешён расширением. В манифесте зашит только ' +
      DEFAULT_SERVER + ' — другой адрес добавляется правкой manifest.json (host_permissions).'};
  }
  const csrf = await chrome.cookies.get({url: base, name: 'csrf_token'});
  const resp = await fetch(base + '/live/analyze', {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'x-csrf-token': csrf ? csrf.value : ''},
    body: JSON.stringify({text}),
  }).catch((e) => ({status: 0, error: String(e)}));
  if (!resp || resp.status === 0) {
    return {ok: false, error: 'Сервер недоступен: ' + ((resp && resp.error) || 'сеть')};
  }
  if (resp.status === 401 || resp.status === 403) {
    return {ok: false, error: 'Сессия истекла — войдите на сайт анализис в этом же браузере и повторите.'};
  }
  let data = null;
  try { data = await resp.json(); } catch (e) { /* тело не JSON */ }
  if (!resp.ok || !data) {
    return {ok: false, error: 'Сервер ответил кодом ' + resp.status};
  }
  if (data.error) return {ok: false, error: data.error};
  return {ok: true, data};
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === 'analyze') {
    analyze(msg.text || '').then(sendResponse);
    return true;                                 // ответ асинхронный
  }
  return false;
});
