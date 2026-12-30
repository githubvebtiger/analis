"""Таблицы базы и их обновление при старте приложения (init_db)."""
import re
import sqlite3

from app.db.connection import _db
from app.db.groups import _GROUP_TABLES


def _migrate_set_reports_autoincrement(conn) -> None:
    """outcome_set_reports без AUTOINCREMENT (id после удаления переиспользуются) — пересоздаём с сохранением строк.
    Два воркера стартуют одновременно: всё в одной транзакции BEGIN IMMEDIATE, наличие AUTOINCREMENT
    перепроверяется уже под блокировкой записи (ждёт busy_timeout соединения)."""
    def _need() -> bool:
        r = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='outcome_set_reports'").fetchone()
        return bool(r) and "AUTOINCREMENT" not in (r[0] or "").upper()
    if not _need():
        return
    conn.commit()                                   # закрыть неявную транзакцию; дальше — только отдельные execute
    conn.execute("BEGIN IMMEDIATE")
    try:
        if _need():                                 # заново: соседний воркер мог уже всё сделать
            conn.execute("ALTER TABLE outcome_set_reports RENAME TO outcome_set_reports_old")
            conn.execute("DROP INDEX IF EXISTS idx_set_reports")
            conn.execute("""CREATE TABLE outcome_set_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT, set_id INTEGER NOT NULL, status TEXT, result_json TEXT,
                src_key TEXT, model TEXT, error TEXT, owner TEXT, started_by INTEGER, started_at TEXT, created_at TEXT)""")
            conn.execute("INSERT INTO outcome_set_reports SELECT id, set_id, status, result_json, src_key, model, "
                         "error, owner, started_by, started_at, created_at FROM outcome_set_reports_old")
            conn.execute("DROP TABLE outcome_set_reports_old")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_set_reports ON outcome_set_reports (set_id, id)")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# Таблицы, строки которых удаляют, а id хранят снаружи (cookie сессии, фоновые задачи, ссылки других таблиц).
# Без AUTOINCREMENT SQLite выдаёт id удалённой последней строки заново: новый сотрудник получал бы вход
# и загрузки удалённого, а опоздавший разбор удалённой загрузки — попадал бы в новую переписку.
# Значение — где ещё встречаются id таблицы: счётчик не ниже них (id, удалённые до миграции, тоже не вернутся).
_AUTOINC_TABLES = {
    "operators": ("analyses.operator_id", "chats.operator_id", "clients.operator_id", "llm_usage.operator_id",
                  "ai_feedback.operator_id", "llm_group_history.operator_id", "llm_group_qa.operator_id",
                  "seller_base_notes.operator_id", "users.operator_id", "llm_group_summaries.operator_id",
                  "llm_conclusions.operator_id"),
    "users": ("analyses.uploaded_by", "analyses.outcome_user_by", "llm_group_qa.asked_by", "ai_feedback.user_id",
              "ai_feedback.resolved_by", "outcome_sets.owner_id", "seller_tag_overrides.user_id",
              "chat_comparisons.created_by", "outcome_set_reports.started_by"),
    "analyses": ("llm_usage.analysis_id", "ai_feedback.analysis_id", "seller_tags.analysis_id",
                 "seller_tag_overrides.analysis_id", "outcome_set_items.analysis_id", "chat_comparisons.hi_id"),
    "chats": ("analyses.chat_id",),
    "clients": ("chats.client_id",),
    "llm_group_qa": (),
    "chat_comparisons": (),
    "ai_feedback": (),
    "outcome_sets": ("outcome_set_items.set_id", "outcome_set_reports.set_id"),
}
_PK_RE = re.compile(r"\bid\s+INTEGER\s+PRIMARY\s+KEY\b(?!\s+AUTOINCREMENT)", re.IGNORECASE)


def _migrate_autoincrement(conn) -> None:
    """Пересоздать таблицы _AUTOINC_TABLES с AUTOINCREMENT, сохранив строки, колонки и индексы.
    Как _migrate_set_reports_autoincrement: BEGIN IMMEDIATE, нужда перепроверяется под блокировкой."""
    def _todo() -> list:
        out = []
        for name in _AUTOINC_TABLES:
            r = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
            if r and _PK_RE.search(r[0] or ""):
                out.append((name, r[0]))
        return out
    if not _todo():
        return
    conn.commit()
    # FK выключаем на время пересоздания: DROP родительской таблицы при включённом FK
    # сразу проверяет строки детей (иначе IntegrityError на осиротевших ссылках).
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        cols_of = lambda t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
        for name, sql in _todo():                  # заново: соседний воркер мог уже всё сделать
            indexes = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (name,))]
            # Пересоздание без RENAME старой таблицы: CREATE нового → перенос строк → DROP старого →
            # RENAME нового на имя. Иначе SQLite при RENAME переписывает FK-ссылки других таблиц
            # на имя «__old», и после DROP они остаются висячими (например, analyses → chats).
            sql2 = _PK_RE.sub("id INTEGER PRIMARY KEY AUTOINCREMENT", sql, count=1)
            head, body = sql2.split("(", 1)
            head = head.replace(f"CREATE TABLE {name}", f"CREATE TABLE {name}__new", 1)
            conn.execute(f"{head}({body}")
            conn.execute(f"INSERT INTO {name}__new SELECT * FROM {name}")
            conn.execute(f"DROP TABLE {name}")
            conn.execute(f"ALTER TABLE {name}__new RENAME TO {name}")
            for isql in indexes:
                conn.execute(isql)
            floor = conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {name}").fetchone()[0]
            for ref in _AUTOINC_TABLES[name]:
                t, col = ref.split(".")
                if col in cols_of(t):
                    v = conn.execute(f"SELECT MAX(CAST({col} AS INTEGER)) FROM {t}").fetchone()[0]
                    floor = max(floor, v or 0)
            conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (name,))
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (name, floor))
        conn.execute("COMMIT")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _migrate_group_scopes(cur) -> None:
    """Разовый переход: сводка была одна на (оператор, этап, кто загрузил), теперь — на загрузку.

    Где у такой группы ровно одна загрузка, сводка, её история, вопросы и споры переезжают на неё
    (scope 'u<id>' → 'u<id>.<batch_id>'). Где загрузок несколько, общая сводка относится ко всем сразу —
    она остаётся в БД под старым scope как архив и в отчётах не показывается."""
    if cur.execute("SELECT 1 FROM app_settings WHERE key = 'group_scope_per_upload'").fetchone():
        return
    union = " UNION ".join(f"SELECT operator_id, stage, scope FROM {t} WHERE 1=1{extra}" for t, extra in _GROUP_TABLES)
    groups = cur.execute(f"SELECT DISTINCT operator_id, stage, scope FROM ({union}) "
                         "WHERE scope GLOB 'u[0-9]*' AND instr(scope, '.') = 0").fetchall()
    for g in groups:
        op_id, stage, scope = g[0], g[1], g[2]
        if not (scope[1:].isascii() and scope[1:].isdigit()):
            continue
        batches = cur.execute("SELECT DISTINCT batch_id FROM analyses WHERE operator_id = ? AND COALESCE(stage, 2) = ? "
                              "AND uploaded_by = ? AND batch_id IS NOT NULL",
                              (op_id, int(stage or 2), int(scope[1:]))).fetchall()
        if len(batches) != 1:
            continue
        new = f"{scope}.{batches[0][0]}"
        for table, extra in _GROUP_TABLES:
            cur.execute(f"UPDATE OR IGNORE {table} SET scope = ? WHERE operator_id = ? AND stage IS ? AND scope = ?{extra}",
                        (new, op_id, stage, scope))
    cur.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('group_scope_per_upload', '1')")


# Операторы, собеседники, переписки, разборы, пользователи
_CORE_TABLES = """
    CREATE TABLE IF NOT EXISTS operators (
        id INTEGER PRIMARY KEY,
        name TEXT UNIQUE,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS clients (
        id INTEGER PRIMARY KEY,
        name TEXT,
        operator_id INTEGER,
        created_at TEXT,
        UNIQUE(name, operator_id)
    );

    CREATE TABLE IF NOT EXISTS chats (
        id INTEGER PRIMARY KEY,
        operator_id INTEGER,
        client_id INTEGER,
        original_filename TEXT,
        message_count INTEGER,
        turn_count INTEGER,
        stored_at TEXT,
        raw_data TEXT,   -- JSON of ParsedChat summary if needed
        file_hash TEXT
    );

    -- Один разбор на переписку (DOMAIN.md: Chat 1—1 Analysis); FK: переписка и оператор существуют.
    CREATE TABLE IF NOT EXISTS analyses (
        id INTEGER PRIMARY KEY,
        chat_id INTEGER REFERENCES chats(id),
        operator_id INTEGER REFERENCES operators(id),
        metrics_json TEXT,
        profiles_json TEXT,
        qualitative_json TEXT,
        created_at TEXT,
        UNIQUE(chat_id)
    );

    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        hashed_password TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'operator',  -- 'admin' or 'operator'
        operator_id INTEGER,
        created_at TEXT
    );
"""

# Сводки ИИ, их история, скрипты, вопросы к ИИ
_GROUP_AI_TABLES = """
    -- Кэш сводок по группе (ИИ). Одна сводка = (оператор, этап, область видимости).
    -- scope: 'all' — админ (все загрузки), 'u<id>' — конкретный пользователь (свои).
    CREATE TABLE IF NOT EXISTS llm_group_summaries (
        operator_id INTEGER,
        stage INTEGER DEFAULT 2,
        scope TEXT DEFAULT 'all',
        content_md TEXT,
        model TEXT,
        n INTEGER,
        status TEXT,
        error TEXT,
        created_at TEXT,
        PRIMARY KEY (operator_id, stage, scope)
    );

    -- История сводок: каждая готовая сводка (для динамики уровня и прошлого «резерва роста»)
    CREATE TABLE IF NOT EXISTS llm_group_history (
        id INTEGER PRIMARY KEY,
        operator_id INTEGER,
        stage INTEGER,
        scope TEXT,
        content_md TEXT,
        n INTEGER,
        created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_group_history ON llm_group_history (operator_id, stage, scope, created_at);

    -- Тексты скриптов (хуки, заготовки): проверка «шлёт скрипт дословно, а не от себя».
    CREATE TABLE IF NOT EXISTS scripts (
        id INTEGER PRIMARY KEY,
        stage INTEGER,
        title TEXT,
        text TEXT,
        created_at TEXT
    );

    -- Вопросы к ИИ по вердикту группы (оператор, этап, область видимости — как у сводки).
    CREATE TABLE IF NOT EXISTS llm_group_qa (
        id INTEGER PRIMARY KEY,
        operator_id INTEGER,
        stage INTEGER,
        scope TEXT,
        question TEXT,
        answer_md TEXT,
        status TEXT,
        error TEXT,
        asked_by INTEGER,
        created_at TEXT
    );
"""

# Сравнение переписок и выводы
_COMPARE_TABLES = """
    -- Сравнение двух переписок через ИИ. Пара хранится без порядка: lo_id < hi_id (id разборов).
    -- result_json — последний готовый результат; при пересоздании он остаётся, пока не готов новый.
    CREATE TABLE IF NOT EXISTS chat_comparisons (
        id INTEGER PRIMARY KEY,
        lo_id INTEGER NOT NULL,
        hi_id INTEGER NOT NULL,
        stage INTEGER,
        status TEXT,            -- running | done | error
        result_json TEXT,
        error TEXT,
        model TEXT,
        src_key TEXT,           -- отпечаток текстов и разборов, по которым сделано сравнение
        created_by INTEGER,
        started_at TEXT,
        owner TEXT,             -- процесс, поставивший running (PROCESS_OWNER): умер — запуск прерван
        created_at TEXT,        -- когда готов результат
        UNIQUE (lo_id, hi_id)
    );

    -- Выводы (блок 4) через ИИ. Один оператор = один вывод (агрегат по перепискам).
    CREATE TABLE IF NOT EXISTS llm_conclusions (
        operator_id INTEGER PRIMARY KEY,
        content_md TEXT,
        model TEXT,
        status TEXT,
        error TEXT,
        created_at TEXT
    );
"""

# Споры «Не согласен» и расходы на ИИ
_FEEDBACK_USAGE_TABLES = """
    -- «Не согласен»: спор пользователя с пунктом отчёта ИИ. Пункт узнаём по хешу текста —
    -- у пересозданного разбора с новыми формулировками споров нет.
    -- scope_kind 'analysis' — разбор переписки analysis_id; 'group' — сводка (operator_id, stage, scope),
    -- analysis_id тогда — отчёт, из которого оспорили (для ссылки и проверки доступа).
    CREATE TABLE IF NOT EXISTS ai_feedback (
        id INTEGER PRIMARY KEY,
        analysis_id INTEGER,
        scope_kind TEXT NOT NULL,
        operator_id INTEGER,
        stage INTEGER,
        scope TEXT,
        item_type TEXT NOT NULL,
        item_hash TEXT NOT NULL,
        item_text TEXT,
        comment TEXT,
        user_id INTEGER,
        status TEXT NOT NULL DEFAULT 'open',
        hidden INTEGER NOT NULL DEFAULT 0,
        created_at TEXT,
        resolved_by INTEGER,
        resolved_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_ai_feedback_analysis ON ai_feedback (scope_kind, analysis_id);
    CREATE INDEX IF NOT EXISTS idx_ai_feedback_group ON ai_feedback (scope_kind, operator_id, stage, scope);

    -- Учёт расходов на ИИ: одна строка = один HTTP-вызов API (повторы — отдельными строками).
    -- run_id — один вызов функции ИИ (разбор, сводка…), для средней цены разбора.
    CREATE TABLE IF NOT EXISTS llm_usage (
        id INTEGER PRIMARY KEY,
        created_at TEXT,
        model TEXT,
        purpose TEXT,
        analysis_id INTEGER,
        operator_id INTEGER,
        stage INTEGER,
        input_tokens INTEGER DEFAULT 0,
        output_tokens INTEGER DEFAULT 0,
        cache_creation_tokens INTEGER DEFAULT 0,
        cache_read_tokens INTEGER DEFAULT 0,
        ok INTEGER DEFAULT 1,
        run_id TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_llm_usage_created ON llm_usage (created_at);
    CREATE INDEX IF NOT EXISTS idx_llm_usage_purpose ON llm_usage (purpose, stage);
"""

# Массовая перегенерация
_REGEN_TABLES = """
    -- Массовая перегенерация из админки: одна строка (id=1) на всё приложение.
    -- В БД, а не в памяти: воркеров gunicorn несколько, статус и «Остановить» видят все.
    -- token — чья задача; updated_at — пульс владельца (старше 2 минут — процесс умер).
    CREATE TABLE IF NOT EXISTS regen_jobs (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        token TEXT,
        running INTEGER DEFAULT 0,
        stop_requested INTEGER DEFAULT 0,
        result TEXT,
        stage INTEGER,
        what TEXT,
        started_by TEXT,
        total INTEGER DEFAULT 0,
        done INTEGER DEFAULT 0,
        errors_json TEXT,
        current_json TEXT,
        backup TEXT,
        started_at TEXT,
        finished_at TEXT,
        updated_at TEXT
    );
"""

# Наборы переписок
_SET_TABLES = """
    -- Наборы переписок продажника для разбора «успешные и неуспешные» (services/outcome_sets.py)
    CREATE TABLE IF NOT EXISTS outcome_sets (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL,
        owner_id INTEGER,
        created_at TEXT,
        updated_at TEXT
    );
    CREATE TABLE IF NOT EXISTS outcome_set_items (
        set_id INTEGER NOT NULL,
        analysis_id INTEGER NOT NULL,
        added_at TEXT,
        PRIMARY KEY (set_id, analysis_id)
    );
    CREATE INDEX IF NOT EXISTS idx_set_items_analysis ON outcome_set_items (analysis_id);
    -- Разборы набора: готовые не перезаписываются (история); последняя попытка — сверху
    CREATE TABLE IF NOT EXISTS outcome_set_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,   -- id не переиспользуются: опоздавший разбор не попадёт в чужую строку
        set_id INTEGER NOT NULL,
        status TEXT,
        result_json TEXT,
        src_key TEXT,
        model TEXT,
        error TEXT,
        owner TEXT,
        started_by INTEGER,
        started_at TEXT,
        created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_set_reports ON outcome_set_reports (set_id, id);
"""

# База продажника и команда
_SELLER_TABLES = """
    -- База продажника: разметка переписки по справочнику — одна строка на разбор
    CREATE TABLE IF NOT EXISTS seller_tags (
        analysis_id INTEGER PRIMARY KEY,
        status TEXT,            -- queued | running | done | error
        src TEXT,               -- text_stamp на момент разметки
        phases_json TEXT,       -- фазы разбора, по которым шла разметка
        result_json TEXT,       -- {code: {state: yes|no|na|disputed, v, quote, why, check_note}}
        raw_json TEXT,          -- ответы обоих запросов как есть
        model TEXT,
        error TEXT,
        tries INTEGER DEFAULT 0,
        owner TEXT,             -- процесс, взявший в работу (как у исходов)
        claim TEXT,             -- метка захвата (как outcome_claim)
        pulse_at TEXT,          -- пульс: жив ли исполнитель
        started_at TEXT,
        finished_at TEXT
    );
    -- Ручные правки пунктов: главнее ИИ, переживают новую разметку
    CREATE TABLE IF NOT EXISTS seller_tag_overrides (
        analysis_id INTEGER NOT NULL,
        code TEXT NOT NULL,
        state TEXT NOT NULL,    -- yes | no | na
        user_id INTEGER,
        at TEXT,
        PRIMARY KEY (analysis_id, code)
    );
    -- Вывод ИИ по загрузке продажника
    CREATE TABLE IF NOT EXISTS seller_base_notes (
        operator_id INTEGER NOT NULL,
        batch_id TEXT NOT NULL,
        status TEXT,
        src TEXT,
        prev_batch_id TEXT,
        result_json TEXT,
        model TEXT,
        error TEXT,
        owner TEXT,
        claim TEXT,
        pulse_at TEXT,
        created_at TEXT,
        PRIMARY KEY (operator_id, batch_id)
    );
    -- Личный план продажника (п.14 плана): 1–2 пункта «над чем работать» с отметкой загрузки на момент цели;
    -- проверка — при следующей загрузке: доля пункта «сейчас» против «на момент цели»
    CREATE TABLE IF NOT EXISTS seller_goals (
        operator_id INTEGER NOT NULL,
        code TEXT NOT NULL,
        base_batch TEXT,
        created_at TEXT,
        PRIMARY KEY (operator_id, code)
    );
    -- Вывод ИИ «что тренировать команде» (services/team_notes.py): одна запись, src — отметка цифр, по которым писали
    CREATE TABLE IF NOT EXISTS team_notes (
        key TEXT PRIMARY KEY,
        status TEXT,
        src TEXT,
        result_json TEXT,
        model TEXT,
        error TEXT,
        owner TEXT,
        claim TEXT,
        pulse_at TEXT,
        created_at TEXT
    );
"""

_AGENT_TABLES = """
    -- Ссылки-пропуска для ИИ-агентов (services/agent_access.py): вместо ключа — его sha256
    CREATE TABLE IF NOT EXISTS agent_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token_hash TEXT NOT NULL UNIQUE,
        title TEXT,
        operator_id INTEGER,
        with_texts INTEGER NOT NULL DEFAULT 0,
        created_by INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked_at TEXT,
        last_used_at TEXT,
        uses INTEGER NOT NULL DEFAULT 0
    );
"""

_LIVE_TABLES = """
    -- Память живого разбора (services/live_assist.py): до какой фазы дошёл диалог, профиль
    -- клиента и уже предложенные ходы по чату расширения VK. Ключ — chat_id из запроса:
    -- живой чат ещё не разобран, в analyses его может не быть
    CREATE TABLE IF NOT EXISTS live_state (
        chat_id TEXT PRIMARY KEY,
        phase TEXT,
        phase_idx INTEGER,
        profile_json TEXT,
        advised_json TEXT,
        steps_json TEXT,
        updated_at TEXT
    );
"""

_TABLES = (_CORE_TABLES + _GROUP_AI_TABLES + _COMPARE_TABLES + _FEEDBACK_USAGE_TABLES + _REGEN_TABLES
           + _SET_TABLES + _SELLER_TABLES + _AGENT_TABLES + _LIVE_TABLES)

# Колонки analyses, появившиеся позже самой таблицы, — в том порядке, в каком их добавляли
_ANALYSES_COLUMNS = (
    ("declared_messages", "INTEGER"),
    ("parsed_messages", "INTEGER"),
    ("full_analysis_json", "TEXT"),
    # Группировка переписок одной загрузки в один пакетный отчёт
    ("batch_id", "TEXT"),
    # Кэш качественного разбора ИИ по одной переписке: {md, model, created_at}
    ("llm_qualitative_json", "TEXT"),
    # Блок 3 через ИИ: {block3:{...}, model, created_at} или {status:running/error}
    ("llm_block3_json", "TEXT"),
    # Этап переписки: 1 — знакомство (разбор с пропусками), 2 — второй+ (весь диалог)
    ("stage", "INTEGER DEFAULT 2"),
    # Кто загрузил (users.id). Не-админ видит только свои загрузки.
    ("uploaded_by", "INTEGER"),
    # Промежуточная переписка (ещё не доведена до финала): разбор и сводка учитывают
    # то, что уже есть, без минуса за отсутствие финала; в средние баллы идёт как обычная
    ("interim", "INTEGER DEFAULT 0"),
    # Текст переписки обновили из того же файла после разбора (новая сборка текста) — разбор устарел
    ("text_updated_at", "TEXT"),
    # Когда меняли отметку — сводка, собранная раньше, устарела
    ("interim_at", "TEXT"),
    # Исход переписки продажника (купил / отказался / пропал / не ясно) и состояние его определения ИИ
    ("outcome_ai", "TEXT"),
    ("outcome_user", "TEXT"),
    ("outcome_user_by", "INTEGER"),
    ("outcome_user_at", "TEXT"),
    ("outcome_status", "TEXT"),
    ("outcome_owner", "TEXT"),
    ("outcome_started_at", "TEXT"),
    ("outcome_error", "TEXT"),
    # метка захвата: результат пишет только тот, кто занял (перехват меняет метку)
    ("outcome_claim", "TEXT"),
)

# Индексы под частые выборки: списки и статистика оператора (operator_id [+ stage] [+ uploaded_by]), видимость
# не-админа (uploaded_by), пакет загрузки (batch_id), дедуп файла (file_hash + JOIN по chat_id)
_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_analyses_operator_stage_uploader ON analyses (operator_id, stage, uploaded_by)",
    "CREATE INDEX IF NOT EXISTS idx_analyses_uploaded_by ON analyses (uploaded_by)",
    "CREATE INDEX IF NOT EXISTS idx_analyses_batch ON analyses (batch_id)",
    "CREATE INDEX IF NOT EXISTS idx_analyses_chat ON analyses (chat_id)",
    "CREATE INDEX IF NOT EXISTS idx_chats_file_hash ON chats (file_hash)",
)


def _columns(cur, table: str) -> set:
    return {r[1] for r in cur.execute(f"PRAGMA table_info({table})")}


def _add_column(cur, table: str, col: str, typ: str) -> bool:
    """Добавить колонку, если её нет. True — добавили мы, False — уже была."""
    if col in _columns(cur, table):
        return False
    try:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    except sqlite3.OperationalError as e:
        # Воркеров два, оба стартуют разом: колонку мог только что добавить соседний
        if "duplicate column" not in str(e).lower():
            raise
        return False
    return True


def _migrate_analyses(cur) -> None:
    for col, typ in _ANALYSES_COLUMNS:
        _add_column(cur, "analyses", col, typ)


def _migrate_analyses_constraints(conn) -> None:
    """Довести старую базу до нынешнего вида: UNIQUE(chat_id) и FK на chats/operators у analyses.
    SQLite не умеет ADD CONSTRAINT — пересоздаём таблицу, сохраняя строки и колонки.
    Дубли chat_id (старые данные): оставляем самый новый (max id). FK на время пересоздания выключаем:
    строки с осиротевшими chat_id/operator_id остаются (их и так не видно в JOIN-запросах)."""
    r = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='analyses'").fetchone()
    sql = r[0] or ""
    if not sql or "REFERENCES" in sql.upper():
        return
    rows = conn.execute("PRAGMA table_info(analyses)").fetchall()
    cols = [x[1] for x in rows]
    if "chat_id" not in cols or "operator_id" not in cols:
        return
    defs = []
    for _cid, name, typ, notnull, dflt, pk in rows:
        if name == "chat_id":
            defs.append("chat_id INTEGER REFERENCES chats(id)")
        elif name == "operator_id":
            defs.append("operator_id INTEGER REFERENCES operators(id)")
        elif pk:
            defs.append(f"{name} INTEGER PRIMARY KEY")
        else:
            piece = f"{name} {typ or 'TEXT'}"
            if notnull:
                piece += " NOT NULL"
            if dflt is not None:
                piece += f" DEFAULT {dflt}"
            defs.append(piece)
    defs.append("UNIQUE(chat_id)")
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM analyses WHERE chat_id IS NOT NULL AND id NOT IN "
                     "(SELECT MAX(id) FROM analyses WHERE chat_id IS NOT NULL GROUP BY chat_id)")
        conn.execute("ALTER TABLE analyses RENAME TO analyses__old")
        conn.execute("CREATE TABLE analyses (" + ", ".join(defs) + ")")
        conn.execute("INSERT INTO analyses SELECT * FROM analyses__old")
        conn.execute("DROP TABLE analyses__old")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("PRAGMA foreign_keys=ON")


def _migrate_group_summaries(cur) -> None:
    """Статус фоновой сборки сводки, ключ (оператор, этап, область) и первая точка истории."""
    had = _columns(cur, "llm_group_summaries")
    _add_column(cur, "llm_group_summaries", "status", "TEXT")
    _add_column(cur, "llm_group_summaries", "error", "TEXT")
    # Процесс, поставивший 'running' (см. PROCESS_OWNER): мёртвый владелец — статус снимаем сразу
    _add_column(cur, "llm_group_summaries", "owner", "TEXT")
    if "stage" not in had or "scope" not in had:
        # Сводка стала на (оператор, этап, область). Кэш регенерируется — пересоздаём.
        cur.execute("DROP TABLE IF EXISTS llm_group_summaries")
        cur.execute("""
            CREATE TABLE llm_group_summaries (
                operator_id INTEGER, stage INTEGER DEFAULT 2, scope TEXT DEFAULT 'all',
                content_md TEXT, model TEXT, n INTEGER, status TEXT, error TEXT, created_at TEXT,
                owner TEXT, PRIMARY KEY (operator_id, stage, scope)
            )
        """)
    # История сводок появилась позже: первой точкой берём уже готовые сводки. Проверка «пусто» — в самом запросе:
    # два воркера стартуют разом, отдельная проверка дала бы двойные строки
    cur.execute("INSERT INTO llm_group_history (operator_id, stage, scope, content_md, n, created_at) "
                "SELECT operator_id, stage, scope, content_md, n, created_at FROM llm_group_summaries "
                "WHERE status = 'done' AND content_md IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM llm_group_history)")


def _migrate_users(cur) -> None:
    if _add_column(cur, "users", "seller_base", "INTEGER DEFAULT 0"):
        # Доступ к базе продажника сразу у админов, которые сами загружали переписки продажников
        cur.execute("UPDATE users SET seller_base = 1 WHERE role = 'admin' AND operator_id IS NOT NULL "
                    "AND id IN (SELECT DISTINCT uploaded_by FROM analyses "
                    "WHERE COALESCE(stage, 2) = 2 AND uploaded_by IS NOT NULL)")
        cur.connection.commit()


def _migrate_uploads(cur) -> None:
    """Названия загрузок; у каждого разбора есть загрузка; сводки — на загрузку, а не на оператора."""
    # Название загрузки (пакета batch_id) — даёт пользователь, видно в списке анализов и в отчёте
    cur.execute("CREATE TABLE IF NOT EXISTS batch_titles (batch_id TEXT PRIMARY KEY, title TEXT, updated_at TEXT)")
    # Пометка «выборочная загрузка» (curated): такие батчи набраны вручную (например, «неудачные переписки»),
    # и сравнение их со случайными загрузками в динамике дало бы артефакт отбора — сравнение предупреждает
    _add_column(cur, "batch_titles", "curated", "INTEGER DEFAULT 0")
    # Старые одиночные анализы без пакета: каждый — своя загрузка (иначе её не назвать)
    cur.execute("UPDATE analyses SET batch_id = 'solo' || id WHERE batch_id IS NULL OR batch_id = ''")
    # Разовый перенос старых сводок
    _migrate_group_scopes(cur)


def init_db():
    """Создать недостающие таблицы и довести старую базу до нынешнего вида. Можно запускать сколько угодно раз.
    Порядок шагов важен: каждый следующий рассчитывает на таблицы и колонки предыдущих."""
    with _db() as conn:
        cur = conn.cursor()
        cur.executescript(_TABLES)
        _migrate_set_reports_autoincrement(conn)
        # chat_comparisons появилась без owner — добавляем (жив ли процесс, запустивший сравнение)
        _add_column(cur, "chat_comparisons", "owner", "TEXT")
        conn.commit()

        _migrate_analyses(cur)
        # UNIQUE(chat_id) и FK: довести старую базу до нынешнего вида (пересоздание таблицы)
        _migrate_analyses_constraints(conn)
        # Имя владельца набора на момент создания (владелец мог быть удалён — owner_id тогда NULL)
        _add_column(cur, "outcome_sets", "owner_name", "TEXT")
        # Вопрос к ИИ: процесс, который на него отвечает (умер — вопрос прерван, а не «в работе» навсегда)
        _add_column(cur, "llm_group_qa", "owner", "TEXT")
        _migrate_group_summaries(cur)
        _migrate_users(cur)
        # Отпечаток файла — чтобы не загружать один файл дважды
        _add_column(cur, "chats", "file_hash", "TEXT")
        # Скрытие оператора из выпадающего списка загрузки (без удаления данных/логина)
        _add_column(cur, "operators", "hidden", "INTEGER DEFAULT 0")
        # Память живого разбора: отработанные шаги сценария (появились позже таблицы live_state)
        _add_column(cur, "live_state", "steps_json", "TEXT")
        # Настройки приложения «ключ → значение» (бюджет ИИ на месяц и т.п.)
        cur.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        _migrate_uploads(cur)
        for ddl in _INDEXES:                        # после миграций, когда все колонки уже есть
            cur.execute(ddl)
        # Последней: все колонки и индексы уже есть, пересобранные таблицы их сохранят
        _migrate_autoincrement(conn)
