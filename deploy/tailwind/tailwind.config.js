// Конфиг сборки static/app.css. Раньше жил в base.html для Play CDN (tailwind.js
// собирал стили в браузере на каждой странице). Палитра переопределена тёплыми
// значениями токенов DS: slate — нейтральные (--ink/--muted/--line/--bg), blue и indigo — акцент --primary.
module.exports = {
  content: [
    '../../templates/**/*.html',
    '../../app/**/*.py',
    '../../src/**/*.py',
  ],
  theme: { extend: {
    fontFamily: { display: ['Golos Text','system-ui','sans-serif'], sans: ['Golos Text','system-ui','sans-serif'], mono: ['IBM Plex Mono','ui-monospace','monospace'] },
    colors: {
      slate: { 50:'#FAF9F6', 100:'#EFEDE7', 200:'#E4E2DC', 300:'#D9D6CE', 400:'#C9C5BB', 500:'#696D76', 600:'#5B606B', 700:'#4A4F59', 800:'#33373F', 900:'#17191E' },
      blue:  { 50:'#EEF1FC', 100:'#E6EBFB', 200:'#C9D3F5', 300:'#A9B8EE', 400:'#6F86DD', 500:'#3D5AD1', 600:'#2747C9', 700:'#1A3399', 800:'#142875' },
      indigo:{ 500:'#2747C9', 600:'#2747C9' }
    }
  } },
};
