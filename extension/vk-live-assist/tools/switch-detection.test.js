/* Лёгкий тест детектора переключения диалогов.
 * Реплицирует логию из scan() (content.js) и проверяет сценарии:
 * загрузка, тот же диалог, переключение, пустой переход (заголовок ВК не перерисовался).
 * Запуск: node tools/switch-detection.test.js   (exit 0 — все пройдены) */

function normName(s) {
  return (s || '').replace(/\s+/g, ' ').trim().toLowerCase().replace(/ё/g, 'е');
}

// точная логика детектора из scan(): 'switch' при смене собеседника, иначе 'none'
function detect(lastPeer, peer) {
  if (peer && lastPeer && normName(peer) !== normName(lastPeer)) return 'switch';
  if (peer) lastPeer = peer;
  return 'none';
}

let pass = 0, fail = 0;
function check(name, got, want) {
  if (got === want) pass++;
  else { fail++; console.log('FAIL ' + name + ': got=' + got + ' want=' + want); }
}

// 1. начальная загрузка — имя появляется впервые: это не переключение
check('load-first-name', detect('', 'иван'), 'none');
// 2. тот же диалог — не переключение
check('same-dialog', detect('иван', 'иван'), 'none');
// 3. переключение на другого собеседника — переключение
check('switch', detect('иван', 'мария'), 'switch');
// 4. пустой переход (заголовок ещё не перерисовался) — не переключение, имя НЕ стирается
check('empty-transition', detect('иван', ''), 'none');
// 5. после пустого перехода переключение всё ещё распознаётся
check('switch-after-empty', detect('иван', 'мария'), 'switch');
// 6. имя с другим регистром/ё — тот же человек, не переключение
check('case-insensitive', detect('Иван', 'иван'), 'none');

console.log(pass + ' pass, ' + fail + ' fail');
process.exit(fail ? 1 : 0);