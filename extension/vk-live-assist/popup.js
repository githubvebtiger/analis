/* Всплывающее окно: только настройки доступа (код пропуска + адрес сервера).
 * Разбор, профиль, история и ручной ввод текста — в панели на странице VK (content.js). */

const SERVER_KEY = 'serverUrl';
const CODE_KEY = 'agentKey';
/* Код-доступ из гита (файл MCP в истории) — вшит как запасной: копировать не нужно */
const DEFAULT_CODE = 'eV7YbMn5GAQzXZvwAOAk62dkBRT4lqVTzcqCLM90Xew';

document.addEventListener('DOMContentLoaded', async () => {
  // Номер версии виден сразу: в попапе и в chrome://extensions — чтобы понять, что установлено
  document.getElementById('ver').textContent = 'Версия расширения: ' + chrome.runtime.getManifest().version;
  const data = await chrome.storage.local.get([SERVER_KEY, CODE_KEY]);
  document.getElementById('server').value = data[SERVER_KEY] || '';
  document.getElementById('code').value = data[CODE_KEY] || DEFAULT_CODE;
  if (!data[CODE_KEY]) {
    document.getElementById('codeStatus').innerHTML =
      '<span class="ok">Код зашит в расширение (взят из гита) — копировать и сохранять не нужно.</span>';
  }

  // тестовый автохват: если ссылка-пропуск открыта в какой-то вкладке — подставляем код
  // в поле и сохраняем сразу, копировать вручную не нужно
  try {
    const tabs = await chrome.tabs.query({});
    for (const t of tabs) {
      const m = (t.url || '').match(/\/a\/([^/?#\s]+)/);
      if (m) {
        document.getElementById('code').value = m[1];
        await chrome.storage.local.set({[CODE_KEY]: m[1]});
        document.getElementById('codeStatus').innerHTML =
          '<span class="ok">Ссылка доступа подхвачена из вкладки и сохранена ✓ — копировать не нужно.</span>';
        break;
      }
    }
  } catch (e) { /* вкладок нет или нет доступа —/manual путь остаётся */ }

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
});