"""
Simple SQLite persistence for Analis.

Tables:
- operators
- clients
- uploaded_chats (raw file + parsed summary)
- analyses (full metrics + profiles)
"""
import re
import sqlite3
import unicodedata
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app import errors
from app.security import get_password_hash, verify_password as _verify_password, needs_rehash

DB_PATH = Path(os.environ.get("ANALIS_DB_PATH", "data/analis.db"))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

def get_conn():
    conn = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def _db():
    """Соединение на время блока: успех → commit (если была запись), исключение → rollback, всегда close."""
    conn = get_conn()
    try:
        yield conn
        if conn.in_transaction:
            conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()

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
    conn.execute("BEGIN IMMEDIATE")
    try:
        cols_of = lambda t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
        for name, sql in _todo():                  # заново: соседний воркер мог уже всё сделать
            indexes = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (name,))]
            conn.execute(f"ALTER TABLE {name} RENAME TO {name}__old")
            conn.execute(_PK_RE.sub("id INTEGER PRIMARY KEY AUTOINCREMENT", sql, count=1))
            conn.execute(f"INSERT INTO {name} SELECT * FROM {name}__old")
            conn.execute(f"DROP TABLE {name}__old")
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
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def init_db():
    with _db() as conn:
        cur = conn.cursor()

        cur.executescript("""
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

    CREATE TABLE IF NOT EXISTS analyses (
        id INTEGER PRIMARY KEY,
        chat_id INTEGER,
        operator_id INTEGER,
        metrics_json TEXT,
        profiles_json TEXT,
        qualitative_json TEXT,
        created_at TEXT
    );

    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        hashed_password TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'operator',  -- 'admin' or 'operator'
        operator_id INTEGER,
        created_at TEXT
    );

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
    """)
        _migrate_set_reports_autoincrement(conn)
        # chat_comparisons появилась без owner — добавляем (жив ли процесс, запустивший сравнение)
        if "owner" not in {r[1] for r in cur.execute("PRAGMA table_info(chat_comparisons)")}:
            try:
                cur.execute("ALTER TABLE chat_comparisons ADD COLUMN owner TEXT")
            except sqlite3.OperationalError as e:
                # Воркеров два, оба стартуют разом: колонку мог только что добавить соседний
                if "duplicate column" not in str(e).lower():
                    raise

        conn.commit()

        # Migration for new columns (Variant A support + full result)
        cur.execute("PRAGMA table_info(analyses)")
        existing_cols = {row[1] for row in cur.fetchall()}

        if "declared_messages" not in existing_cols:
            cur.execute("ALTER TABLE analyses ADD COLUMN declared_messages INTEGER")
        if "parsed_messages" not in existing_cols:
            cur.execute("ALTER TABLE analyses ADD COLUMN parsed_messages INTEGER")
        if "full_analysis_json" not in existing_cols:
            cur.execute("ALTER TABLE analyses ADD COLUMN full_analysis_json TEXT")
        if "batch_id" not in existing_cols:
            # Группировка переписок одной загрузки в один пакетный отчёт
            cur.execute("ALTER TABLE analyses ADD COLUMN batch_id TEXT")
        if "llm_qualitative_json" not in existing_cols:
            # Кэш качественного разбора ИИ по одной переписке: {md, model, created_at}
            cur.execute("ALTER TABLE analyses ADD COLUMN llm_qualitative_json TEXT")
        if "llm_block3_json" not in existing_cols:
            # Блок 3 через ИИ: {block3:{...}, model, created_at} или {status:running/error}
            cur.execute("ALTER TABLE analyses ADD COLUMN llm_block3_json TEXT")
        if "stage" not in existing_cols:
            # Этап переписки: 1 — знакомство (разбор с пропусками), 2 — второй+ (весь диалог)
            cur.execute("ALTER TABLE analyses ADD COLUMN stage INTEGER DEFAULT 2")
        if "uploaded_by" not in existing_cols:
            # Кто загрузил (users.id). Не-админ видит только свои загрузки.
            cur.execute("ALTER TABLE analyses ADD COLUMN uploaded_by INTEGER")
        if "interim" not in existing_cols:
            # Промежуточная переписка (ещё не доведена до финала): разбор и сводка учитывают
            # то, что уже есть, без минуса за отсутствие финала; в средние баллы идёт как обычная
            cur.execute("ALTER TABLE analyses ADD COLUMN interim INTEGER DEFAULT 0")
        if "text_updated_at" not in existing_cols:
            # Текст переписки обновили из того же файла после разбора (новая сборка текста) — разбор устарел
            cur.execute("ALTER TABLE analyses ADD COLUMN text_updated_at TEXT")
        if "interim_at" not in existing_cols:
            # Когда меняли отметку — сводка, собранная раньше, устарела
            cur.execute("ALTER TABLE analyses ADD COLUMN interim_at TEXT")
        # Исход переписки продажника (купил / отказался / пропал / не ясно) и состояние его определения ИИ
        for col, typ in (("outcome_ai", "TEXT"), ("outcome_user", "TEXT"), ("outcome_user_by", "INTEGER"),
                         ("outcome_user_at", "TEXT"), ("outcome_status", "TEXT"), ("outcome_owner", "TEXT"),
                         ("outcome_started_at", "TEXT"), ("outcome_error", "TEXT"),
                         # метка захвата: результат пишет только тот, кто занял (перехват меняет метку)
                         ("outcome_claim", "TEXT")):
            if col not in existing_cols:
                try:
                    cur.execute(f"ALTER TABLE analyses ADD COLUMN {col} {typ}")
                except sqlite3.OperationalError as e:
                    # Воркеров два, оба стартуют разом: колонку мог только что добавить соседний
                    if "duplicate column" not in str(e).lower():
                        raise

        # Имя владельца набора на момент создания (владелец мог быть удалён — owner_id тогда NULL)
        if "owner_name" not in {r[1] for r in cur.execute("PRAGMA table_info(outcome_sets)")}:
            try:
                cur.execute("ALTER TABLE outcome_sets ADD COLUMN owner_name TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise

        # Статус фоновой генерации сводки по группе
        cur.execute("PRAGMA table_info(llm_group_summaries)")
        gcols = {row[1] for row in cur.fetchall()}
        if gcols and "status" not in gcols:
            cur.execute("ALTER TABLE llm_group_summaries ADD COLUMN status TEXT")
        if gcols and "error" not in gcols:
            cur.execute("ALTER TABLE llm_group_summaries ADD COLUMN error TEXT")
        if gcols and "owner" not in gcols:
            # Процесс, поставивший 'running' (см. PROCESS_OWNER): мёртвый владелец — статус снимаем сразу
            cur.execute("ALTER TABLE llm_group_summaries ADD COLUMN owner TEXT")
        # Вопрос к ИИ: процесс, который на него отвечает (умер — вопрос прерван, а не «в работе» навсегда)
        if "owner" not in {r[1] for r in cur.execute("PRAGMA table_info(llm_group_qa)")}:
            try:
                cur.execute("ALTER TABLE llm_group_qa ADD COLUMN owner TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        if gcols and ("stage" not in gcols or "scope" not in gcols):
            # Сводка стала на (оператор, этап, область). Кэш регенерируется — пересоздаём.
            cur.execute("DROP TABLE IF EXISTS llm_group_summaries")
            cur.execute("""
            CREATE TABLE llm_group_summaries (
                operator_id INTEGER, stage INTEGER DEFAULT 2, scope TEXT DEFAULT 'all',
                content_md TEXT, model TEXT, n INTEGER, status TEXT, error TEXT, created_at TEXT,
                PRIMARY KEY (operator_id, stage, scope)
            )
        """)

        # История сводок появилась позже: первой точкой берём уже готовые сводки
        if not cur.execute("SELECT 1 FROM llm_group_history LIMIT 1").fetchone():
            cur.execute("INSERT INTO llm_group_history (operator_id, stage, scope, content_md, n, created_at) "
                        "SELECT operator_id, stage, scope, content_md, n, created_at FROM llm_group_summaries "
                        "WHERE status = 'done' AND content_md IS NOT NULL")

        cur.execute("PRAGMA table_info(users)")
        user_cols = {row[1] for row in cur.fetchall()}
        if not user_cols:
            # create if not exists in migration too, but since script above
            pass
        if "seller_base" not in user_cols:
            try:
                cur.execute("ALTER TABLE users ADD COLUMN seller_base INTEGER DEFAULT 0")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
            else:
                # Доступ к базе продажника сразу у админов, которые сами загружали переписки продажников
                cur.execute("UPDATE users SET seller_base = 1 WHERE role = 'admin' AND operator_id IS NOT NULL "
                            "AND id IN (SELECT DISTINCT uploaded_by FROM analyses "
                            "WHERE COALESCE(stage, 2) = 2 AND uploaded_by IS NOT NULL)")
                cur.connection.commit()

        # Migration for file hash to prevent duplicate uploads
        cur.execute("PRAGMA table_info(chats)")
        chat_cols = {row[1] for row in cur.fetchall()}
        if "file_hash" not in chat_cols:
            cur.execute("ALTER TABLE chats ADD COLUMN file_hash TEXT")

        # Скрытие оператора из выпадающего списка загрузки (без удаления данных/логина).
        cur.execute("PRAGMA table_info(operators)")
        op_cols = {row[1] for row in cur.fetchall()}
        if "hidden" not in op_cols:
            cur.execute("ALTER TABLE operators ADD COLUMN hidden INTEGER DEFAULT 0")

        # Настройки приложения «ключ → значение» (бюджет ИИ на месяц и т.п.)
        cur.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")

        # Название загрузки (пакета batch_id) — даёт пользователь, видно в списке анализов и в отчёте
        cur.execute("CREATE TABLE IF NOT EXISTS batch_titles (batch_id TEXT PRIMARY KEY, title TEXT, updated_at TEXT)")
        # Старые одиночные анализы без пакета: каждый — своя загрузка (иначе её не назвать)
        cur.execute("UPDATE analyses SET batch_id = 'solo' || id WHERE batch_id IS NULL OR batch_id = ''")
        # Сводка ИИ — на загрузку, а не на оператора: разовый перенос старых сводок
        _migrate_group_scopes(cur)

        # Индексы под частые выборки — после миграций, когда все колонки уже есть:
        # списки и статистика оператора (operator_id [+ stage] [+ uploaded_by]), видимость
        # не-админа (uploaded_by), пакет загрузки (batch_id), дедуп файла (file_hash + JOIN по chat_id)
        for _ddl in (
            "CREATE INDEX IF NOT EXISTS idx_analyses_operator_stage_uploader ON analyses (operator_id, stage, uploaded_by)",
            "CREATE INDEX IF NOT EXISTS idx_analyses_uploaded_by ON analyses (uploaded_by)",
            "CREATE INDEX IF NOT EXISTS idx_analyses_batch ON analyses (batch_id)",
            "CREATE INDEX IF NOT EXISTS idx_analyses_chat ON analyses (chat_id)",
            "CREATE INDEX IF NOT EXISTS idx_chats_file_hash ON chats (file_hash)",
        ):
            cur.execute(_ddl)
        # Последней: все колонки и индексы уже есть, пересобранные таблицы их сохранят
        _migrate_autoincrement(conn)

def get_all_operators(include_hidden: bool = False) -> List[Dict]:
    """Список операторов (id, name) для выбора при загрузке. Скрытые — не показываем."""
    with _db() as conn:
        cur = conn.cursor()
        if include_hidden:
            cur.execute("SELECT id, name, COALESCE(hidden,0) AS hidden FROM operators ORDER BY name COLLATE NOCASE")
        else:
            cur.execute("SELECT id, name FROM operators WHERE COALESCE(hidden,0)=0 ORDER BY name COLLATE NOCASE")
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def get_operator_by_id(operator_id: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM operators WHERE id = ?", (operator_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def get_operator_by_name(name: str) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM operators WHERE name = ?", (name,))
        row = cur.fetchone()
    return dict(row) if row else None


def ensure_operator(name: str) -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("INSERT OR IGNORE INTO operators (name, created_at) VALUES (?, ?)", (name, datetime.now().isoformat()))
        cur.execute("SELECT id FROM operators WHERE name = ?", (name,))
        row = cur.fetchone()
    return row["id"]

def save_chat(operator_id: int, client_name: str, filename: str, message_count: int, turn_count: int, raw_summary: dict, file_hash: str = None) -> int:
    # Одно имя — одна запись клиента, в какой бы нормальной форме Unicode оно ни пришло
    client_name = unicodedata.normalize("NFC", client_name) if client_name else client_name
    filename = unicodedata.normalize("NFC", filename) if filename else filename
    with _db() as conn:
        cur = conn.cursor()

        # ensure client
        cur.execute("INSERT OR IGNORE INTO clients (name, operator_id, created_at) VALUES (?, ?, ?)",
                    (client_name, operator_id, datetime.now().isoformat()))
        cur.execute("SELECT id FROM clients WHERE name = ? AND operator_id = ?", (client_name, operator_id))
        client_id = cur.fetchone()["id"]

        cur.execute("""
        INSERT INTO chats (operator_id, client_id, original_filename, message_count, turn_count, stored_at, raw_data, file_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (operator_id, client_id, filename, message_count, turn_count, datetime.now().isoformat(), json.dumps(raw_summary, ensure_ascii=False), file_hash))

        chat_id = cur.lastrowid
    return chat_id

def save_analysis(chat_id: int, operator_id: int, declared: int, parsed: int, metrics: dict, profiles: dict, qualitative: dict, full_analysis: dict = None, batch_id: str = None, stage: int = 2, uploaded_by: int = None,
                  interim: bool = False) -> int:
    with _db() as conn:
        cur = conn.cursor()
        full_json = json.dumps(full_analysis, ensure_ascii=False, default=str) if full_analysis else None
        cur.execute("""
        INSERT INTO analyses (chat_id, operator_id, declared_messages, parsed_messages, metrics_json, profiles_json, qualitative_json, full_analysis_json, batch_id, stage, uploaded_by, interim, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
            chat_id,
            operator_id,
            declared,
            parsed,
            json.dumps(metrics, ensure_ascii=False),
            json.dumps(profiles, ensure_ascii=False),
            json.dumps(qualitative, ensure_ascii=False),
            full_json,
            batch_id,
            int(stage or 2),
            uploaded_by,
            1 if interim else 0,
            datetime.now().isoformat()
        ))
        aid = cur.lastrowid
        if not batch_id:
            # Одиночный анализ — сам себе загрузка: у каждой загрузки есть ключ (название, удаление)
            cur.execute("UPDATE analyses SET batch_id = 'solo' || id WHERE id = ?", (aid,))
    return aid


# src исхода ИИ и разметки продажника после смены отметки «ещё идёт»: оба определены при другой отметке —
# не совпадает ни с одной text_stamp, поэтому устарели и снова идут в очередь (как после обновления текста)
INTERIM_CHANGED_SRC = "interim-changed"


def interim_changed(analysis_id: int, used: bool) -> bool:
    """Отметку «ещё идёт» сменили, пока ИИ работал по отметке used (тогда set_interim не мог пометить
    ещё не сохранённый результат) — результат сохраняют с INTERIM_CHANGED_SRC: он сразу устаревший."""
    with _db() as conn:
        row = conn.execute("SELECT COALESCE(interim, 0) AS interim FROM analyses WHERE id = ?",
                           (int(analysis_id),)).fetchone()
    return bool(row) and bool(row["interim"]) != bool(used)


def set_interim(analysis_id: int, interim: bool) -> bool:
    """Пометка «промежуточная переписка» (вкл/выкл). → изменилась ли отметка.
    Изменилась — исход ИИ и разметка продажника устарели (INTERIM_CHANGED_SRC): ИИ учитывает отметку."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT COALESCE(interim, 0) AS interim FROM analyses WHERE id = ?",
                           (int(analysis_id),)).fetchone()
        if not row or bool(row["interim"]) == bool(interim):
            return False
        conn.execute("UPDATE analyses SET interim = ?, interim_at = ? WHERE id = ?",
                     (1 if interim else 0, datetime.now().isoformat(), int(analysis_id)))
        conn.execute("UPDATE analyses SET outcome_ai = json_set(outcome_ai, '$.src', ?) "
                     "WHERE id = ? AND outcome_ai IS NOT NULL AND json_valid(outcome_ai)",
                     (INTERIM_CHANGED_SRC, int(analysis_id)))
        conn.execute("UPDATE seller_tags SET src = ? WHERE analysis_id = ? AND result_json IS NOT NULL",
                     (INTERIM_CHANGED_SRC, int(analysis_id)))
        return True



def get_chat_transcript(analysis_id: int) -> Optional[str]:
    """Достать сохранённый транскрипт переписки для качественного разбора.

    Транскрипт кладётся при загрузке в chats.raw_data (JSON, ключ 'transcript').
    Для старых записей (до появления транскрипта) вернёт None.
    """
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT c.raw_data
        FROM analyses a JOIN chats c ON a.chat_id = c.id
        WHERE a.id = ?
    """, (analysis_id,))
        row = cur.fetchone()
    if not row or not row["raw_data"]:
        return None
    try:
        data = json.loads(row["raw_data"])
    except Exception:
        return None
    t = data.get("transcript")
    return t if isinstance(t, str) and t.strip() else None


def save_llm_qualitative(analysis_id: int, md: str, model: str, data: dict = None) -> None:
    """Сохранить (закэшировать) разбор ИИ по одной переписке.

    data — структурированные баллы/рекомендации (если модель вернула JSON).
    """
    payload = {
        "md": md,
        "model": model,
        "created_at": datetime.now().isoformat(),
        "status": "done",
    }
    if data:
        payload["data"] = data
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE analyses SET llm_qualitative_json = ? WHERE id = ?",
                    (json.dumps(payload, ensure_ascii=False), analysis_id))


# Статус фоновой генерации живёт в том же JSON, что и результат: {md, data, model, created_at,
# status, error, status_at}. created_at — время готового разбора, status_at — время статуса.
# Неудачная перегенерация не стирает прошлый разбор: меняются только status/error/status_at.
LLM_STALE_MINUTES = 30       # 'running' старше — зависший: можно перехватить, на странице — «прервалась»
STARTUP_STALE_MINUTES = 15   # при старте процесса прерванными считаем только такие (соседний воркер жив)
LLM_INTERRUPTED = "Разбор прервался (сервис перезапускали) — запустите его снова."
GROUP_INTERRUPTED = "Сборка сводки прервалась (сервис перезапускали) — запустите её снова."
QA_INTERRUPTED = "Ответ прервался (сервис перезапускали) — задайте вопрос снова."
QA_STALE_MINUTES = 10       # вопрос без записанного владельца (старые строки) — прерван, если висит дольше


def qa_dead(row: dict) -> bool:
    """'running' вопроса к ИИ, на который уже никто не отвечает: процесс-владелец умер;
    у старых строк без владельца — висит дольше QA_STALE_MINUTES."""
    if row.get("status") != "running":
        return False
    alive = owner_alive(row.get("owner"))
    if alive is not None:
        return not alive        # процесс жив — ответ ещё идёт (с повторами бывает и дольше получаса); поток сам запишет итог
    return (row.get("created_at") or "") < (datetime.now() - timedelta(minutes=QA_STALE_MINUTES)).isoformat()

# JSON столбца → объект для json_set (битый/пустой — с чистого листа)
_LLM_JSON_BASE = ("CASE WHEN llm_qualitative_json IS NOT NULL AND json_valid(llm_qualitative_json) "
                  "AND json_type(llm_qualitative_json) = 'object' THEN llm_qualitative_json ELSE '{}' END")
# Время статуса: status_at, у старых записей «только статус» — created_at
_LLM_STATUS_AT = ("COALESCE(json_extract(llm_qualitative_json, '$.status_at'), "
                  "json_extract(llm_qualitative_json, '$.created_at'), '')")


def _read_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _proc_start(pid: int) -> Optional[str]:
    """Время старта процесса (поле 22 /proc/<pid>/stat) — отличает процесс от нового с тем же pid.
    None — процесса нет; "" — /proc недоступен."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return None
    except OSError:
        return ""
    fields = raw.rpartition(")")[2].split()
    return fields[19] if len(fields) > 19 else ""


_BOOT_ID = _read_boot_id()
# Владелец статуса 'running': загрузка ОС + pid + время старта процесса. Воркеры gunicorn
# на одном хосте — по нему видно, жив ли процесс, поставивший статус (после рестарта — нет)
PROCESS_OWNER = f"{_BOOT_ID}:{os.getpid()}:{_proc_start(os.getpid()) or ''}"


def owner_alive(owner: Optional[str]) -> Optional[bool]:
    """Жив ли процесс-владелец статуса. None — владелец не записан (старая запись): судим по возрасту."""
    if not owner:
        return None
    try:
        boot, pid_s, start = owner.rsplit(":", 2)
        pid = int(pid_s)
    except ValueError:
        return False
    if boot and _BOOT_ID and boot != _BOOT_ID:
        return False                       # машину перезагружали
    now_start = _proc_start(pid)
    if now_start is None:
        return False                       # процесса нет
    if now_start == "" or not start:
        # /proc недоступен — хотя бы проверяем, что pid существует
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True
    return now_start == start              # другой процесс с тем же pid — владелец умер


def llm_has_result(q: Optional[dict]) -> bool:
    """Есть ли в записи готовый разбор (текст или структурированные данные)."""
    return isinstance(q, dict) and bool(q.get("md") or q.get("data"))


def llm_status_at(q: Optional[dict]) -> str:
    if not isinstance(q, dict):
        return ""
    return q.get("status_at") or ("" if llm_has_result(q) else (q.get("created_at") or ""))


def llm_running_stale(q: Optional[dict], minutes: int = LLM_STALE_MINUTES) -> bool:
    """'running' мёртвый: процесс-владелец умер (рестарт), нет метки времени или пульса дольше minutes."""
    if not isinstance(q, dict) or q.get("status") != "running":
        return False
    if owner_alive(q.get("owner")) is False:
        return True
    return llm_status_at(q) < (datetime.now() - timedelta(minutes=minutes)).isoformat()


def save_llm_status(analysis_id: int, status: str, error: str = None) -> None:
    """Пометить статус фоновой генерации разбора: 'running' | 'error'. Прошлый разбор (md/data) сохраняется."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE analyses SET llm_qualitative_json = json_set({_LLM_JSON_BASE}, "
            "'$.status', ?, '$.error', ?, '$.status_at', ?, '$.owner', ?) WHERE id = ?",
            (status, error, datetime.now().isoformat(), PROCESS_OWNER if status == "running" else None, analysis_id),
        )


def release_llm_running(analysis_id: int) -> None:
    """Снять свой 'running' без нового разбора (разбор уже готов): прошлый результат остаётся."""
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE analyses SET llm_qualitative_json = json_remove(json_set(llm_qualitative_json, "
            "'$.status', 'done', '$.error', NULL), '$.status_at', '$.owner') "
            "WHERE id = ? AND json_valid(llm_qualitative_json) "
            "AND json_extract(llm_qualitative_json, '$.status') = 'running'",
            (analysis_id,),
        )
        conn.commit()
    finally:
        conn.close()


def touch_llm_running(analysis_ids: List[int]) -> None:
    """Пульс длинной задачи: обновить status_at у своих ещё не разобранных 'running',
    чтобы их не сочли зависшими, пока очередь до них не дошла."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE analyses SET llm_qualitative_json = json_set(llm_qualitative_json, '$.status_at', ?) "
            f"WHERE id IN ({','.join('?' * len(ids))}) AND json_valid(llm_qualitative_json) "
            "AND json_extract(llm_qualitative_json, '$.status') = 'running'",
            (datetime.now().isoformat(), *ids),
        )
        conn.commit()
    finally:
        conn.close()


def get_transcript_ids(analysis_ids: List[int]) -> set:
    """id анализов, у которых сохранён текст переписки, — одним запросом (без чтения в Python)."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return set()
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT a.id FROM analyses a JOIN chats c ON a.chat_id = c.id "
            f"WHERE a.id IN ({','.join('?' * len(ids))}) AND c.raw_data IS NOT NULL AND json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text' "
            "AND length(trim(json_extract(c.raw_data, '$.transcript'), ' ' || char(9, 10, 13))) > 0",
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows}


def get_transcript_lengths(analysis_ids: List[int]) -> Dict[int, int]:
    """id анализа → длина текста переписки в знаках, без чтения самих текстов (для отбора в набор)."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return {}
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT a.id, length(json_extract(c.raw_data, '$.transcript')) FROM analyses a JOIN chats c ON a.chat_id = c.id "
            f"WHERE a.id IN ({','.join('?' * len(ids))}) AND c.raw_data IS NOT NULL AND json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text'",
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: int(r[1] or 0) for r in rows}


def get_transcripts(analysis_ids: List[int]) -> Dict[int, str]:
    """id анализа → текст переписки одним запросом (для счёта ответов по дням). Без текста — id нет в словаре."""
    ids = [int(i) for i in analysis_ids or [] if i]
    if not ids:
        return {}
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT a.id, json_extract(c.raw_data, '$.transcript') FROM analyses a JOIN chats c ON a.chat_id = c.id "
            f"WHERE a.id IN ({','.join('?' * len(ids))}) AND c.raw_data IS NOT NULL AND json_valid(c.raw_data) "
            "AND json_type(c.raw_data, '$.transcript') = 'text'",
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: r[1] for r in rows if r[1] and r[1].strip()}


def get_llm_qualitative(analysis_id: int) -> Optional[Dict]:
    """Вернуть закэшированный разбор ИИ ({md, model, created_at, data?}) или None."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT llm_qualitative_json FROM analyses WHERE id = ?", (analysis_id,))
        row = cur.fetchone()
    if not row or not row["llm_qualitative_json"]:
        return None
    try:
        return json.loads(row["llm_qualitative_json"])
    except Exception:
        return None


def clear_stale_llm_running(max_age_minutes: int = STARTUP_STALE_MINUTES) -> None:
    """После рестарта воркера фоновые джобы мертвы — не крутить спиннер вечно.

    Воркеров gunicorn несколько, свежий 'running' может принадлежать живому соседу. Поэтому
    прерванным считаем 'running', чей процесс-владелец умер; у старых записей без владельца —
    старше max_age_minutes (или без метки времени); любой — без пульса дольше LLM_STALE_MINUTES.
    Прошлый разбор и прошлая сводка сохраняются — ставится только статус ошибки.
    """
    with _db() as conn:
        cur = conn.cursor()
        now = datetime.now()
        young = (now - timedelta(minutes=max_age_minutes)).isoformat()
        dead_line = (now - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()

        def dead(owner, at) -> bool:
            alive = owner_alive(owner)
            if alive is False:
                return True
            return (at or "") < (young if alive is None else dead_line)

        cur.execute(
            "SELECT id, llm_qualitative_json FROM analyses WHERE llm_qualitative_json IS NOT NULL "
            "AND json_valid(llm_qualitative_json) AND json_type(llm_qualitative_json) = 'object' "
            "AND json_extract(llm_qualitative_json, '$.status') = 'running'"
        )
        for row in cur.fetchall():
            q = json.loads(row["llm_qualitative_json"])
            if dead(q.get("owner"), llm_status_at(q)):
                # Сравниваем с прочитанным: за это время разбор мог закончиться
                cur.execute(
                    "UPDATE analyses SET llm_qualitative_json = json_remove(json_set(llm_qualitative_json, "
                    "'$.status', 'error', '$.error', ?, '$.status_at', ?), '$.owner') "
                    "WHERE id = ? AND llm_qualitative_json = ?",
                    (LLM_INTERRUPTED, now.isoformat(), row["id"], row["llm_qualitative_json"]),
                )
        cur.execute(
            "SELECT operator_id, stage, scope, owner, created_at FROM llm_group_summaries WHERE status = 'running'"
        )
        for row in cur.fetchall():
            if dead(row["owner"], row["created_at"]):
                # Текст прошлой сводки остаётся (на экране — с пометкой), дату берут из истории
                cur.execute(
                    "UPDATE llm_group_summaries SET status = 'error', error = ?, owner = NULL "
                    "WHERE operator_id = ? AND stage = ? AND scope = ? AND status = 'running' "
                    "AND COALESCE(created_at, '') = ?",
                    (GROUP_INTERRUPTED, row["operator_id"], row["stage"], row["scope"], row["created_at"] or ""),
                )
        # Воркеров gunicorn несколько: свежий вопрос может отвечаться в соседнем — прерван, только если его процесс умер
        cur.execute("SELECT id, status, owner, created_at FROM llm_group_qa WHERE status = 'running'")
        for row in cur.fetchall():
            if qa_dead(dict(row)):
                cur.execute("UPDATE llm_group_qa SET status = 'error', error = ? WHERE id = ? AND status = 'running'",
                            (QA_INTERRUPTED, row["id"]))


def save_group_summary(operator_id: int, stage: int, scope: str, md: str, model: str, n: int) -> None:
    now = datetime.now().isoformat()
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO llm_group_summaries (operator_id, stage, scope, content_md, model, n, created_at, status, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'done', NULL)
        ON CONFLICT(operator_id, stage, scope) DO UPDATE SET
            content_md = excluded.content_md,
            model = excluded.model,
            n = excluded.n,
            created_at = excluded.created_at,
            status = 'done',
            error = NULL,
            owner = NULL
    """, (operator_id, int(stage or 2), scope or 'all', md, model, n, now))
        cur.execute("INSERT INTO llm_group_history (operator_id, stage, scope, content_md, n, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (operator_id, int(stage or 2), scope or 'all', md, n, now))
        # Храним последние 20 сводок на группу
        cur.execute("DELETE FROM llm_group_history WHERE operator_id = ? AND stage = ? AND scope = ? AND id NOT IN "
                    "(SELECT id FROM llm_group_history WHERE operator_id = ? AND stage = ? AND scope = ? "
                    "ORDER BY created_at DESC LIMIT 20)", (operator_id, int(stage or 2), scope or 'all') * 2)


def get_group_history(operator_id: int, stage: int, scope: str, limit: int = 12) -> List[Dict]:
    """Прошлые сводки группы, новые первыми."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT content_md, n, created_at FROM llm_group_history WHERE operator_id = ? AND stage = ? AND scope = ? "
                    "ORDER BY created_at DESC LIMIT ?", (operator_id, int(stage or 2), scope or 'all', limit))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def save_group_status(operator_id: int, stage: int, scope: str, status: str, error: str = None) -> None:
    """Статус фоновой генерации сводки (оператор, этап, область): 'running' | 'error'."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        INSERT INTO llm_group_summaries (operator_id, stage, scope, status, error, created_at, owner)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(operator_id, stage, scope) DO UPDATE SET
            status = excluded.status,
            error = excluded.error,
            created_at = excluded.created_at,
            owner = excluded.owner
    """, (operator_id, int(stage or 2), scope or 'all', status, error, datetime.now().isoformat(),
              PROCESS_OWNER if status == "running" else None))


def touch_group_running(operator_id: int, stage: int, scope: str) -> None:
    """Пульс сборки сводки: свежая метка у своего 'running' (created_at здесь — время статуса)."""
    conn = get_conn()
    try:
        conn.execute("UPDATE llm_group_summaries SET created_at = ? WHERE operator_id = ? AND stage = ? "
                     "AND scope = ? AND status = 'running'",
                     (datetime.now().isoformat(), operator_id, int(stage or 2), scope or 'all'))
        conn.commit()
    finally:
        conn.close()


def get_group_summary(operator_id: int, stage: int, scope: str) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT content_md, model, n, created_at, status, error, owner FROM llm_group_summaries WHERE operator_id = ? AND stage = ? AND scope = ?",
                    (operator_id, int(stage or 2), scope or 'all'))
        row = cur.fetchone()
    return dict(row) if row else None



def get_all_analyses(limit: int = 50) -> List[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        ORDER BY a.created_at DESC
        LIMIT ?
    """, (limit,))
        rows = [dict(r) for r in cur.fetchall()]
    return rows

def get_regen_rows() -> List[Dict]:
    """Лёгкая выборка всех анализов для массовой перегенерации: без JSON-колонок.

    Те же JOIN и порядок, что в get_all_analyses (переписки без собеседника/оператора не попадают)."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.id, a.operator_id, a.stage, a.uploaded_by, a.batch_id, a.created_at, COALESCE(a.interim, 0) AS interim,
               cl.name as client_name, o.name as operator_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        ORDER BY a.created_at DESC
    """)
        rows = [dict(r) for r in cur.fetchall()]
    return rows

def get_refresh_rows(op_id: Optional[int] = None, ids: Optional[List[int]] = None) -> List[Dict]:
    """Строки для «Обновить устаревшее»: как get_regen_rows, плюс разбор ИИ и отметки времени текста и «ещё идёт»."""
    where, args = [], []
    if op_id is not None:
        where.append("a.operator_id = ?")
        args.append(int(op_id))
    if ids is not None:
        where.append(f"a.id IN ({','.join('?' * len(ids))})")
        args += [int(i) for i in ids]
    with _db() as conn:
        rows = conn.execute(
            "SELECT a.id, a.operator_id, a.stage, a.uploaded_by, a.batch_id, a.created_at, a.text_updated_at, a.interim_at, "
            "a.llm_qualitative_json, cl.name AS client_name, o.name AS operator_name FROM analyses a "
            "JOIN chats c ON a.chat_id = c.id JOIN clients cl ON c.client_id = cl.id JOIN operators o ON a.operator_id = o.id "
            + (f"WHERE {' AND '.join(where)} " if where else "") + "ORDER BY a.id", args).fetchall()
    return [dict(r) for r in rows]


def get_analysis_by_id(analysis_id: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.*, c.original_filename, cl.name as client_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        WHERE a.id = ?
    """, (analysis_id,))
        row = cur.fetchone()
    return dict(row) if row else None

def get_analyses_for_operator(operator_id: int, limit: int = 50, uploaded_by: int = None) -> List[Dict]:
    """Анализы оператора. uploaded_by задан → только загрузки этого пользователя."""
    with _db() as conn:
        cur = conn.cursor()
        if uploaded_by is not None:
            cur.execute("""
            SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
            FROM analyses a
            JOIN chats c ON a.chat_id = c.id
            JOIN clients cl ON c.client_id = cl.id
            JOIN operators o ON a.operator_id = o.id
            WHERE a.operator_id = ? AND a.uploaded_by = ?
            ORDER BY a.created_at DESC LIMIT ?
        """, (operator_id, uploaded_by, limit))
        else:
            cur.execute("""
            SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
            FROM analyses a
            JOIN chats c ON a.chat_id = c.id
            JOIN clients cl ON c.client_id = cl.id
            JOIN operators o ON a.operator_id = o.id
            WHERE a.operator_id = ?
            ORDER BY a.created_at DESC LIMIT ?
        """, (operator_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def get_analyses_for_batch(batch_id: str) -> List[Dict]:
    """Переписки одной загрузки (группа отчёта), по id. Те же поля и JOIN, что в get_analyses_for_operator."""
    if not batch_id:
        return []
    with _db() as conn:
        rows = conn.execute("""
            SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
            FROM analyses a
            JOIN chats c ON a.chat_id = c.id
            JOIN clients cl ON c.client_id = cl.id
            JOIN operators o ON a.operator_id = o.id
            WHERE a.batch_id = ?
            ORDER BY a.id
        """, (batch_id,)).fetchall()
    return [dict(r) for r in rows]


def get_operator_uploads(operator_id: int, stage: int, uploaded_by: int = None) -> List[Dict]:
    """Загрузки оператора на этапе, старые первыми: batch_id, uploaded_by, at (время загрузки), n, first_id.
    uploaded_by задан → только загрузки этого пользователя."""
    sql = ("SELECT a.batch_id, a.uploaded_by, MIN(a.created_at) AS at, COUNT(*) AS n, MIN(a.id) AS first_id "
           "FROM analyses a JOIN chats c ON a.chat_id = c.id JOIN clients cl ON c.client_id = cl.id "
           "WHERE a.operator_id = ? AND COALESCE(a.stage, 2) = ? AND a.batch_id IS NOT NULL")
    args: list = [operator_id, int(stage or 2)]
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " GROUP BY a.batch_id, a.uploaded_by ORDER BY at, first_id", args).fetchall()
    return [dict(r) for r in rows]


def get_upload_chances(operator_id: int) -> Dict[tuple, float]:
    """(batch_id, uploaded_by) → средняя готовность клиента купить по разборам загрузки продажника.
    Разборы без фаз (старые) не в счёт: там шанс — на продолжение общения (как в report_view)."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT batch_id, uploaded_by, AVG(json_extract(llm_qualitative_json, '$.data.continuation_chance')) AS v "
            "FROM analyses WHERE operator_id = ? AND COALESCE(stage, 2) = 2 AND batch_id IS NOT NULL "
            "AND CASE WHEN json_valid(llm_qualitative_json) THEN "
            "json_type(llm_qualitative_json, '$.data.phases') = 'object' "
            "AND json_type(llm_qualitative_json, '$.data.continuation_chance') IN ('integer', 'real') ELSE 0 END "
            "GROUP BY batch_id, uploaded_by", (operator_id,)).fetchall()
    return {(r["batch_id"], r["uploaded_by"]): round(r["v"], 1) for r in rows if r["v"] is not None}


def get_group_summaries_for_operator(operator_id: int, stage: int) -> Dict[str, Dict]:
    """scope → строка сводки для всех групп оператора на этапе (для динамики и сравнения загрузок)."""
    with _db() as conn:
        rows = conn.execute("SELECT scope, content_md, n, created_at, status FROM llm_group_summaries "
                            "WHERE operator_id = ? AND stage = ?", (operator_id, int(stage or 2))).fetchall()
    return {r["scope"]: dict(r) for r in rows}


def get_analyses_for_uploader(user_id: int, limit: int = 100) -> List[Dict]:
    """Все анализы, загруженные конкретным пользователем (для списков не-админа)."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.*, c.original_filename, cl.name as client_name, o.name as operator_name
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        WHERE a.uploaded_by = ?
        ORDER BY a.created_at DESC LIMIT ?
    """, (user_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
    return rows

def get_operator_overall_stats(operator_id: int, uploaded_by: int = None) -> Dict:
    """Сводная статистика оператора по всем его перепискам (для кабинета).

    Медиана — по методичке медиана по-переписочных медиан (в секундах).
    Коэффициент — по суммарным символам (символы оператора / символы клиента).
    uploaded_by задан → учитываются только загрузки этого пользователя.
    """
    import statistics as _st
    with _db() as conn:
        cur = conn.cursor()
        _sql = """
        SELECT
            CAST(json_extract(metrics_json, '$.median') AS REAL) AS median,
            CAST(json_extract(metrics_json, '$.n')      AS INTEGER) AS n,
            CAST(json_extract(metrics_json, '$.chars_op') AS INTEGER) AS chars_op,
            CAST(json_extract(metrics_json, '$.chars_cl') AS INTEGER) AS chars_cl,
            llm_qualitative_json, COALESCE(interim, 0) AS interim
        FROM analyses WHERE operator_id = ?
    """
        _params = [operator_id]
        if uploaded_by is not None:
            _sql += " AND uploaded_by = ?"
            _params.append(uploaded_by)
        cur.execute(_sql, _params)
        rows = cur.fetchall()

    medians = [r["median"] for r in rows if r["median"] is not None]
    op_chars = sum((r["chars_op"] or 0) for r in rows)
    cl_chars = sum((r["chars_cl"] or 0) for r in rows)
    total_n = sum((r["n"] or 0) for r in rows)
    scores = []
    for r in rows:
        try:
            q = json.loads(r["llm_qualitative_json"] or "{}")
            data = q.get("data") or {}
            if data.get("overall") is not None:
                scores.append(float(data["overall"]))
        except Exception:
            pass
    return {
        "overall_median_seconds": _st.median(medians) if medians else None,
        "overall_ratio": (op_chars / cl_chars) if cl_chars > 0 else None,
        "total_op_chars": op_chars,
        "total_cl_chars": cl_chars,
        "total_n": total_n,
        "reports": len(rows),
        "avg_ai_score": (sum(scores) / len(scores)) if scores else None,
        "n_ai_scores": len(scores),
        "n_interim": sum(1 for r in rows if r["interim"]),
    }


def get_overall_stats_all(uploaded_by: int = None) -> Dict:
    """Сводная статистика по анализам. uploaded_by задан → только загрузки
    этого пользователя (для изоляции отчётов между админами)."""
    import statistics as _st
    with _db() as conn:
        cur = conn.cursor()
        _sql = """
        SELECT
            CAST(json_extract(metrics_json, '$.median') AS REAL) AS median,
            CAST(json_extract(metrics_json, '$.n')      AS INTEGER) AS n,
            CAST(json_extract(metrics_json, '$.chars_op') AS INTEGER) AS chars_op,
            CAST(json_extract(metrics_json, '$.chars_cl') AS INTEGER) AS chars_cl
        FROM analyses
    """
        _params = []
        if uploaded_by is not None:
            _sql += " WHERE uploaded_by = ?"
            _params.append(uploaded_by)
        cur.execute(_sql, _params)
        rows = cur.fetchall()
    medians = [r["median"] for r in rows if r["median"] is not None]
    op_chars = sum((r["chars_op"] or 0) for r in rows)
    cl_chars = sum((r["chars_cl"] or 0) for r in rows)
    return {
        "overall_median_seconds": _st.median(medians) if medians else None,
        "overall_ratio": (op_chars / cl_chars) if cl_chars > 0 else None,
        "total_op_chars": op_chars,
        "total_cl_chars": cl_chars,
        "total_n": sum((r["n"] or 0) for r in rows),
        "reports": len(rows),
    }



def verify_password(plain_password: str, hashed_password: str) -> bool:
    return _verify_password(plain_password, hashed_password)


def create_user(username: str, password: str, role: str = "operator", operator_id: int = None) -> int:
    with _db() as conn:
        cur = conn.cursor()
        hashed = get_password_hash(password)
        cur.execute("""
        INSERT INTO users (username, hashed_password, role, operator_id, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (username, hashed, role, operator_id, datetime.now().isoformat()))
        uid = cur.lastrowid
    return uid


def update_user_password(user_id: int, new_password: str) -> None:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET hashed_password = ? WHERE id = ?",
            (get_password_hash(new_password), user_id),
        )


def rehash_user_password(user_id: int, plain_password: str) -> None:
    """Перехешировать пароль после успешного входа со старым форматом."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT hashed_password FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
        if row and needs_rehash(row["hashed_password"]):
            cur.execute(
                "UPDATE users SET hashed_password = ? WHERE id = ?",
                (get_password_hash(plain_password), user_id),
            )
            conn.commit()


def count_users() -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM users")
        n = cur.fetchone()[0] or 0
    return int(n)


def get_user_by_username(username: str) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE username = ?", (username,))
        row = cur.fetchone()
    return dict(row) if row else None

def get_user_by_id(user_id: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def chat_exists_for_operator(operator_id: int, file_hash: str) -> bool:
    """Check if operator already has an *active* report (chat + analysis) with this hash.
    This prevents duplicates. If only a chat without analysis remains (e.g. after incomplete delete),
    it will not block re-upload.
    """
    if not file_hash:
        return False
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT c.id
        FROM chats c
        JOIN analyses a ON c.id = a.chat_id
        WHERE c.operator_id = ? AND c.file_hash = ?
        LIMIT 1
    """, (operator_id, file_hash))
        exists = cur.fetchone() is not None
    return exists


def chats_by_hash(file_hash: str) -> List[Dict]:
    """Загруженные переписки с этим файлом: chat_id, analysis_id, operator_id, uploaded_by, raw_data,
    client_name, original_filename."""
    if not file_hash:
        return []
    with _db() as conn:
        rows = conn.execute("""
        SELECT c.id AS chat_id, a.id AS analysis_id, c.operator_id, a.uploaded_by, c.raw_data, cl.name AS client_name,
               c.original_filename
        FROM chats c JOIN analyses a ON a.chat_id = c.id LEFT JOIN clients cl ON cl.id = c.client_id
        WHERE c.file_hash = ?
        ORDER BY a.id
    """, (file_hash,)).fetchall()
    return [dict(r) for r in rows]


def update_chat_transcript(chat_id: int, transcript: str) -> None:
    """Новый текст переписки из того же файла (повторная загрузка): разбор остаётся,
    у разборов этой переписки ставим text_updated_at — в отчёте видно, что разбор старее текста."""
    now = datetime.now().isoformat()
    with _db() as conn:
        row = conn.execute("SELECT raw_data FROM chats WHERE id = ?", (int(chat_id),)).fetchone()
        try:
            raw = json.loads(row["raw_data"]) if row and row["raw_data"] else {}
        except Exception:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        raw["transcript"] = transcript
        conn.execute("UPDATE chats SET raw_data = ? WHERE id = ?", (json.dumps(raw, ensure_ascii=False), int(chat_id)))
        conn.execute("UPDATE analyses SET text_updated_at = ? WHERE chat_id = ?", (now, int(chat_id)))


def hash_exists_for_uploader(uploaded_by: int, file_hash: str) -> bool:
    """Загружал ли этот пользователь этот файл к ЛЮБОМУ оператору (строгий дедуп)."""
    if not file_hash or uploaded_by is None:
        return False
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("""
        SELECT a.id
        FROM analyses a JOIN chats c ON a.chat_id = c.id
        WHERE a.uploaded_by = ? AND c.file_hash = ?
        LIMIT 1
    """, (uploaded_by, file_hash))
        exists = cur.fetchone() is not None
    return exists


_GROUP_TABLES = (("llm_group_summaries", ""), ("llm_group_history", ""), ("llm_group_qa", ""),
                 ("ai_feedback", " AND scope_kind = 'group'"))


def _prune_batch_titles(conn) -> None:
    """Данные загрузок, от которых не осталось ни одной переписки: название, сводка ИИ,
    её история, вопросы к ИИ и споры по сводке (scope 'u<id>.<batch_id>', см. app/groups.py)."""
    conn.execute("DELETE FROM batch_titles WHERE batch_id NOT IN "
                 "(SELECT batch_id FROM analyses WHERE batch_id IS NOT NULL)")
    for table, extra in _GROUP_TABLES:
        conn.execute(f"DELETE FROM {table} WHERE instr(scope, '.') > 0 AND substr(scope, instr(scope, '.') + 1) "
                     f"NOT IN (SELECT batch_id FROM analyses WHERE batch_id IS NOT NULL){extra}")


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


def get_batch_titles(batch_ids=None) -> Dict[str, str]:
    """batch_id → название загрузки. batch_ids не задан → все названия."""
    with _db() as conn:
        if batch_ids is None:
            rows = conn.execute("SELECT batch_id, title FROM batch_titles").fetchall()
        else:
            ids = [b for b in dict.fromkeys(batch_ids) if b]
            rows = []
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                rows += conn.execute("SELECT batch_id, title FROM batch_titles WHERE batch_id IN (%s)"
                                     % ",".join("?" * len(part)), part).fetchall()
    return {r["batch_id"]: r["title"] for r in rows if r["title"]}


def set_batch_title(batch_id: str, title: str) -> None:
    """Задать название загрузки; пустое — убрать."""
    if not batch_id:
        return
    with _db() as conn:
        if title:
            conn.execute("INSERT INTO batch_titles (batch_id, title, updated_at) VALUES (?, ?, ?) "
                         "ON CONFLICT(batch_id) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at",
                         (batch_id, title, datetime.now().isoformat()))
        else:
            conn.execute("DELETE FROM batch_titles WHERE batch_id = ?", (batch_id,))


def get_recent_batch_titles(uploaded_by: int = None, limit: int = 8) -> List[str]:
    """Последние названия загрузок (для подсказки в форме загрузки). uploaded_by задан → только свои."""
    sql = ("SELECT t.title, MAX(a.created_at) AS at FROM batch_titles t JOIN analyses a ON a.batch_id = t.batch_id"
           + (" WHERE a.uploaded_by = ?" if uploaded_by is not None else "")
           + " GROUP BY t.title ORDER BY at DESC LIMIT ?")
    args = ([uploaded_by] if uploaded_by is not None else []) + [limit]
    with _db() as conn:
        return [r["title"] for r in conn.execute(sql, args).fetchall() if r["title"]]


def get_upload_rows(uploaded_by: int = None) -> List[Dict]:
    """Лёгкая выборка для списка /analyses: строка на переписку без тяжёлых JSON-колонок, новые первыми.

    ai_overall — общая оценка ИИ из готового разбора (те же условия, что analyses_filter.ai_overall).
    Те же JOIN, что в get_all_analyses. uploaded_by задан → только загрузки этого пользователя."""
    sql = """
        SELECT a.id, a.operator_id, o.name AS operator_name, COALESCE(a.stage, 2) AS stage, a.batch_id,
               a.uploaded_by, a.created_at, COALESCE(a.interim, 0) AS interim,
               cl.name AS client_name, c.original_filename,
               CASE WHEN a.llm_qualitative_json IS NOT NULL AND json_valid(a.llm_qualitative_json)
                         AND COALESCE(json_extract(a.llm_qualitative_json, '$.md'), '') != ''
                         AND json_type(a.llm_qualitative_json, '$.data.overall') IN ('integer', 'real')
                    THEN json_extract(a.llm_qualitative_json, '$.data.overall') END AS ai_overall
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id"""
    args: list = []
    if uploaded_by is not None:
        sql += " WHERE a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]


def delete_analysis(analysis_id: int) -> bool:
    """Delete an analysis report and its associated chat (to allow re-upload of the same file).
    Only admins should call this.
    """
    with _db() as conn:
        cur = conn.cursor()

        # Get the chat_id before deleting
        cur.execute("SELECT chat_id, batch_id, operator_id FROM analyses WHERE id = ?", (analysis_id,))
        row = cur.fetchone()
        if not row:
            return False

        chat_id = row["chat_id"]
        if (row["batch_id"] or f"solo{analysis_id}") == f"solo{analysis_id}":
            # одиночная переписка — сама себе загрузка solo<id> (analyses_filter.upload_key; у старых строк batch_id
            # пуст, у новых save_analysis ставит 'solo' || id): её вывод ИИ уходит вместе с ней
            cur.execute("DELETE FROM seller_base_notes WHERE operator_id = ? AND batch_id = ?",
                        (row["operator_id"], f"solo{analysis_id}"))

        # Delete analysis first
        cur.execute("DELETE FROM chat_comparisons WHERE lo_id = ? OR hi_id = ?", (analysis_id, analysis_id))
        cur.execute("DELETE FROM outcome_set_items WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM seller_tags WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ?", (analysis_id,))
        cur.execute("DELETE FROM analyses WHERE id = ?", (analysis_id,))
        deleted = cur.rowcount > 0
        detach_ai_feedback(conn, [analysis_id])

        # Delete the chat so the file_hash is removed (allows re-uploading the same PDF)
        if chat_id:
            cur.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        _prune_batch_titles(conn)
    return deleted


def delete_batch(analysis_id: int) -> int:
    """Удалить весь пакет (загрузку): все переписки с тем же batch_id и их чаты.
    Если batch_id пуст — удаляется только эта запись. Возвращает число удалённых.
    """
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT batch_id FROM analyses WHERE id = ?", (analysis_id,))
        row = cur.fetchone()
        if not row:
            return 0
        batch_id = row["batch_id"]
        if batch_id:
            cur.execute("SELECT id, chat_id FROM analyses WHERE batch_id = ?", (batch_id,))
        else:
            cur.execute("SELECT id, chat_id FROM analyses WHERE id = ?", (analysis_id,))
        members = cur.fetchall()
        chat_ids = [m["chat_id"] for m in members if m["chat_id"]]
        ids = [m["id"] for m in members]
        for aid in ids:
            cur.execute("DELETE FROM chat_comparisons WHERE lo_id = ? OR hi_id = ?", (aid, aid))
            cur.execute("DELETE FROM outcome_set_items WHERE analysis_id = ?", (aid,))
            cur.execute("DELETE FROM seller_tags WHERE analysis_id = ?", (aid,))
            cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ?", (aid,))
            cur.execute("DELETE FROM analyses WHERE id = ?", (aid,))
        if batch_id:
            cur.execute("DELETE FROM seller_base_notes WHERE batch_id = ?", (batch_id,))
        detach_ai_feedback(conn, ids)
        for cid in chat_ids:
            cur.execute("DELETE FROM chats WHERE id = ?", (cid,))
        _prune_batch_titles(conn)
    return len(ids)


def delete_operator(operator_id: int) -> bool:
    """Удалить оператора и все связанные данные:
    - analyses
    - chats
    - clients
    - users (логины операторов)
    - llm_group_summaries / llm_group_history / llm_group_qa / llm_conclusions
    - сам оператор
    Только админ может вызывать.
    Возвращает True если оператор существовал и был удалён.
    """
    conn = get_conn()
    cur = conn.cursor()

    try:
        # Проверим существование
        cur.execute("SELECT 1 FROM operators WHERE id = ?", (operator_id,))
        existed = cur.fetchone() is not None

        if not existed:
            conn.commit()
            return False

        # Удаляем в правильном порядке (нет FK, но чтобы избежать сирот)
        cur.execute("DELETE FROM chat_comparisons WHERE lo_id IN (SELECT id FROM analyses WHERE operator_id = ?) "
                    "OR hi_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id, operator_id))
        cur.execute("DELETE FROM outcome_set_items WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_tags WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_tag_overrides WHERE analysis_id IN (SELECT id FROM analyses WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM seller_base_notes WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM analyses WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM chats WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM clients WHERE operator_id = ?", (operator_id,))
        # Наборы удаляемых пользователей остаются без владельца: id пользователя могут выдать заново
        cur.execute("UPDATE outcome_sets SET owner_id = NULL WHERE owner_id IN (SELECT id FROM users WHERE operator_id = ?)", (operator_id,))
        cur.execute("DELETE FROM users WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_group_summaries WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_group_history WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_group_qa WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM llm_conclusions WHERE operator_id = ?", (operator_id,))
        cur.execute("DELETE FROM ai_feedback WHERE operator_id = ?", (operator_id,))
        _prune_batch_titles(conn)
        cur.execute("DELETE FROM operators WHERE id = ?", (operator_id,))

        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# «Не согласен»: споры с выводами ИИ (таблица ai_feedback)
# ---------------------------------------------------------------------------

def add_ai_feedback(analysis_id: int, scope_kind: str, operator_id: int, stage: int, scope: Optional[str],
                    item_type: str, item_hash: str, item_text: str, comment: str, user_id: int) -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO ai_feedback (analysis_id, scope_kind, operator_id, stage, scope, item_type, item_hash, "
            "item_text, comment, user_id, status, hidden, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, ?)",
            (analysis_id, scope_kind, operator_id, stage, scope, item_type, item_hash, item_text, comment, user_id,
             datetime.now().isoformat()),
        )
        fid = cur.lastrowid
    return fid


_FB_SELECT = ("SELECT f.*, u.username AS username, o.name AS operator_name, cl.name AS client_name, "
              "a.uploaded_by AS uploaded_by, a.id AS analysis_exists "
              "FROM ai_feedback f LEFT JOIN users u ON u.id = f.user_id "
              "LEFT JOIN operators o ON o.id = f.operator_id "
              "LEFT JOIN analyses a ON a.id = f.analysis_id "
              "LEFT JOIN chats c ON c.id = a.chat_id LEFT JOIN clients cl ON cl.id = c.client_id ")


# Чьи споры видит не-главный админ: по сводке — его группа (scope), по разбору — его загрузка
_FB_OWNER_SQL = ("((f.scope_kind = 'group' AND (f.scope = ? OR f.scope LIKE ?)) "
                 "OR (f.scope_kind = 'analysis' AND a.uploaded_by = ?))")


def _fb_owner_args(uploaded_by: int) -> list:
    """Аргументы _FB_OWNER_SQL: scope 'u<id>.<загрузка>' (и старый 'u<id>'), uploaded_by."""
    return [f"u{uploaded_by}", f"u{uploaded_by}.%", uploaded_by]


def get_ai_feedback(fid: int) -> Optional[Dict]:
    with _db() as conn:
        row = conn.execute(_FB_SELECT + "WHERE f.id = ?", (fid,)).fetchone()
    return dict(row) if row else None


def list_ai_feedback_for_analyses(analysis_ids: List[int]) -> List[Dict]:
    """Споры по разборам переписок (scope_kind='analysis') для списка id, старые первыми."""
    ids = [int(i) for i in analysis_ids if i]
    if not ids:
        return []
    with _db() as conn:
        rows = conn.execute(
            _FB_SELECT + f"WHERE f.scope_kind = 'analysis' AND f.analysis_id IN ({','.join('?' * len(ids))}) ORDER BY f.id",
            ids,
        ).fetchall()
    return [dict(r) for r in rows]


def list_ai_feedback_for_group(operator_id: int, stage: int, scope: str) -> List[Dict]:
    with _db() as conn:
        rows = conn.execute(
            _FB_SELECT + "WHERE f.scope_kind = 'group' AND f.operator_id = ? AND f.stage = ? AND f.scope = ? ORDER BY f.id",
            (operator_id, int(stage or 2), scope or "all"),
        ).fetchall()
    return [dict(r) for r in rows]


def list_ai_feedback(status: str = None, uploaded_by: int = None, limit: int = 500) -> List[Dict]:
    """Список споров для админки, новые первыми. uploaded_by — только по отчётам этого пользователя."""
    sql, args = _FB_SELECT + "WHERE 1=1", []
    if status:
        sql += " AND f.status = ?"
        args.append(status)
    if uploaded_by is not None:
        sql += " AND " + _FB_OWNER_SQL
        args += _fb_owner_args(uploaded_by)
    sql += " ORDER BY f.id DESC LIMIT ?"
    args.append(limit)
    with _db() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def count_open_ai_feedback(uploaded_by: int = None) -> int:
    with _db() as conn:
        if uploaded_by is None:
            n = conn.execute("SELECT COUNT(*) FROM ai_feedback WHERE status = 'open'").fetchone()[0]
        else:
            n = conn.execute("SELECT COUNT(*) FROM ai_feedback f LEFT JOIN analyses a ON a.id = f.analysis_id "
                             "WHERE f.status = 'open' AND " + _FB_OWNER_SQL,
                             _fb_owner_args(uploaded_by)).fetchone()[0]
    return int(n or 0)


def detach_ai_feedback(conn, analysis_ids: List[int]) -> None:
    """Отчёт удаляют: споры по его разборам — тоже (id отчётов переиспользуются, без AUTOINCREMENT
    чужой разбор унаследовал бы спор). Споры по сводке живут по группе — только отвязываем страницу."""
    ids = [int(i) for i in analysis_ids if i]
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM ai_feedback WHERE scope_kind = 'analysis' AND analysis_id IN ({marks})", ids)
    conn.execute(f"UPDATE ai_feedback SET analysis_id = NULL WHERE scope_kind = 'group' AND analysis_id IN ({marks})", ids)


def resolve_ai_feedback(fid: int, status: Optional[str], hidden: Optional[bool], resolved_by: int,
                        unhide_item: bool = False) -> None:
    """Решение админа по спору. status/hidden=None — не трогаем.

    unhide_item («Вернуть») снимает скрытие со всех споров этого пункта,
    иначе он остался бы скрытым по соседнему принятому спору."""
    with _db() as conn:
        cur = conn.cursor()
        row = cur.execute("SELECT * FROM ai_feedback WHERE id = ?", (fid,)).fetchone()
        if not row:
            return
        now = datetime.now().isoformat()
        if status:
            cur.execute("UPDATE ai_feedback SET status = ?, resolved_by = ?, resolved_at = ? WHERE id = ?",
                        (status, resolved_by, now, fid))
        if hidden is not None:
            cur.execute("UPDATE ai_feedback SET hidden = ? WHERE id = ?", (1 if hidden else 0, fid))
        if unhide_item:
            if row["scope_kind"] == "group":
                cur.execute("UPDATE ai_feedback SET hidden = 0 WHERE scope_kind = 'group' AND operator_id IS ? "
                            "AND stage IS ? AND scope IS ? AND item_hash = ?",
                            (row["operator_id"], row["stage"], row["scope"], row["item_hash"]))
            else:
                cur.execute("UPDATE ai_feedback SET hidden = 0 WHERE scope_kind = 'analysis' AND analysis_id = ? "
                            "AND item_hash = ?", (row["analysis_id"], row["item_hash"]))


if __name__ == "__main__":
    init_db()
    print("Database initialized at", DB_PATH)


def add_group_qa(operator_id: int, stage: int, scope: str, question: str, asked_by: int) -> int:
    """Новый вопрос к ИИ по вердикту группы — сразу в статусе running."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO llm_group_qa (operator_id, stage, scope, question, status, asked_by, created_at, owner) "
            "VALUES (?, ?, ?, ?, 'running', ?, ?, ?)",
            (operator_id, stage, scope, question, asked_by, datetime.now().isoformat(), PROCESS_OWNER),
        )
        qid = cur.lastrowid
    return qid


def save_group_qa_answer(qid: int, answer_md: str = None, error: str = None) -> None:
    with _db() as conn:
        conn.execute(
            "UPDATE llm_group_qa SET answer_md = ?, error = ?, status = ? WHERE id = ?",
            (answer_md, error, "error" if error else "done", qid),
        )


def _qa_mark_dead(conn, rows: List[Dict]) -> List[Dict]:
    """Прерванные вопросы (qa_dead) — сразу в ошибку: в базе и в возвращаемых строках."""
    for r in rows:
        if qa_dead(r):
            conn.execute("UPDATE llm_group_qa SET status = 'error', error = ? WHERE id = ? AND status = 'running'",
                         (QA_INTERRUPTED, r["id"]))
            r.update(status="error", error=QA_INTERRUPTED)
    return rows


def get_group_qa(qid: int) -> Optional[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM llm_group_qa WHERE id = ?", (qid,))
        row = cur.fetchone()
        rows = _qa_mark_dead(conn, [dict(row)] if row else [])
    return rows[0] if rows else None


def list_group_qa(operator_id: int, stage: int, scope: str) -> List[Dict]:
    """История вопросов группы, старые сверху."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT q.*, u.username AS asked_by_name FROM llm_group_qa q LEFT JOIN users u ON u.id = q.asked_by "
            "WHERE q.operator_id = ? AND q.stage = ? AND q.scope = ? ORDER BY q.id",
            (operator_id, stage, scope),
        )
        rows = _qa_mark_dead(conn, [dict(r) for r in cur.fetchall()])
    return rows


def group_qa_running(operator_id: int, stage: int, scope: str) -> bool:
    """Есть ли вопрос группы, на который сейчас отвечают (прерванные не в счёт)."""
    with _db() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, status, owner, created_at FROM llm_group_qa WHERE operator_id = ? AND stage = ? AND scope = ? "
            "AND status = 'running'", (operator_id, stage, scope),
        )
        rows = _qa_mark_dead(conn, [dict(r) for r in cur.fetchall()])
    return any(r["status"] == "running" for r in rows)


def list_scripts(stage: int = None) -> List[Dict]:
    with _db() as conn:
        cur = conn.cursor()
        if stage is None:
            cur.execute("SELECT * FROM scripts ORDER BY stage, id")
        else:
            cur.execute("SELECT * FROM scripts WHERE stage = ? ORDER BY id", (stage,))
        rows = [dict(r) for r in cur.fetchall()]
    return rows


def add_script(stage: int, title: str, text: str) -> int:
    with _db() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO scripts (stage, title, text, created_at) VALUES (?, ?, ?, ?)",
                    (stage, title, text, datetime.now().isoformat()))
        sid = cur.lastrowid
    return sid


def delete_script(script_id: int) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM scripts WHERE id = ?", (script_id,))


# ---------- Учёт расходов на ИИ (llm_usage) ----------

def add_llm_usage(model: str, purpose: str, analysis_id: int = None, operator_id: int = None, stage: int = None,
                  input_tokens: int = 0, output_tokens: int = 0, cache_creation_tokens: int = 0,
                  cache_read_tokens: int = 0, ok: bool = True, run_id: str = None) -> None:
    conn = get_conn()
    try:
        # Учёт не должен тормозить разбор: при занятой БД ждём недолго, дальше — ошибка в лог
        conn.execute("PRAGMA busy_timeout=3000")
        if analysis_id and (operator_id is None or stage is None):
            # Воркер знает только переписку — оператора и этап берём из неё
            row = conn.execute("SELECT operator_id, stage FROM analyses WHERE id = ?", (analysis_id,)).fetchone()
            if row:
                operator_id = operator_id if operator_id is not None else row["operator_id"]
                stage = stage if stage is not None else row["stage"]
        conn.execute(
            "INSERT INTO llm_usage (created_at, model, purpose, analysis_id, operator_id, stage, input_tokens, "
            "output_tokens, cache_creation_tokens, cache_read_tokens, ok, run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), model, purpose, analysis_id, operator_id, stage,
             input_tokens, output_tokens, cache_creation_tokens, cache_read_tokens, 1 if ok else 0, run_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_llm_usage_rows(since: str = None, purpose: str = None, stage: int = None) -> List[Dict]:
    """Строки учёта (с именем оператора) начиная с since (ISO), по желанию — по назначению и этапу."""
    sql = ("SELECT u.*, o.name AS operator_name FROM llm_usage u "
           "LEFT JOIN operators o ON o.id = u.operator_id WHERE 1=1")
    args: list = []
    if since:
        sql += " AND u.created_at >= ?"
        args.append(since)
    if purpose:
        sql += " AND u.purpose = ?"
        args.append(purpose)
    if stage is not None:
        sql += " AND u.stage = ?"
        args.append(int(stage))
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY u.id", args).fetchall()]
    return rows


# Захват элемента массовой перегенерации: одним UPDATE, чтобы не пересечься с кнопкой
# «Пересоздать» или авторазбором из соседнего воркера. Свежий 'running' не трогаем;
# старше stale_minutes — считаем зависшим (разбор с повторами укладывается в ~20 минут).

def claim_llm_running(analysis_id: int, stale_minutes: int = LLM_STALE_MINUTES) -> bool:
    """Атомарно поставить 'running', если разбор сейчас никто не делает. Прошлый разбор сохраняется.
    Чужой 'running' перехватываем, если он старше stale_minutes или его процесс-владелец умер."""
    now = datetime.now()
    stale = (now - timedelta(minutes=stale_minutes)).isoformat()
    sets = f"llm_qualitative_json = json_set({_LLM_JSON_BASE}, '$.status', 'running', '$.error', NULL, " \
           "'$.status_at', ?, '$.owner', ?)"
    conn = get_conn()
    try:
        cur = conn.execute(
            f"UPDATE analyses SET {sets} WHERE id = ? AND ("
            " llm_qualitative_json IS NULL OR json_valid(llm_qualitative_json) = 0"
            " OR COALESCE(json_extract(llm_qualitative_json, '$.status'), '') != 'running'"
            f" OR {_LLM_STATUS_AT} < ?)",
            (now.isoformat(), PROCESS_OWNER, analysis_id, stale),
        )
        if cur.rowcount == 0:
            row = conn.execute("SELECT llm_qualitative_json FROM analyses WHERE id = ?", (analysis_id,)).fetchone()
            raw = row["llm_qualitative_json"] if row else None
            try:
                q = json.loads(raw) if raw else None
            except ValueError:
                q = None
            if isinstance(q, dict) and owner_alive(q.get("owner")) is False:
                # Владелец умер (рестарт сервиса) — перехват, если запись не изменилась с чтения
                cur = conn.execute(f"UPDATE analyses SET {sets} WHERE id = ? AND llm_qualitative_json = ?",
                                   (now.isoformat(), PROCESS_OWNER, analysis_id, raw))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def claim_group_running(operator_id: int, stage: int, scope: str, stale_minutes: int = LLM_STALE_MINUTES) -> bool:
    now = datetime.now()
    stale = (now - timedelta(minutes=stale_minutes)).isoformat()
    key = (operator_id, int(stage or 2), scope or 'all')
    sets = "status = 'running', error = NULL, created_at = ?, owner = ?"
    conn = get_conn()
    try:
        conn.execute("INSERT OR IGNORE INTO llm_group_summaries (operator_id, stage, scope, created_at) "
                     "VALUES (?, ?, ?, ?)", (*key, now.isoformat()))
        cur = conn.execute(
            f"UPDATE llm_group_summaries SET {sets} "
            "WHERE operator_id = ? AND stage = ? AND scope = ? "
            "AND (COALESCE(status, '') != 'running' OR COALESCE(created_at, '') < ?)",
            (now.isoformat(), PROCESS_OWNER, *key, stale),
        )
        if cur.rowcount == 0:
            row = conn.execute("SELECT owner, created_at FROM llm_group_summaries WHERE operator_id = ? "
                               "AND stage = ? AND scope = ? AND status = 'running'", key).fetchone()
            if row and owner_alive(row["owner"]) is False:
                cur = conn.execute(
                    f"UPDATE llm_group_summaries SET {sets} WHERE operator_id = ? AND stage = ? AND scope = ? "
                    "AND status = 'running' AND owner = ? AND COALESCE(created_at, '') = ?",
                    (now.isoformat(), PROCESS_OWNER, *key, row["owner"], row["created_at"] or ""),
                )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


# ── Динамика оператора и поиск по перепискам ─────────────────────────────────

def get_search_groups(uploaded_by: int = None) -> List[Dict]:
    """Лёгкая выборка для /search без raw_data: (оператор, этап, кто загрузил, загрузка) → число переписок.

    Нужна для списка операторов и размера группового отчёта; те же JOIN, что в списках анализов.
    """
    sql = """
        SELECT a.operator_id, o.name AS operator_name, COALESCE(a.stage, 2) AS stage, a.uploaded_by,
               a.batch_id, COUNT(*) AS n
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id"""
    args: list = []
    if uploaded_by is not None:
        sql += " WHERE a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " GROUP BY a.operator_id, o.name, COALESCE(a.stage, 2), a.uploaded_by, a.batch_id", args).fetchall()
    return [dict(r) for r in rows]


def get_search_corpus(uploaded_by: int = None, operator_id: int = None, stage: int = None) -> List[Dict]:
    """Переписки для поиска: анализ + транскрипт. uploaded_by задан → только загрузки этого пользователя."""
    sql = """
        SELECT a.id AS analysis_id, a.operator_id, a.stage, a.uploaded_by, a.batch_id, a.created_at,
               cl.name AS client_name, o.name AS operator_name, c.raw_data
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        WHERE 1=1"""
    args: list = []
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(operator_id)
    if stage is not None:
        sql += " AND COALESCE(a.stage, 2) = ?"
        args.append(int(stage))
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            t = (json.loads(d.pop("raw_data") or "{}") or {}).get("transcript")
        except Exception:
            t = None
        d["transcript"] = t if isinstance(t, str) else ""
        d["stage"] = d.get("stage") or 2
        out.append(d)
    return out


# ---------- Настройки приложения (app_settings) ----------

def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with _db() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: Optional[str]) -> None:
    """Записать настройку; None — удалить."""
    with _db() as conn:
        if value is None:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        else:
            conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def swap_setting(key: str, expected: Optional[str], value: str) -> bool:
    """Записать настройку, только если сейчас там expected (None — записи нет). Проверка и запись — в одной
    транзакции BEGIN IMMEDIATE: из двух воркеров одновременно выиграет один. → удалось ли."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        if (row["value"] if row else None) != expected:
            return False
        conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
    return True


def get_attention_rows(uploaded_by: int = None) -> List[Dict]:
    """Переписки с разбором ИИ для «На что обратить внимание» — без транскриптов и метрик.

    uploaded_by задан → только загрузки этого пользователя (как в списках анализов)."""
    sql = """
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name,
               COALESCE(a.stage, 2) AS stage, a.created_at, a.uploaded_by, a.llm_qualitative_json,
               COALESCE(a.interim, 0) AS interim
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        JOIN operators o ON a.operator_id = o.id
        WHERE a.llm_qualitative_json IS NOT NULL"""
    args: list = []
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]


def list_users_brief() -> List[Dict]:
    """Все пользователи для управления паролями (без хешей)."""
    with _db() as conn:
        rows = conn.execute("""
        SELECT u.id, u.username, u.role, u.operator_id, u.seller_base, u.created_at, o.name AS operator_name
        FROM users u LEFT JOIN operators o ON o.id = u.operator_id
        ORDER BY CASE WHEN u.role = 'admin' THEN 0 ELSE 1 END, u.username COLLATE NOCASE
    """).fetchall()
    return [dict(r) for r in rows]


# ── Сравнение двух переписок ─────────────────────────────────────────────────

COMPARE_INTERRUPTED = "Запуск прервался — попробуйте ещё раз."


def _compare_dead(row: dict) -> bool:
    """Запуск числится running, но его уже никто не выполняет: процесс-владелец умер (рестарт)
    или запуск висит дольше, чем может идти вызов ИИ со всеми повторами."""
    if owner_alive(row.get("owner")) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (row.get("started_at") or "") < stale


def _pair(a_id: int, b_id: int) -> tuple:
    a_id, b_id = int(a_id), int(b_id)
    return (a_id, b_id) if a_id < b_id else (b_id, a_id)


def get_comparison(a_id: int, b_id: int) -> Optional[Dict]:
    """Сравнение пары переписок (порядок не важен) или None. result — разобранный result_json.
    Зависшее «running» (воркер умер при рестарте) отдаётся как ошибка: спиннер не крутится вечно."""
    lo, hi = _pair(a_id, b_id)
    with _db() as conn:
        row = conn.execute("SELECT * FROM chat_comparisons WHERE lo_id = ? AND hi_id = ?", (lo, hi)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["result"] = json.loads(d.get("result_json") or "null")
    except Exception:
        d["result"] = None
    if d.get("status") == "running" and _compare_dead(d):
        d["status"], d["error"] = "error", COMPARE_INTERRUPTED
    return d


def list_comparisons(uploaded_by: Optional[int] = None, limit: int = 200) -> List[Dict]:
    """Сохранённые сравнения для истории, свежие первыми. uploaded_by задан — только пары, где обе
    переписки загружены этим пользователем (то же правило, что у доступа к отчёту).
    Стороны отданы как lo_*/hi_*; a_id и stronger — из готового результата, если он есть."""
    sql = """
        SELECT cc.lo_id, cc.hi_id, COALESCE(cc.stage, 2) AS stage, cc.status, cc.created_at, cc.started_at,
               cc.owner, cc.result_json IS NOT NULL AS has_result,
               CASE WHEN json_valid(cc.result_json) THEN json_extract(cc.result_json, '$.a_id') END AS a_id,
               CASE WHEN json_valid(cc.result_json) THEN json_extract(cc.result_json, '$.stronger') END AS stronger,
               u.username AS by_name,
               cl1.name AS lo_client, o1.name AS lo_operator, cl2.name AS hi_client, o2.name AS hi_operator
        FROM chat_comparisons cc
        JOIN analyses a1 ON a1.id = cc.lo_id
        JOIN chats c1 ON c1.id = a1.chat_id
        JOIN clients cl1 ON cl1.id = c1.client_id
        LEFT JOIN operators o1 ON o1.id = a1.operator_id
        JOIN analyses a2 ON a2.id = cc.hi_id
        JOIN chats c2 ON c2.id = a2.chat_id
        JOIN clients cl2 ON cl2.id = c2.client_id
        LEFT JOIN operators o2 ON o2.id = a2.operator_id
        LEFT JOIN users u ON u.id = cc.created_by"""
    args: list = []
    if uploaded_by is not None:
        sql += " WHERE a1.uploaded_by = ? AND a2.uploaded_by = ?"
        args += [uploaded_by, uploaded_by]
    # Готовый результат датируем его созданием, остальное (идёт, не получилось) — временем запуска
    sql += (" ORDER BY CASE WHEN cc.result_json IS NOT NULL THEN cc.created_at ELSE cc.started_at END DESC, cc.id DESC"
            " LIMIT ?")
    args.append(int(limit))
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    for d in rows:
        if d.get("status") == "running" and _compare_dead(d):
            d["status"] = "error"
    return rows


def claim_comparison(a_id: int, b_id: int, stage: int, user_id: Optional[int]) -> bool:
    """Занять пару под запуск ИИ: True — можно запускать, False — сравнение уже идёт (второй клик,
    соседний воркер). Прошлый результат при этом остаётся в строке."""
    lo, hi = _pair(a_id, b_id)
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")   # проверка и запись — одним куском: два воркера не займут пару оба
        row = conn.execute("SELECT status, started_at, owner FROM chat_comparisons WHERE lo_id = ? AND hi_id = ?",
                           (lo, hi)).fetchone()
        if row and row["status"] == "running" and not _compare_dead(dict(row)):
            return False
        conn.execute(
            "INSERT INTO chat_comparisons (lo_id, hi_id, stage, status, created_by, started_at, owner) "
            "VALUES (?, ?, ?, 'running', ?, ?, ?) "
            "ON CONFLICT (lo_id, hi_id) DO UPDATE SET status = 'running', error = NULL, stage = excluded.stage, "
            "created_by = excluded.created_by, started_at = excluded.started_at, owner = excluded.owner",
            (lo, hi, int(stage or 2), user_id, now, PROCESS_OWNER),
        )
        return True


def save_comparison(a_id: int, b_id: int, result: dict, model: str, src_key: str) -> None:
    lo, hi = _pair(a_id, b_id)
    with _db() as conn:
        conn.execute(
            "UPDATE chat_comparisons SET status = 'done', error = NULL, result_json = ?, model = ?, src_key = ?, "
            "created_at = ? WHERE lo_id = ? AND hi_id = ?",
            (json.dumps(result, ensure_ascii=False), model, src_key, datetime.now().isoformat(), lo, hi),
        )


def fail_comparison(a_id: int, b_id: int, error: str) -> None:
    lo, hi = _pair(a_id, b_id)
    with _db() as conn:
        conn.execute("UPDATE chat_comparisons SET status = 'error', error = ? WHERE lo_id = ? AND hi_id = ?",
                     (error, lo, hi))



# ---------------------------------------------------------------------------
# Исход переписки продажника (services/outcomes.py)
# ---------------------------------------------------------------------------

# Сохранён ли текст переписки (c — chats): raw_data.transcript — непустая строка.
# CASE, а не AND: в колонке SELECT SQLite вычисляет все части AND, и битый raw_data уронил бы запрос.
HAS_TEXT_SQL = """CASE WHEN c.raw_data IS NOT NULL AND json_valid(c.raw_data)
                    THEN json_type(c.raw_data, '$.transcript') = 'text'
                         AND length(trim(json_extract(c.raw_data, '$.transcript'), ' ' || char(9, 10, 13))) > 0
                    ELSE 0 END"""


def text_stamp(row: dict) -> str:
    """Отметка текста переписки: исход, определённый по другой отметке, устарел."""
    return str(row.get("text_updated_at") or row.get("created_at") or "")


def outcome_has_text(row: dict) -> bool:
    """Сохранён ли текст (has_text из HAS_TEXT_SQL). Нет поля — считаем, что есть: без сообщений ИИ не зовётся."""
    return bool(row.get("has_text", 1))


def outcome_dead(row: dict) -> bool:
    """'running' исхода, который никто не выполняет: процесс-владелец умер или запуск слишком старый."""
    if owner_alive(row.get("outcome_owner")) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (row.get("outcome_started_at") or "") < stale


def outcome_no_messages(row: dict) -> bool:
    """ИИ уже ответил «в тексте нет сообщений» по ЭТОМУ тексту: определять нечего, пока текст не обновят."""
    return (row.get("outcome_status") == "error" and row.get("outcome_error") == errors.OUTCOME_NO_TEXT
            and (row.get("outcome_started_at") or "") >= text_stamp(row))


def outcome_needed(row: dict) -> bool:
    """Нужно ли (платно) определять исход — ЕДИНСТВЕННОЕ место этого правила: им пользуются
    outcomes.needs_ai (списки, очередь «для всех») и claim_outcome_running(only_if_needed=True) внутри захвата.
    row — поля строки analyses (как у get_outcome_rows) и has_text.
    Не нужно: есть ручная отметка; нет текста; уже определяется живым захватом; есть исход ИИ по текущей
    отметке текста; ИИ уже ответил «в тексте нет сообщений» по этому же тексту (после новой загрузки — снова нужно)."""
    if row.get("outcome_user") or not outcome_has_text(row):
        return False
    if row.get("outcome_status") == "running" and not outcome_dead(row):
        return False
    try:
        ai = json.loads(row["outcome_ai"]) if row.get("outcome_ai") else None
    except (TypeError, ValueError):
        ai = None
    if isinstance(ai, dict) and ai.get("outcome") and ai.get("src") == text_stamp(row):
        return False
    return not outcome_no_messages(row)


OUTCOME_BACKFILL_KIND = "bf"   # префикс метки захватов очереди «Определить для всех»


def claim_outcome_running(analysis_id: int, only_if_needed: bool = False, kind: str = "") -> Optional[str]:
    """Занять определение исхода. → метка захвата (token) для touch/save/fail/release,
    или None: уже определяется (соседний воркер, повторный клик), переписки нет, или — при only_if_needed —
    исход определять не нужно (outcome_needed: соседний проход уже определил, есть ручная отметка…).
    Проверка и захват — в одной транзакции BEGIN IMMEDIATE: два прохода не оплатят одну переписку дважды.
    Перехват мёртвого захвата меняет метку — у прежнего владельца touch вернёт None.
    kind — префикс метки (OUTCOME_BACKFILL_KIND: по нему видно, что идёт очередь «для всех»)."""
    now = datetime.now().isoformat()
    token = f"{kind + ':' if kind else ''}{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(f"""
            SELECT a.created_at, a.text_updated_at, a.outcome_ai, a.outcome_user, a.outcome_status,
                   a.outcome_owner, a.outcome_started_at, a.outcome_error, {HAS_TEXT_SQL} AS has_text
            FROM analyses a LEFT JOIN chats c ON a.chat_id = c.id
            WHERE a.id = ?""", (int(analysis_id),)).fetchone()
        if not row:
            return None
        d = dict(row)
        if d.get("outcome_status") == "running" and not outcome_dead(d):
            return None
        if only_if_needed and not outcome_needed(d):
            return None
        conn.execute("UPDATE analyses SET outcome_status = 'running', outcome_error = NULL, outcome_owner = ?, "
                     "outcome_started_at = ?, outcome_claim = ? WHERE id = ?",
                     (PROCESS_OWNER, now, token, int(analysis_id)))
        return token


def touch_outcome_running(analysis_id: int, token: str, skip_if_user: bool = True) -> Optional[str]:
    """Начало работы по захвату (прямо перед чтением текста и вызовом ИИ). → отметка текста, по которой
    определяем, или None: захват уже не наш (перехвачен, снят) или появилась ручная отметка (тогда захват
    снимаем; skip_if_user=False — «Определить заново»: ручная отметка вызову не мешает).
    Время захвата обновляется (пульс): хвост пакетной очереди не «устаревает» и не перехватывается соседом."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT created_at, text_updated_at, outcome_user, outcome_status, outcome_claim "
                           "FROM analyses WHERE id = ?", (int(analysis_id),)).fetchone()
        if not row or row["outcome_status"] != "running" or not token or row["outcome_claim"] != token:
            return None
        if skip_if_user and row["outcome_user"] is not None:     # человек уже отметил исход, пока переписка ждала в очереди
            conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_owner = NULL, outcome_claim = NULL "
                         "WHERE id = ?", (int(analysis_id),))
            return None
        conn.execute("UPDATE analyses SET outcome_started_at = ? WHERE id = ?",
                     (datetime.now().isoformat(), int(analysis_id)))
        return text_stamp(dict(row))


def save_outcome_ai(analysis_id: int, data: dict, token: Optional[str] = None) -> None:
    """Результат ИИ пишется всегда (он оплачен); статус снимается, только если захват наш (или token не дан)."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_ai = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False), int(analysis_id)))
        conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_error = NULL, outcome_owner = NULL, "
                     "outcome_claim = NULL WHERE id = ? AND (? IS NULL OR outcome_claim = ?)",
                     (int(analysis_id), token, token))


def fail_outcome(analysis_id: int, error: str, token: Optional[str] = None) -> None:
    """Ошибка определения. С token — только если захват ещё наш (иначе затёрли бы чужой идущий захват)."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_status = 'error', outcome_error = ?, outcome_owner = NULL, "
                     "outcome_claim = NULL WHERE id = ? AND (? IS NULL OR outcome_claim = ?)",
                     (error, int(analysis_id), token, token))


def release_outcome(analysis_id: int, token: str) -> None:
    """Снять свой захват без результата (задача не стартовала): переписка снова «не определяли»."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_status = NULL, outcome_error = NULL, outcome_owner = NULL, "
                     "outcome_claim = NULL WHERE id = ? AND outcome_status = 'running' AND outcome_claim = ?",
                     (int(analysis_id), token))


def outcome_running_live(kind: str = OUTCOME_BACKFILL_KIND) -> bool:
    """Идёт ли где-то (в любом воркере) определение исхода вида kind (по умолчанию — очередь «для всех»):
    живой 'running' с меткой этого вида за последние LLM_STALE_MINUTES."""
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    with _db() as conn:
        rows = conn.execute("SELECT outcome_owner, outcome_started_at FROM analyses "
                            "WHERE outcome_status = 'running' AND outcome_claim LIKE ? AND outcome_started_at >= ?",
                            (f"{kind}:%", stale)).fetchall()
    return any(not outcome_dead(dict(r)) for r in rows)


def set_outcome_user(analysis_id: int, data: Optional[dict], user_id: Optional[int]) -> None:
    """Ручная отметка исхода — главнее ИИ; None — вернуть «как определил ИИ»."""
    with _db() as conn:
        conn.execute("UPDATE analyses SET outcome_user = ?, outcome_user_by = ?, outcome_user_at = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False) if data else None, user_id if data else None,
                      datetime.now().isoformat() if data else None, int(analysis_id)))


def get_outcome_rows(analysis_ids: Optional[List[int]] = None, uploaded_by: Optional[int] = None,
                     operator_id: Optional[int] = None, since: Optional[str] = None) -> List[Dict]:
    """Переписки ПРОДАЖНИКА с полями исхода — для базы причин и наборов; без тяжёлых колонок.
    has_text — сохранён ли текст. Новые первыми."""
    sql = f"""
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.created_at,
               a.text_updated_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim, COALESCE(a.stage, 2) AS stage,
               a.outcome_ai, a.outcome_user, a.outcome_user_by, a.outcome_user_at, a.outcome_status,
               a.outcome_owner, a.outcome_started_at, a.outcome_error,
               {HAS_TEXT_SQL} AS has_text
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE COALESCE(a.stage, 2) = 2"""
    args: list = []
    if analysis_ids is not None:
        ids = [int(i) for i in analysis_ids]
        if not ids:
            return []
        sql += f" AND a.id IN ({','.join('?' * len(ids))})"
        args += ids
    if uploaded_by is not None:
        sql += " AND a.uploaded_by = ?"
        args.append(uploaded_by)
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(operator_id)
    if since:
        sql += " AND a.created_at >= ?"
        args.append(since)
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at DESC, a.id DESC", args).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Наборы переписок (services/outcome_sets.py)
# ---------------------------------------------------------------------------

SET_MAX = 20


def create_set(title: str, owner_id: Optional[int]) -> int:
    now = datetime.now().isoformat()
    with _db() as conn:
        row = conn.execute("SELECT username FROM users WHERE id = ?", (owner_id,)).fetchone() if owner_id is not None else None
        cur = conn.execute("INSERT INTO outcome_sets (title, owner_id, owner_name, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                           (title, owner_id, row[0] if row else None, now, now))
        return cur.lastrowid


def get_set(set_id: int) -> Optional[Dict]:
    if not 0 < int(set_id) < 2 ** 63:   # за пределами целого SQLite — такого набора нет
        return None
    with _db() as conn:
        row = conn.execute("SELECT s.* FROM outcome_sets s WHERE s.id = ?", (int(set_id),)).fetchone()
    return dict(row) if row else None


def list_sets(owner_id: Optional[int]) -> List[Dict]:
    """Наборы для списка, свежие первыми. owner_id=None — все (главный админ).
    n — число переписок; last_at — время последнего готового разбора."""
    sql = """
        SELECT s.id, s.title, s.owner_id, s.created_at, s.updated_at, COALESCE(u.username, s.owner_name) AS owner_name,
               (SELECT COUNT(*) FROM outcome_set_items i WHERE i.set_id = s.id) AS n,
               (SELECT r.created_at FROM outcome_set_reports r WHERE r.set_id = s.id AND r.status = 'done'
                ORDER BY r.id DESC LIMIT 1) AS last_at
        FROM outcome_sets s LEFT JOIN users u ON u.id = s.owner_id"""
    args: list = []
    if owner_id is not None:
        sql += " WHERE s.owner_id = ?"
        args.append(owner_id)
    with _db() as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY s.updated_at DESC, s.id DESC", args).fetchall()]


def _touch_set(conn, set_id: int) -> None:
    conn.execute("UPDATE outcome_sets SET updated_at = ? WHERE id = ?", (datetime.now().isoformat(), int(set_id)))


def rename_set(set_id: int, title: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE outcome_sets SET title = ? WHERE id = ?", (title, int(set_id)))
        _touch_set(conn, set_id)


def delete_set(set_id: int) -> None:
    with _db() as conn:
        for t in ("outcome_set_items", "outcome_set_reports"):
            conn.execute(f"DELETE FROM {t} WHERE set_id = ?", (int(set_id),))
        conn.execute("DELETE FROM outcome_sets WHERE id = ?", (int(set_id),))


def set_item_ids(set_id: int) -> List[int]:
    with _db() as conn:
        return [r[0] for r in conn.execute("SELECT analysis_id FROM outcome_set_items WHERE set_id = ? "
                                           "ORDER BY added_at, analysis_id", (int(set_id),)).fetchall()]


def add_set_items(set_id: int, analysis_ids: List[int]) -> int:
    """Добавить переписки, пока в наборе меньше SET_MAX; уже входящие пропускаются. → сколько добавлено."""
    now = datetime.now().isoformat()
    added = 0
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        have = {r[0] for r in conn.execute("SELECT analysis_id FROM outcome_set_items WHERE set_id = ?", (int(set_id),))}
        for aid in analysis_ids:
            if len(have) >= SET_MAX:
                break
            if int(aid) in have:
                continue
            cur = conn.execute("INSERT INTO outcome_set_items (set_id, analysis_id, added_at) "
                               "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM analyses WHERE id = ? AND COALESCE(stage, 2) = 2)",
                               (int(set_id), int(aid), now, int(aid)))
            if cur.rowcount:
                have.add(int(aid))
                added += 1
        if added:
            _touch_set(conn, set_id)
    return added


def remove_set_item(set_id: int, analysis_id: int) -> None:
    with _db() as conn:
        cur = conn.execute("DELETE FROM outcome_set_items WHERE set_id = ? AND analysis_id = ?", (int(set_id), int(analysis_id)))
        if cur.rowcount:
            _touch_set(conn, set_id)


def set_items_by_set(set_ids: List[int]) -> Dict[int, List[int]]:
    """Составы нескольких наборов одним запросом: {set_id: [analysis_id…]} в порядке добавления."""
    ids = [int(i) for i in set_ids]
    out: Dict[int, List[int]] = {i: [] for i in ids}
    if not ids:
        return out
    with _db() as conn:
        for sid, aid in conn.execute(f"SELECT set_id, analysis_id FROM outcome_set_items WHERE set_id IN ({','.join('?' * len(ids))}) "
                                     "ORDER BY added_at, analysis_id", ids):
            out[sid].append(aid)
    return out


# ── Разборы набора ───────────────────────────────────────────────────────────

SET_REPORT_INTERRUPTED = "Разбор набора прервался — попробуйте ещё раз."


def _set_report_dead(row: dict) -> bool:
    return _compare_dead(row)    # то же правило: владелец умер или старше LLM_STALE_MINUTES


def get_set_reports(set_id: int, limit: int = 30, all_done: bool = True) -> List[Dict]:
    """Разборы набора, новые первыми: последние limit попыток любого статуса и (all_done) ВСЕ готовые —
    история не теряется за серией неудачных попыток. result — разобранный result_json; зависший running → error."""
    sql = ("SELECT r.*, u.username AS by_name FROM outcome_set_reports r LEFT JOIN users u ON u.id = r.started_by "
           "WHERE r.set_id = ? AND (r.id IN (SELECT id FROM outcome_set_reports WHERE set_id = ? ORDER BY id DESC LIMIT ?)")
    sql += " OR r.status = 'done')" if all_done else ")"
    with _db() as conn:
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY r.id DESC",
                                              (int(set_id), int(set_id), int(limit))).fetchall()]
    for d in rows:
        try:
            d["result"] = json.loads(d.get("result_json") or "null")
        except ValueError:
            d["result"] = None
        if d.get("status") == "running" and _set_report_dead(d):
            d["status"], d["error"] = "error", SET_REPORT_INTERRUPTED
    return rows


def claim_set_report(set_id: int, user_id: Optional[int]) -> Optional[int]:
    """Начать разбор набора: id новой строки или None — разбор уже идёт (второй клик, соседний воркер).
    Мёртвый running (владелец умер / завис) перехватывается: старая строка помечается прерванной."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")   # проверка и запись одним куском: два воркера не займут набор оба
        running = [dict(r) for r in conn.execute(
            "SELECT id, started_at, owner FROM outcome_set_reports WHERE set_id = ? AND status = 'running'",
            (int(set_id),)).fetchall()]
        if any(not _set_report_dead(r) for r in running):
            return None
        for r in running:
            conn.execute("UPDATE outcome_set_reports SET status = 'error', error = ?, created_at = ? "
                         "WHERE id = ? AND status = 'running'", (SET_REPORT_INTERRUPTED, now, r["id"]))
        cur = conn.execute("INSERT INTO outcome_set_reports (set_id, status, owner, started_by, started_at) "
                           "VALUES (?, 'running', ?, ?, ?)", (int(set_id), PROCESS_OWNER, user_id, now))
        return cur.lastrowid


def save_set_report(report_id: int, result: dict, model: str, src_key: str) -> bool:
    """Записать готовый разбор в строку report_id. Только пока она running и принадлежит этому процессу:
    удалённый набор (строки нет) или перехваченный запуск не затираем. → записано ли."""
    with _db() as conn:
        cur = conn.execute(
            "UPDATE outcome_set_reports SET status = 'done', result_json = ?, model = ?, src_key = ?, "
            "created_at = ?, error = NULL WHERE id = ? AND status = 'running' AND (owner IS NULL OR owner = ?)",
            (json.dumps(result, ensure_ascii=False), model, src_key, datetime.now().isoformat(),
             int(report_id), PROCESS_OWNER))
        return cur.rowcount > 0


def fail_set_report(report_id: int, error: str) -> bool:
    """Пометить разбор report_id ошибкой (на тех же условиях, что save_set_report). → записано ли."""
    with _db() as conn:
        cur = conn.execute(
            "UPDATE outcome_set_reports SET status = 'error', error = ?, created_at = ? "
            "WHERE id = ? AND status = 'running' AND (owner IS NULL OR owner = ?)",
            (error, datetime.now().isoformat(), int(report_id), PROCESS_OWNER))
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# База продажника (services/seller_tags.py, seller_notes.py)
# ---------------------------------------------------------------------------

def _seller_dead(owner: Optional[str], pulse_at: Optional[str]) -> bool:
    """'running', который никто не ведёт: процесс-владелец умер или пульса нет дольше LLM_STALE_MINUTES."""
    if owner_alive(owner) is False:
        return True
    stale = (datetime.now() - timedelta(minutes=LLM_STALE_MINUTES)).isoformat()
    return (pulse_at or "") < stale


def claim_seller_tag(analysis_id: int) -> Optional[str]:
    """Занять разметку переписки → метка захвата или None (уже идёт живая разметка).
    Мёртвый захват перехватывается с новой меткой: у прежнего владельца touch вернёт None."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM seller_tags WHERE analysis_id = ?",
                           (int(analysis_id),)).fetchone()
        if row and row["status"] in ("running", "queued") and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        conn.execute("""INSERT INTO seller_tags (analysis_id, status, owner, claim, pulse_at, started_at, error, tries)
                        VALUES (?, 'queued', ?, ?, ?, ?, NULL, 0)
                        ON CONFLICT(analysis_id) DO UPDATE SET status = 'queued', owner = excluded.owner,
                          claim = excluded.claim, pulse_at = excluded.pulse_at, started_at = excluded.started_at,
                          error = NULL, tries = 0""",
                     (int(analysis_id), PROCESS_OWNER, token, now, now))
        return token


def touch_seller_tag(analysis_id: int, token: str) -> Optional[str]:
    """Пульс и переход queued → running. → отметка текста (text_stamp) или None: захват не наш."""
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT t.status, t.claim, a.created_at, a.text_updated_at FROM seller_tags t "
                           "JOIN analyses a ON a.id = t.analysis_id WHERE t.analysis_id = ?",
                           (int(analysis_id),)).fetchone()
        if not row or row["status"] not in ("queued", "running") or not token or row["claim"] != token:
            return None
        conn.execute("UPDATE seller_tags SET status = 'running', pulse_at = ?, tries = tries + 1 WHERE analysis_id = ?",
                     (datetime.now().isoformat(), int(analysis_id)))
        return text_stamp(dict(row))


def pulse_seller_tag(analysis_id: int, token: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET pulse_at = ? WHERE analysis_id = ? AND claim = ?",
                     (datetime.now().isoformat(), int(analysis_id), token))


def save_seller_tag(analysis_id: int, token: Optional[str], data: dict) -> None:
    """Результат разметки (оплачен — пишем всегда). data: src, result, raw, phases, model.
    Статус снимается, только если захват наш (или token не дан)."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute("""INSERT INTO seller_tags (analysis_id, status, src, phases_json, result_json, raw_json, model,
                          error, finished_at) VALUES (?, 'done', ?, ?, ?, ?, ?, NULL, ?)
                        ON CONFLICT(analysis_id) DO UPDATE SET src = excluded.src, phases_json = excluded.phases_json,
                          result_json = excluded.result_json, raw_json = excluded.raw_json, model = excluded.model,
                          finished_at = excluded.finished_at""",
                     (int(analysis_id), data.get("src"), json.dumps(data.get("phases"), ensure_ascii=False),
                      json.dumps(data.get("result"), ensure_ascii=False), json.dumps(data.get("raw"), ensure_ascii=False),
                      data.get("model"), now))
        conn.execute("UPDATE seller_tags SET status = 'done', error = NULL, owner = NULL, claim = NULL "
                     "WHERE analysis_id = ? AND (? IS NULL OR claim = ?)", (int(analysis_id), token, token))


def fail_seller_tag(analysis_id: int, error: str, token: Optional[str]) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET status = 'error', error = ?, owner = NULL, claim = NULL, finished_at = ? "
                     "WHERE analysis_id = ? AND (? IS NULL OR claim = ?)",
                     (error, datetime.now().isoformat(), int(analysis_id), token, token))


def release_seller_tag(analysis_id: int, token: str) -> None:
    """Снять свой захват без результата (задача не стартовала, лимит): прежний результат, если был, остаётся."""
    with _db() as conn:
        conn.execute("UPDATE seller_tags SET status = CASE WHEN result_json IS NULL THEN NULL ELSE 'done' END, "
                     "owner = NULL, claim = NULL WHERE analysis_id = ? AND claim = ?", (int(analysis_id), token))


def get_seller_tags(analysis_ids: List[int]) -> Dict[int, Dict]:
    ids = [int(i) for i in analysis_ids]
    if not ids:
        return {}
    with _db() as conn:
        rows = conn.execute(f"SELECT * FROM seller_tags WHERE analysis_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        d["dead"] = d.get("status") in ("queued", "running") and _seller_dead(d.get("owner"), d.get("pulse_at"))
        out[d["analysis_id"]] = d
    return out


def set_seller_override(analysis_id: int, code: str, state: Optional[str], user_id: Optional[int]) -> None:
    """Ручная отметка пункта (yes|no|na) — главнее ИИ и кода; None — снять."""
    with _db() as conn:
        if state is None:
            conn.execute("DELETE FROM seller_tag_overrides WHERE analysis_id = ? AND code = ?", (int(analysis_id), code))
        else:
            conn.execute("""INSERT INTO seller_tag_overrides (analysis_id, code, state, user_id, at) VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(analysis_id, code) DO UPDATE SET state = excluded.state,
                              user_id = excluded.user_id, at = excluded.at""",
                         (int(analysis_id), code, state, user_id, datetime.now().isoformat()))


def get_seller_overrides(analysis_ids: List[int]) -> Dict[int, Dict[str, str]]:
    ids = [int(i) for i in analysis_ids]
    if not ids:
        return {}
    with _db() as conn:
        rows = conn.execute(f"SELECT analysis_id, code, state FROM seller_tag_overrides "
                            f"WHERE analysis_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    out: Dict[int, Dict[str, str]] = {}
    for r in rows:
        out.setdefault(r["analysis_id"], {})[r["code"]] = r["state"]
    return out


def claim_seller_note(operator_id: int, batch_id: str, only_if_absent: bool = False) -> Optional[str]:
    """Занять запись вывода по загрузке → метка или None.
    None: пишется живым процессом; при only_if_absent — ещё и когда вывод уже есть (done / error).
    Мёртвая запись running (рестарт во время записи) считается отсутствующей и захватывается заново.
    Проверка и захват — в одной транзакции BEGIN IMMEDIATE: два процесса не напишут вывод дважды."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM seller_base_notes WHERE operator_id = ? AND batch_id = ?",
                           (int(operator_id), batch_id)).fetchone()
        if row and row["status"] == "running" and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        if row and only_if_absent and row["status"] in ("done", "error"):
            return None
        conn.execute("""INSERT INTO seller_base_notes (operator_id, batch_id, status, owner, claim, pulse_at, error)
                        VALUES (?, ?, 'running', ?, ?, ?, NULL)
                        ON CONFLICT(operator_id, batch_id) DO UPDATE SET status = 'running', owner = excluded.owner,
                          claim = excluded.claim, pulse_at = excluded.pulse_at, error = NULL""",
                     (int(operator_id), batch_id, PROCESS_OWNER, token, now))
        return token


def save_seller_note(operator_id: int, batch_id: str, token: str, src: str, prev_batch_id: Optional[str],
                     result: dict, model: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_base_notes SET status = 'done', src = ?, prev_batch_id = ?, result_json = ?, model = ?, "
                     "error = NULL, owner = NULL, claim = NULL, created_at = ? "
                     "WHERE operator_id = ? AND batch_id = ? AND claim = ?",
                     (src, prev_batch_id, json.dumps(result, ensure_ascii=False), model, datetime.now().isoformat(),
                      int(operator_id), batch_id, token))


def fail_seller_note(operator_id: int, batch_id: str, token: str, error: str) -> None:
    with _db() as conn:
        conn.execute("UPDATE seller_base_notes SET status = 'error', error = ?, owner = NULL, claim = NULL "
                     "WHERE operator_id = ? AND batch_id = ? AND claim = ?", (error, int(operator_id), batch_id, token))


def get_seller_notes(operator_id: int) -> Dict[str, Dict]:
    with _db() as conn:
        rows = conn.execute("SELECT * FROM seller_base_notes WHERE operator_id = ?", (int(operator_id),)).fetchall()
    out = {}
    for r in rows:
        d = dict(r)
        d["dead"] = d.get("status") == "running" and _seller_dead(d.get("owner"), d.get("pulse_at"))
        out[d["batch_id"]] = d
    return out


def claim_team_note(key: str = "team") -> Optional[str]:
    """Занять запись вывода по команде → метка или None (пишется живым процессом). Как claim_seller_note:
    проверка и захват — в одной транзакции, мёртвая запись running захватывается заново."""
    now = datetime.now().isoformat()
    token = f"{now}:{uuid.uuid4().hex[:8]}"
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status, owner, pulse_at FROM team_notes WHERE key = ?", (key,)).fetchone()
        if row and row["status"] == "running" and not _seller_dead(row["owner"], row["pulse_at"]):
            return None
        conn.execute("""INSERT INTO team_notes (key, status, owner, claim, pulse_at, error) VALUES (?, 'running', ?, ?, ?, NULL)
                        ON CONFLICT(key) DO UPDATE SET status = 'running', owner = excluded.owner, claim = excluded.claim,
                          pulse_at = excluded.pulse_at, error = NULL""", (key, PROCESS_OWNER, token, now))
        return token


def save_team_note(token: str, src: str, result: dict, model: str, key: str = "team") -> None:
    with _db() as conn:
        conn.execute("UPDATE team_notes SET status = 'done', src = ?, result_json = ?, model = ?, error = NULL, owner = NULL, "
                     "claim = NULL, created_at = ? WHERE key = ? AND claim = ?",
                     (src, json.dumps(result, ensure_ascii=False), model, datetime.now().isoformat(), key, token))


def fail_team_note(token: str, error: str, key: str = "team") -> None:
    """Ошибка не затирает прошлый готовый вывод: он остаётся (result_json), рядом — текст ошибки."""
    with _db() as conn:
        conn.execute("UPDATE team_notes SET status = 'error', error = ?, owner = NULL, claim = NULL WHERE key = ? AND claim = ?",
                     (error, key, token))


def get_team_note(key: str = "team") -> Optional[Dict]:
    with _db() as conn:
        row = conn.execute("SELECT * FROM team_notes WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["dead"] = d.get("status") == "running" and _seller_dead(d.get("owner"), d.get("pulse_at"))
    return d


def set_user_seller_base(user_id: int, on: bool) -> None:
    with _db() as conn:
        conn.execute("UPDATE users SET seller_base = ? WHERE id = ?", (1 if on else 0, int(user_id)))


def get_seller_rows(operator_id: Optional[int] = None) -> List[Dict]:
    """Переписки продажников (этап 2) с полями для базы: разбор ИИ, метрики, исход, текст есть ли."""
    sql = f"""
        SELECT a.id, a.operator_id, o.name AS operator_name, cl.name AS client_name, a.batch_id, a.created_at,
               a.text_updated_at, a.uploaded_by, COALESCE(a.interim, 0) AS interim, a.llm_qualitative_json,
               a.full_analysis_json, a.outcome_ai, a.outcome_user, a.outcome_status, a.outcome_owner,
               a.outcome_started_at, a.outcome_error, {HAS_TEXT_SQL} AS has_text
        FROM analyses a
        JOIN chats c ON a.chat_id = c.id
        JOIN clients cl ON c.client_id = cl.id
        LEFT JOIN operators o ON a.operator_id = o.id
        WHERE COALESCE(a.stage, 2) = 2"""
    args: list = []
    if operator_id is not None:
        sql += " AND a.operator_id = ?"
        args.append(int(operator_id))
    with _db() as conn:
        rows = conn.execute(sql + " ORDER BY a.created_at, a.id", args).fetchall()
    return [dict(r) for r in rows]
