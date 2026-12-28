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
  let html = '';
  if (d.phase || d.state) {
    html += '<div style="margin:8px 0">';
    if (d.phase) html += '<span class="pill">Фаза ' + esc(d.phase) + '</span>';
    if (d.state) html += '<span class="pill">' + esc(d.state) + '</span>';
    html += '</div>';
    if (d.phase_why) html += '<div class="hint">' + esc(d.phase_why) + '</div>';
    if (d.state_why) html += '<div class="hint">' + esc(d.state_why) + '</div>';
    if (d.anchor) html += '<div class="hint">Отвечаем на: «' + esc(d.anchor) + '»</div>';
  }
  if (d.signals && d.signals.length) html += '<div class="hint">Сигналы: ' + d.signals.map((s) => '«' + esc(s) + '»').join(', ') + '</div>';
  const prof = d.profile || {};
  const labels = {facts: 'Известно о клиенте', objections: 'Возражения', agreements: 'Договорённости'};
  for (const k of Object.keys(labels)) {
    const items = prof[k] || [];
    if (!items.length) continue;
    html += '<div class="res-item"><div class="k">' + labels[k] + '</div>' +
      items.map((s) => '<div class="txt">• ' + esc(s) + '</div>').join('') + '</div>';
  }
  html += '<div style="font-weight:600;margin:10px 0 2px;font-size:14px;color:#17191E">Варианты ответа</div>';
  (d.variants || []).forEach((v, i) => {
    html += '<div class="res-item"><div class="k">Вариант ' + (i + 1) + '</div><div class="txt">' + esc(v.text) + '</div>' +
      (v.why ? '<div class="why">' + esc(v.why) + '</div>' : '') +
      '<button class="copy" data-copy="' + encodeURIComponent(v.text) + '">📋 Копировать</button></div>';
  });
  box.innerHTML = html;
  // Кнопки копирования в результатах
  box.querySelectorAll('.copy').forEach((b) => b.addEventListener('click', () => {
    navigator.clipboard.writeText(decodeURIComponent(b.dataset.copy)).then(() => { b.textContent = '✓ Скопировано'; });
  }));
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
