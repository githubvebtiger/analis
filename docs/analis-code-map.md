# Analis — карта кода (прочитано целиком 27.12.2026)

Копия Improved: `fresh\analis-main` (коммит 4b43be1+). База: `analis-main` (старая). Рабочая БД: `analis-database\analis.db`.
Стек: FastAPI + Jinja2 + Tailwind (компилированный app.css) + Chart.js/lucide (static/vendor) + SQLite (WAL, busy_timeout=30s).

## Архитектура
- `src/` — парсинг и метрики: parser.py (нормализация автора), vk_parser.py / vk_web_parser.py / tg_pdf_parser.py (VK PDF, Telegram), turns.py (compute_response_times, L113–136: delta<0 и > session_gap молча отбрасываются), metrics.py, late_replies.py, daily_rounds.py, validation.py (check_1..12; check_12 — допуск потери 5%, L124–143), qualitative.py, analyzer.py, stage_slice.py, script_match.py, reply_check.py, reminders.py.
- `app/db/` — пакет БД (schema.py — все таблицы и миграции; analyses/chats/outcomes/sellers/groups/uploads/…). batch_titles (batch_id, title, updated_at) — schema.py:535, CRUD в uploads.py (set/get/prune).
- `app/services/` — логика: llm_analysis.py (Claude API: DEFAULT_MODEL=claude-opus-5-6, fallback opus-5-5, L34–36; build_transcript L160; analyze_single L1238; summarize_group L1338; retry-бюджет 900с L764; answered_model L154), outcomes.py (detect_outcome L171; модель пишется в outcome_ai JSON: `model=answered_model(...)` L204; effective: user>ai, states ok/running/error/stale/none/no_text), seller_base.py (страница /sellers/{id}: chat_items L50, upload_stats L85, «Загрузка N» L256, «стар.»-метка L93–97 — разметка по старой версии справочника, в сравнение не идёт: seller_progress._usable L52), seller_tags.py (tag_model=opus-5-5, 2 запроса), seller_notes.py, seller_progress.py, group_view.py (parse_group_md L345, summary_staleness L528), report_view.py (_group_meta L162: статусы сводок done/running/error/none; attach_daily L211: **d["lost"] = msg_count − d["msgs"]** L242 — потерянные сообщения уже считаются; _prev_upload L254: get_batch_titles), dynamics.py, ai_jobs.py, chat_compare.py, outcome_sets.py, analysis_service.py (**алиасы захардкожены L44: ["Я","я","Me","me"]**), stale_refresh.py, demo_seed.py (DEMO_MODE=1 создаёт демо-данные).
- `app/routers/` — upload, analysis, browse, sellers, reasons, outcome_sets, compare, admin*, ai, auth.
- `templates/` — base.html (бургер-меню <1280px, CSRF-автоподстановка, appConfirm), partials: _macros, _outcome_cell (пилюля исхода + источник + причина + цитата + форма redo + «Поправить»), _ai_panel/_ai_report (разбор: done/running/error + «Пересоздать»), _ai_group (сводка: ошибки + «Собрать/Пересоздать сводку», stale-плашка), _dynamics_cards (Chart.js: уровень группы + пунктир «готовность»), _set_report (**модель показана: «· модель {{ report.model }}»** — единственное место), _reason_cols, _seller_drill, _overall_stats, _fb, _budget_banner. dashboard.html — 1414 строк, отчёт с опросом /analysis/<id>/ai-status.

## Ключевые состояния (важно для плана)
1. **Модель исхода уже хранится** — внутри JSON outcome_ai (поле model). В UI не показывается (только «отмечено вручную»/«определил ИИ»). Пункт 2 плана = только отображение + разделение статистики. Смешивание: дефолт opus-5-6, fallback opus-5-5.
2. **Ошибки сводок в UI уже есть** (running/error/stale + кнопки «Пересоздать/Повторить» в _ai_panel, _ai_group, _set_report, seller_base). Не хватает: statistics.html и attention.html статусы не показывают вообще; у «зависшего» running текст ошибки может быть пуст.
3. **Потеря сообщений считается**: report_view L242 `lost`, vk_parser сверяет declared_count (L200–203, 428), validation check_12 (допуск 5%). Нужно: показать потери в отчёте и/или найти off-by-one.
4. **turns.py**: отброшенные замеры (delta<0, > gap) — без счётчиков. Пункт 4 в силе.
5. **batch_titles**: дубликаты имён подтверждены в БД (4× «23.11.2026», 6+× «ноябрь»). Флага curated нет.
6. **Тестовые данные в БД**: набор «12312» (id 1), чат id 40 (0 сообщений), операторы Тест/Оператор 2/webtestop (hidden=1 — скрыты из списка загрузки, но не исключены из отчётов/статистики).
7. **Проверки validation.py**: check_1 — сумма msg_count тёрнов; check_2 — чередование авторов; check_3 — тёрны с msg_count≤0; check_8 — num_turns_operator+client == len(turns). Формально «тавтологичны» — проверяют арифметику парсера, а не данные.
8. **Алиасы**: analysis_service.py L44 жёстко; operator_account="Я" L49.
9. **Артефакты отбора готовности**: chance считается только по разборам с phases (report_view L298–301); avg только если chance во всех строках (dynamics L122); «стар.»-загрузки исключены из сравнения.
10. **Мобильный**: на 390px ломаются .rp-table (min-width 900px), rs-cols/sr-two (2 колонки без брейкпоинтов), .sb-items (fixed colgroup), sticky-панели. Навбар и KPI-ряд адаптивны.

## Проверено и уже сделано (не дублировать)
Chart.js (vendor, динамика), retry/бюджет LLM, WAL+busy_timeout, /health, скрытие операторов из UI, demo_seed под флагом, отмена сравнения между шкалами баллов («разные шкалы»-пометка), quote_author со сверкой цитаты.

## Тесты
44 файла в tests/; на Windows падают 52+9 (среда, не код) — починить, чтобы был зелёный CI.

## Волна 1 — сделано 27.12.2026 (fresh\analis-main)
- п.1 curated: колонка batch_titles.curated (миграция schema.py), get/set в db/uploads.py,
  пометка в _uploads + предупреждение в near_block (seller_base.py), вывод в seller_base.html
  (два лида), endpoint /analysis/{id}/curated (только админ), бейдж+переключатель в analyses.html.
  Батч «Неудачные переписки» в рабочей БД помечен curated=1.
- п.2 модель исхода: _outcome_cell.html показывает e.ai.model рядом с «определил ИИ»
  (данные уже писались в outcome_ai.model, outcomes.py:204); стиль .oc-model.
- п.3 ошибки сводок: в improved-версии уже показаны (_ai_panel/_ai_group: rp-error + «Пересоздать/Повторить»);
  код-правок не потребовалось. Остаток (статусы в statistics/attention) — не делал, вне плана.
- п.4 счётчики: compute_response_times(dropped={}) → dropped_negative/dropped_gap;
  ChatMetrics.n_dropped_negative/n_dropped_gap; _serialize_metrics + metrics_json (upload.py: dropped_neg/dropped_gap);
  тесты test_turns.py (+2).
- п.5 чистка: набор «12312» и чат 40 (+разбор 40) удалены из рабочей БД; бэкап:
  analis.db.bak-before-junk-clean. Скрытые операторы уже исключаются кодом (get_all_operators, seller_base team).
- Тесты: полный прогон 52 failed + 9 errors = базовый список (fail_new.txt), новых падений нет.
  Целевые: test_turns/test_metrics зелёные; падение subset-тестов ⊂ базового списка.

## Волна 2 — сделано 27.12.2026 (fresh\analis-main)
- п.6 переразметка «пока не ясно»/«пропал»: detect_outcome/run_outcome получают followup (хвост новой
  переписки того же клиента, ≤4000 зн., цитата сверяется и по нему); outcomes.recheck_continuations —
  старые ИИ-исходы unclear/ghosted того же оператора+клиента (не ручные) ставятся в очередь с продолжением;
  триггер в upload.py (_recheck_same_client, только stage=2 и auto_ai). Тесты test_outcomes (+2).
- п.7 смена этапа: db.set_batch_stage (весь батч; ставшим продажникам — INTERIM_CHANGED_SRC для
  outcome_ai и seller_tags), endpoint POST /analysis/{id}/stage (только админ, + авто-переразметка
  исхода/разметки при auto_ai), кнопка «этап → …» в analyses.html (админ, confirm с последствиями).
  Тест test_fixes_dec (+1). Мок detect_outcome в test_interim_changed_… обновлён под новую сигнатуру.
- п.8 потери сообщений: PDF не хранятся — off-by-one не воспроизвести (в БД: 13 чатов −1, 6 ×−2,
  5 ×+1/+2 — похоже на разрывы страниц ± и пустые слоты, не детерминированный баг). Сделано:
  warning-лог при declared≠parsed в vk_parser и vk_web_parser; «не распознано N» в шапке карточки
  отчёта (dashboard.html; баннер «Файл прочитан не полностью» уже был).
- Тесты: 19 failed во всех затронутых файлах — все ⊂ базового списка (fail_new.txt); новые тесты зелёные.
  Разовый PermissionError teardown (\\tmp\analis_pytest_<pid>.db) — только при изолированном запуске
  одного теста, в полном прогоне не появляется (Windows-среда).

## Волна 3 «Загрузка» — сделано 27.12.2026 (fresh\analis-main), п.21–27 плана
- п.21 алиасы оператора: analysis_service._load_chat(..., operator_aliases) — к дефолтным «Я/я/Me/me»
  добавляется имя оператора из формы; upload.py передаёт aliases=[operator_name]. В TG JSON
  оператор распознаётся по имени, а не только по «Я».
- п.23 похожие клиенты: db.get_client_names (chats.py); analysis._attach_similar_clients —
  difflib ratio ≥0.85 по _name_key, общие имена («неизвестный клиент»…) пропускаются, ключ
  similar_client есть у всех строк; вызывается после attach_daily; бейдж «похоже на «…»» рядом
  с именем клиента в dashboard.html (инлайн-стили, .an-cur в dashboard нет).
- п.24 автоимена загрузок: db.count_operator_batches (uploads.py); в upload.py при первой
  загрузке без имени — «Оператор · дд.мм.гггг · №N» (N = число загрузок оператора).
- п.25 старые переписки: upload.py считает old_n (разброс дат > 730 дней, year>1971) и добавляет
  old=1 в ссылку отчёта; analysis._old_notice + контекст old_notice; rp-notice в dashboard.html
  («длиннее двух лет», дневная активность может быть неполной).
- п.26 переразбор: НОВЫЙ app/services/reprocess.py — messages_from_transcript (RE_LINE, восстановление
  года по декабрь→январь, «середина опущена» → skip, «[вложение без текста ×N]» → attachment_only×N,
  пересланные помечаются); recompute_metrics(aid) обновляет analyses.metrics_json и
  full_analysis_json results[*].metrics; recompute_batch(bid). Endpoint POST /analysis/{id}/reprocess
  (только админ, all_chats=1 → весь батч), кнопка refresh-ccw в analyses.html перед удалением.
  Файлы не нужны — метрики из транскрипта; AI-разбор пересоздаётся существующей кнопкой регенерации.
- п.27 вложения: ChatMetrics.n_attachments/n_voice (models.py); metrics._count_attachments (vk-web
  raw["attachments"], vk-old attachment_only, tg-pdf raw["attachment"] со «аудио»→voice);
  _serialize_metrics + metrics_json/upload.py; колонка «Вложения» в таблице «Соотношение текста»
  (dashboard.html, сумма по группе через select|sum), голосовые — суффиксом.
- п.22 превью до подтверждения: НОВЫЙ POST /upload/preview (upload.py) — ничего не сохраняет,
  по файлам: распознано/заявлено, missed, дубликат (hash_exists_for_uploader), возраст >2 лет,
  ошибки по upload_reason/ValidationError; проверка входа (401) и CSRF (403, csrf_ok); файлы
  отбираются по признаку filename+read (isinstance с fastapi.UploadFile не сработал). UI: кнопка
  «Проверить разбор» + JS-fetch в upload.html (csrf из hidden-инпута или meta), рендер списка
  с предупреждениями; отправка формы (/analyze) от превью не зависит.
- Тесты: НОВЫЙ tests/test_upload_wave.py — 7 тестов (алиасы, автоимя+old=1 в редиректе и
  плашка отчёта, transcript→messages→метрики, переразбор строки и отчёта + no-op случаи,
  похожие клиенты, счётчик вложений, превью: ok/400/401). Все зелёные.
- Регрессия: полный прогон tests/ — 52 failed + 9 errors, список ИДЕНТИЧЕН базовому (fail_new.txt);
  дифф Compare-Object пуст (fail_wave3.txt). ERROR test_saved_analysis_is_signed… в 4-файловом
  сочетании — только teardown-PermissionError Windows (сам тест поодиночке зелёный), в полном
  прогоне не появляется.
- Осталось из волны: ничего (п.20=п.8 закрыт ранее; п.22 сделан лёгкой версией — превью без
  серверного хранения, файлы перечитываются при подтверждении).

## Волна 4 — сделано 27.12.2026 (github-analis), п.9–12 + 28 плана, коммит 16c6941 → origin/main
- п.9 «Тег → исход»: seller_base.tag_outcome_stats(rows) — P(отказ|тег) против фона по всем тегам
  (TAG_OUTCOME_MIN=3 «да»-переписок, топ-8 по |дельта|); reasons.py → tag_stats в контекст;
  блок «Тег → исход» в reasons.html (.tt-*). Тесты test_tag_outcome.py (4): арифметика, ручное
  правка важнее ИИ, мало данных → пусто, рендер страницы. ЛОВУШКА: ts["items"] — ts.items это метод dict.
- п.10 «Брошенные чаты»: НОВЫЙ app/services/dropped.py — last_message(transcript) (Оператор→оператор,
  текст ≤200 зн., пустые via src.empty_mark.is_empty_mark), dropped_rows(rows);
  db.get_transcript_rows (analyses.py, json_extract transcript, HAS_TEXT_SQL); browse._attention_ctx
  → dropped (фильтр по оператору); блок «Брошенные чаты» в attention.html. Тесты test_dropped.py (2).
- п.11 тренды «Команды»: seller_base._team_matrix — trends по каждому коду через P.item_progress между
  загрузками (только win/lose); sellers_team.html — ↑/↓ (.tm-arw.win/.lose) + легенда. Тест
  test_team.py::test_matrix_trend_arrows. ЛОВУШКИ: (d.get("status") or {}) — может быть None; батчи
  уникальны суффиксами a/b (time_ns на Windows); _only(monkeypatch) вызывать ОДИН раз со всем набором ops.
- п.12 алерт: build_list → "alert" = первый lose-пункт из focus; плашка «Нужна встреча 1-на-1»
  (selectattr('alert')) сверху sellers.html. Тест test_alert_needs_one_on_one.
- п.28 прогресс загрузки: upload.html — скрытая плашка #upload-progress + спиннер .up-spin, JS при
  submit показывает «Разбор идёт: читаю N переписок…». Тест в test_upload_wave.py (+1).
- Визуал: table_sort.js подключён глобально в base.html (защита table.dataset.sortReady от двойной
  привязки — локальные include в admin/statistics оставлены); js-sort + th[data-sort="key"] +
  td[data-v=created_at] в таблицах «Переписка» на attention.html (обе) и reasons.html.
  Закреплённые заголовки NOT done: таблицы в обёртке overflow-x-auto — sticky не сработает без
  переделки разметки; отложено. Тёмная тема не делалась (текущая светлаяTheme единая, аудит дизайна чист).
- Тесты: полный прогон 53 failed + 9 errors; +1 к базовой линии — test_seller_pages.py::
  test_page_shows_reference_points_team_and_critical: тест извлекал карточку по первому
  href="/sellers/{op}" — теперь по нему в алерт-плашке мог попасть другой продажник (или свой
  при коллизии имён от time_ns). ИСПРАВЛЕНО: extraction начинается после class="sl-grid".
  Остальное ⊂ базового списка (fail_new.txt); isolated PermissionError teardown — znano, benign.
- Визуальная проверка: локальный запуск (DEMO_MODE, порт 8099) — все 5 страниц рендерятся,
  ошибок шаблонов нет; аудит дизайна чист (2 LOW: radio 13px — норма). Ввод в password-поле
  заблокирован браузер-инструментом — авторизация через GUI-браузер невозможна, HTML снимался
  requests-сессией.

## Слияние с репозиторием GitHub — 27.12.2026
Репозиторий: github.com/githubvebtiger/analis, клон в `Workspace\github-analis`.
main = база (состояние = моя стартовая копия) + агентский вход для ИИ (коммиты 0f04cd9/4a8b23b:
app/db/agent_links.py, app/services/agent_access.py, app/routers/agents.py, admin_agents.html,
agent.html, test_agent_access.py; в БД только SHA-256 хэша токена; раздел /a/<ключ>/ — только GET,
строгий CSP, ключи маскируются в логах; файл MCP в корне — агентская ссылка).
Волны 1–3 слиты в ветку `waves` (коммит e879d6b, 29 файлов): 25 изменённых + reprocess.py +
test_upload_wave.py; app/db/__init__.py и app/db/schema.py слиты трёхсторонним merge-file
(база 4b43be1). Полный прогон в репозитории: 52 failed + 9 errors — идентично fail_new.txt,
agent-тесты зелёные. Ветка waves запушена, смержена в main (fast-forward 4a8b23b..e879d6b) и запушена — обе на origin.
Клону пользователя (GitHub Desktop) нужен fetch/pull; деплой на сервер — следующий шаг.
agent_access зависит от outcomes.effective, analyses_filter.upload_key, seller_base._load/upload_stats —
все живы в слитых версиях (импорт app.main проверен).

## Волна 5 — 27.12.2026 (п.14–17 + визуал), коммит aa24796 в origin/main
(перед пушем на origin/main приехали 5 PDF переписок от владельца — b7cb8a3, ребейж без конфликтов)
- П.14 личный план: таблица seller_goals (app/db/schema.py, ключ operator_id+code); app/db/sellers.py
  get_seller_goals/set_seller_goal/remove_seller_goal; POST /sellers/{id}/goals (app/routers/sellers.py,
  лимит MAX_GOALS=2, база цели = batch_id на момент установки); статус в app/services/seller_base.py
  через P.prop_verdict (базовая загрузка против последней). Секция «Личный план» в seller_base.html.
- П.15 библиотека приёмов: в seller_base.build_page блок plays — по каждой strength с да-переписками
  топ-3 (сортировка: overall, купившие первыми, id) с цитатой (quote_author), оценкой, ссылкой на
  /analysis/{id} когда can_open. PLAYS_MAX_ITEMS=3. Секция «Лучшие приёмы» + пункт навигации.
- П.16 validation.py: check_13_duplicate_msg_ids и check_14_no_whitespace_turns валят загрузку
  (app/errors.py upload_reason: причины «13»/«14»); numbering_gaps — справка без падения; из
  run_all_checks убраны 1/2/3/5/8 (функции целы для тестов).
- П.17 main.py: lifespan-хендлер вместо @app.on_event("startup") (init_db, clear_stale, seed, jobs).
- Визуал: static/sticky_head.js — клон thead position:fixed top:64px под навигацией (CSS sticky не
  работает в overflow-x-auto; js-sort с клона снят); тёмная тема — атрибут data-theme на <html> +
  localStorage «analis-theme», переключатель #theme-toggle в base.html; светлые hex-литералы во
  всех шаблонах заменены на переменные (--bg-soft/--t-main/--t-soft/--t-faint/--tint-red|green|blue|
  amber и т.д., фолбэк-значения в :root — светлая тема не изменилась), тёмный слой — переопределение
  переменных + точечные правила (кнопки, аватар, heat-ячейки, чипы, поля ввода).
- Тесты: test_team.py +2 (личный план, библиотека приёмов) — 11 passed; полный прогон 52 failed +
  9 errors ⊂ fail_new.txt (среда Windows). Визуальная проверка: дампы HTML (dump_pages2.py) +
  браузер — тёмная тема по аудит-контрасту чистая, sticky-клон подтверждается повтором заголовка.
