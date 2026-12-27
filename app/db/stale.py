"""При старте приложения: снять статус «в работе» у задач, чей процесс умер."""
import json
from datetime import datetime, timedelta

from app.db.connection import _db
from app.db.groups import GROUP_INTERRUPTED, QA_INTERRUPTED, qa_dead
from app.db.llm_state import LLM_INTERRUPTED, LLM_STALE_MINUTES, STARTUP_STALE_MINUTES, llm_status_at
from app.db.procs import owner_alive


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
