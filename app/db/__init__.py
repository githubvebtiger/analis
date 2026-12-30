"""База данных Analis (SQLite).

Весь остальной код берёт функции отсюда: from app.db import get_analysis_by_id. По файлам они разложены так:
- connection.py — Соединение с базой. Путь к файлу — app.db.DB_PATH (один на всё приложение)
- procs.py — Кто поставил статус «в работе» и жив ли этот процесс
- schema.py — Таблицы базы и их обновление при старте приложения (init_db)
- users.py — Пользователи сайта и их пароли
- operators.py — Операторы: список, создание, общая статистика, удаление со всеми данными
- chats.py — Переписки: сохранение, тексты, повторы файлов, поиск по тексту
- analyses.py — Разборы переписок: сохранение, отметка «ещё идёт», выборки для страниц, удаление
- uploads.py — Загрузки (пакеты переписок): списки и названия
- llm_state.py — Разбор переписки ИИ: результат и состояние фоновой работы
- groups.py — Сводки ИИ по загрузке и их история, вопросы к ИИ по вердикту
- stale.py — При старте приложения: снять статус «в работе» у задач, чей процесс умер
- feedback.py — «Не согласен»: споры с выводами ИИ (таблица ai_feedback)
- settings.py — Настройки приложения, тексты скриптов, учёт расходов на ИИ
- comparisons.py — Сравнение двух переписок через ИИ
- outcomes.py — Исход переписки продажника (services/outcomes.py)
- outcome_sets.py — Наборы переписок и их разборы (services/outcome_sets.py)
- sellers.py — База продажника: разметка, ручные правки, выводы ИИ по продажнику и команде (services/seller_*.py, team_notes.py)
- live_state.py — Память живого разбора: фаза, профиль и предложенные ходы по чату расширения (services/live_assist.py)

Внутри пакета файлы берут функции друг у друга напрямую (from app.db.chats import ...). Поэтому, чтобы подменить
функцию в тесте для другого файла пакета, менять её надо в том файле, который её вызывает
(app.db.sellers.owner_alive), а не здесь и не там, где она написана.
"""
import os
from pathlib import Path

from app.config import BASE_DIR

# Единственное место, где хранится путь: соединения читают его отсюда при каждом открытии.
# Fallback привязан к каталогу проекта (BASE_DIR), а не к каталогу запуска: systemd и другой shell
# пишут в ту же базу, данные не расползаются по разным файлам.
_env_db = os.environ.get("ANALIS_DB_PATH", "").strip()
DB_PATH = Path(_env_db) if _env_db else BASE_DIR / "data" / "analis.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

from app.db.connection import (  # noqa: E402,F401
    get_conn, _db,
)
from app.db.procs import (  # noqa: E402,F401
    _BOOT_ID, PROCESS_OWNER, owner_alive,
)
from app.db.llm_state import (  # noqa: E402,F401
    save_llm_qualitative, LLM_STALE_MINUTES, STARTUP_STALE_MINUTES, LLM_INTERRUPTED,
    llm_has_result, llm_status_at, llm_running_stale, save_llm_status, release_llm_running,
    touch_llm_running, get_llm_qualitative, claim_llm_running,
)
from app.db.groups import (  # noqa: E402,F401
    GROUP_INTERRUPTED, QA_INTERRUPTED, QA_STALE_MINUTES, qa_dead, save_group_summary, get_group_history,
    save_group_status, touch_group_running, get_group_summary, get_group_summaries_for_operator,
    add_group_qa, save_group_qa_answer, get_group_qa, list_group_qa, group_qa_running,
    claim_group_running,
)
from app.db.schema import (  # noqa: E402,F401
    _migrate_autoincrement, init_db,
    _migrate_group_scopes,
)
from app.db.users import (  # noqa: E402,F401
    verify_password, create_user, update_user_password, rehash_user_password, count_users, get_user_by_username,
    get_user_by_id, list_users_brief, set_user_seller_base,
)
from app.db.uploads import (  # noqa: E402,F401
    get_operator_uploads, get_upload_chances, get_batch_titles, set_batch_title,
    get_recent_batch_titles, get_upload_rows, get_batch_curated, set_batch_curated, count_operator_batches,
)
from app.db.operators import (  # noqa: E402,F401
    get_all_operators, get_operator_by_id, get_operator_by_name, ensure_operator, get_operator_overall_stats,
    get_overall_stats_all, delete_operator,
)
from app.db.chats import (  # noqa: E402,F401
    save_chat, get_chat_transcript, get_transcript_ids, get_transcript_lengths, get_transcripts, get_reply_rows,
    chat_exists_for_operator, chats_by_hash, update_chat_transcript, hash_exists_for_uploader, get_client_names,
    get_search_groups, get_search_corpus, HAS_TEXT_SQL, text_stamp, recent_transcript_chats,
)
from app.db.feedback import (  # noqa: E402,F401
    add_ai_feedback, get_ai_feedback, list_ai_feedback_for_analyses,
    list_ai_feedback_for_group, list_ai_feedback, count_open_ai_feedback, detach_ai_feedback,
    resolve_ai_feedback,
)
from app.db.analyses import (  # noqa: E402,F401
    save_analysis, INTERIM_CHANGED_SRC, interim_changed, set_interim, set_batch_stage, get_all_analyses, get_regen_rows,
    get_refresh_rows, get_analysis_by_id, get_analyses_for_operator, get_analyses_for_batch,
    get_analyses_for_uploader, delete_analysis, delete_batch, get_attention_rows, get_transcript_rows,
)
from app.db.agent_links import (  # noqa: E402,F401
    add_agent_link, find_agent_link, list_agent_links, revoke_agent_link, touch_agent_link, get_agent_rows,
)
from app.db.stale import (  # noqa: E402,F401
    clear_stale_llm_running,
)
from app.db.settings import (  # noqa: E402,F401
    list_scripts, add_script, delete_script, add_llm_usage, get_llm_usage_rows, get_setting, set_setting,
    swap_setting,
)
from app.db.comparisons import (  # noqa: E402,F401
    COMPARE_INTERRUPTED, get_comparison, list_comparisons, claim_comparison,
    save_comparison, fail_comparison,
)
from app.db.outcomes import (  # noqa: E402,F401
    outcome_has_text, outcome_dead, outcome_no_messages, outcome_needed, OUTCOME_BACKFILL_KIND,
    claim_outcome_running, touch_outcome_running, save_outcome_ai, fail_outcome, release_outcome,
    outcome_running_live, set_outcome_user, get_outcome_rows,
)
from app.db.outcome_sets import (  # noqa: E402,F401
    SET_MAX, create_set, get_set, list_sets, rename_set, delete_set, set_item_ids, add_set_items,
    remove_set_item, set_items_by_set, SET_REPORT_INTERRUPTED, get_set_reports,
    claim_set_report, save_set_report, fail_set_report,
)
from app.db.sellers import (  # noqa: E402,F401
    claim_seller_tag, touch_seller_tag, pulse_seller_tag, save_seller_tag, fail_seller_tag,
    release_seller_tag, get_seller_tags, set_seller_override, get_seller_overrides, claim_seller_note,
    save_seller_note, fail_seller_note, get_seller_notes, claim_team_note, save_team_note, fail_team_note,
    get_team_note, get_seller_rows, get_seller_goals, set_seller_goal, remove_seller_goal,
)
from app.db.live_state import (  # noqa: E402,F401
    get_live_state, save_live_state,
)
