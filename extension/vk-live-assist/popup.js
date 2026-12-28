/* Всплывающее окно: адрес сервера + ручной анализ вставленного текста. */

const SERVER_KEY = 'serverUrl';
const CODE_KEY = 'agentKey';

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function render(res) {
  const box = document.getElementById('result');
  if (!res.ok) {
    box.innerHTML = '<div class="err">Ошибка: ' + esc(res.error) + '</div>';
    return;
  }
  const d = res.data;
  let html = '<div class="ok">';
  if (d.phase) html += 'Фаза: ' + esc(d.phase) + (d.phase_why ? ' — ' + esc(d.phase_why) : '') + '<br>';
  if (d.state) html += 'Состояние: ' + esc(d.state) + (d.state_why ? ' — ' + esc(d.state_why) : '') + '<br>';
  if (d.anchor) html += 'Отвечаем на: «' + esc(d.anchor) + '»<br>';
  if (d.signals && d.signals.length) html += 'Сигналы: ' + d.signals.map((s) => '«' + esc(s) + '»').join(', ') + '<br>';
  html += '</div><div><b>Варианты ответа:</b></div>';
  (d.variants || []).forEach((v) => {
    html += '<div style="margin:8px 0;white-space:pre-wrap">' + esc(v.text) + '</div>' +
      (v.why ? '<div class="hint">' + esc(v.why) + '</div>' : '');
  });
  box.innerHTML = html;
}

document.addEventListener('DOMContentLoaded', async () => {
  // Номер версии виден сразу: в попапе и в chrome://extensions — чтобы понять, что установлено
  document.getElementById('ver').textContent = 'Версия расширения: ' + chrome.runtime.getManifest().version;
  const data = await chrome.storage.local.get([SERVER_KEY, CODE_KEY]);
  document.getElementById('server').value = data[SERVER_KEY] || '';
  document.getElementById('code').value = data[CODE_KEY] || '';

  document.getElementById('saveCode').addEventListener('click', async () => {
    const code = document.getElementById('code').value.trim();
    const status = document.getElementById('codeStatus');
    if (!code) {
      status.innerHTML = '<span class="err">Вставьте код пропуска (или полную ссылку …/a/…/)</span>';
      return;
    }
    await chrome.storage.local.set({[CODE_KEY]: code});
    status.innerHTML = '<span class="ok">Код сохранён — кнопка на странице VK работает без входа на сайт.</span>';
  });

  document.getElementById('save').addEventListener('click', async () => {
    const url = document.getElementById('server').value.trim();
    const status = document.getElementById('saveStatus');
    if (!/^https?:\/\/.+/.test(url)) {
      status.innerHTML = '<span class="err">Адрес начинается с http:// или https://</span>';
      return;
    }
    // Доступ к адресу уже зашит в manifest.json (host_permissions) — запрос разрешений не нужен
    await chrome.storage.local.set({[SERVER_KEY]: url.replace(/\/+$/, '')});
    status.innerHTML = '<span class="ok">Сохранено. Войдите на сайт анализис в этом браузере — ' +
      'расширение возьмёт сессию автоматически.</span>';
  });

  document.getElementById('go').addEventListener('click', () => {
    const text = document.getElementById('manual').value.trim();
    if (!text) {
      document.getElementById('result').innerHTML = '<div class="err">Вставьте текст диалога</div>';
      return;
    }
    document.getElementById('result').innerHTML = '<div class="hint">Анализирую…</div>';
    chrome.runtime.sendMessage({type: 'analyze', text}, (res) => {
      if (chrome.runtime.lastError) {
        render({ok: false, error: chrome.runtime.lastError.message});
        return;
      }
      render(res || {ok: false, error: 'пустой ответ'});
    });
  });
});
