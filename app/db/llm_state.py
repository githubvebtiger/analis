"""Разбор переписки ИИ: результат и состояние фоновой работы."""
import json
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.db.connection import _db, get_conn
from app.db.procs import PROCESS_OWNER, owner_alive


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
# JSON столбца → объект для json_set (битый/пустой — с чистого листа)
_LLM_JSON_BASE = ("CASE WHEN llm_qualitative_json IS NOT NULL AND json_valid(llm_qualitative_json) "
                  "AND json_type(llm_qualitative_json) = 'object' THEN llm_qualitative_json ELSE '{}' END")
# Время статуса: status_at, у старых записей «только статус» — created_at
_LLM_STATUS_AT = ("COALESCE(json_extract(llm_qualitative_json, '$.status_at'), "
                  "json_extract(llm_qualitative_json, '$.created_at'), '')")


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
