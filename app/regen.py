"""Массовая перегенерация из админки: одна задача на всё приложение.

Состояние, флаг остановки и прогресс — в таблице regen_jobs (одна строка): воркеров
gunicorn несколько, опрос статуса и «Остановить» попадают в любой из них. Потоки
работают в процессе, который захватил задачу; он же пишет прогресс и пульс (updated_at).
Пульс старше STALE_SECONDS — процесс перезапустили, задача считается прерванной.

Сами разборы и сводки делают те же воркеры, что и кнопки «Пересоздать» (их передаёт app/routers/admin_ai.py),
здесь — только очередь, до 3 параллельных потоков, остановка и прогресс.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid

from app import errors
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

logger = logging.getLogger("analis.regen")

MAX_WORKERS = 3
MAX_ERRORS_SHOWN = 50
STALE_SECONDS = 120
HEARTBEAT_SECONDS = 20


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _stale_before() -> str:
    return (datetime.now() - timedelta(seconds=STALE_SECONDS)).isoformat(timespec="seconds")


def _conn():
    from app.db import get_conn
    return get_conn()


def backup_db(src: Path, backup_dir: Path) -> Path:
    """Копия БД через sqlite backup API: корректна и при открытых соединениях (WAL)."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst = backup_dir / f"before_regen_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    return dst


def status() -> dict:
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM regen_jobs WHERE id = 1").fetchone()
    finally:
        conn.close()
    if not row or not row["started_at"]:
        return {"running": False, "total": 0, "done": 0, "errors": [], "error_count": 0, "current": []}
    st = dict(row)
    st.pop("token", None)
    try:
        errors = json.loads(st.pop("errors_json") or "[]")
        current = json.loads(st.pop("current_json") or "[]")
    except ValueError:
        errors, current = [], []
    running = bool(st["running"])
    # Владелец не отвечает дольше STALE_SECONDS — сервис перезапускали, потоки умерли
    dead = running and (st.get("updated_at") or "") < _stale_before()
    st.update({
        "running": running and not dead,
        "stopping": running and not dead and bool(st["stop_requested"]),
        "stopped": st.get("result") == "stopped",
        "interrupted": dead or st.get("result") == "interrupted",
        "errors": errors[-MAX_ERRORS_SHOWN:], "error_count": len(errors),
        "current": [] if dead else sorted(current),
    })
    return st


def is_running() -> bool:
    return status()["running"]


def request_stop() -> bool:
    """Флаг остановки в БД: его увидит процесс-владелец, в какой бы воркер ни пришёл запрос."""
    conn = _conn()
    try:
        cur = conn.execute("UPDATE regen_jobs SET stop_requested = 1 WHERE id = 1 AND running = 1 AND updated_at >= ?",
                           (_stale_before(),))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def claim(meta: dict, total: int) -> Optional[str]:
    """Атомарно занять слот задачи → token или None (уже идёт живая задача)."""
    token = uuid.uuid4().hex
    now = _now()
    conn = _conn()
    try:
        conn.execute("INSERT OR IGNORE INTO regen_jobs (id, running) VALUES (1, 0)")
        cur = conn.execute(
            "UPDATE regen_jobs SET token = ?, running = 1, stop_requested = 0, result = NULL, stage = ?, what = ?, "
            "started_by = ?, total = ?, done = 0, errors_json = '[]', current_json = '[]', backup = NULL, "
            "started_at = ?, finished_at = NULL, updated_at = ? "
            "WHERE id = 1 AND (running = 0 OR COALESCE(updated_at, '') < ?)",
            (token, meta.get("stage"), meta.get("what"), meta.get("started_by"), total, now, now, _stale_before()),
        )
        conn.commit()
        return token if cur.rowcount == 1 else None
    finally:
        conn.close()


def _update(token: str, **cols) -> None:
    """Записать поля своей задачи (+ пульс). Сбой записи прогресса задачу не роняет."""
    cols["updated_at"] = _now()
    sets = ", ".join(f"{k} = ?" for k in cols)
    try:
        conn = _conn()
        try:
            conn.execute(f"UPDATE regen_jobs SET {sets} WHERE id = 1 AND token = ?", (*cols.values(), token))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.exception("regen: не удалось записать прогресс")


def _stop_requested(token: str) -> bool:
    try:
        conn = _conn()
        try:
            row = conn.execute("SELECT stop_requested FROM regen_jobs WHERE id = 1 AND token = ?", (token,)).fetchone()
        finally:
            conn.close()
    except Exception:
        logger.exception("regen: не удалось прочитать флаг остановки")
        return False
    # Строку перехватила новая задача (нас сочли мёртвыми) — тоже стоп
    return row is None or bool(row["stop_requested"])


def start(phases: List[List[dict]], run_item: Callable[[dict], Optional[str]], meta: dict,
          backup: Callable[[], Path], after: Optional[Callable[[], None]] = None) -> tuple:
    """Запустить задачу. phases — очереди по порядку (разборы, потом сводки);
    item = {"kind", "label", ...}; run_item(item) → текст ошибки или None. after — вызвать, когда очередь кончилась или её остановили.

    Возвращает (True, путь_бэкапа) или (False, причина отказа).
    """
    # Слот занимаем до бэкапа: второй клик в это время тоже получит отказ
    token = claim(meta, sum(map(len, phases)))
    if not token:
        return False, "Перегенерация уже идёт — дождитесь окончания или остановите её."
    try:
        path = backup()
    except Exception as e:
        logger.exception("regen backup failed")
        _update(token, running=0, result="failed", finished_at=_now(),
                errors_json=json.dumps([{"item": "копия базы", "error": "Не удалось сохранить копию базы перед запуском — на диске может не быть места."}], ensure_ascii=False))
        return False, "Не удалось сделать бэкап базы — перегенерация не запущена."
    _update(token, backup=str(path))
    threading.Thread(target=_run, args=(token, phases, run_item, after), name="analis-mass-regen", daemon=True).start()
    return True, str(path)


def _run(token: str, phases: List[List[dict]], run_item: Callable[[dict], Optional[str]],
         after: Optional[Callable[[], None]] = None) -> None:
    lock = threading.Lock()
    prog = {"done": 0, "errors": [], "current": {}}
    finished = threading.Event()

    def flush():
        _update(token, done=prog["done"], errors_json=json.dumps(prog["errors"], ensure_ascii=False),
                current_json=json.dumps(list(prog["current"].values()), ensure_ascii=False))

    def heartbeat():
        # Один элемент может идти минутами — пульс отдельно от прогресса
        while not finished.wait(HEARTBEAT_SECONDS):
            _update(token)

    threading.Thread(target=heartbeat, daemon=True, name="analis-regen-hb").start()

    def process(item):
        with lock:
            prog["current"][threading.get_ident()] = item.get("label") or "?"
            flush()
        try:
            err = run_item(item)
        except Exception as e:
            logger.exception("regen item failed: %s", item.get("label"))
            err = errors.AI_INTERNAL
        with lock:
            prog["current"].pop(threading.get_ident(), None)
            prog["done"] += 1
            if err:
                prog["errors"].append({"item": item.get("label") or "?", "error": str(err)[:300]})
            flush()

    try:
        for queue in phases:
            queue = list(queue)
            # Прогрев кэша промпта: параллельные вызовы с одинаковым системным промптом
            # каждый пишут его в кэш заново. Первый элемент каждого вида (разбор/сводка × этап)
            # идёт один, остальные — параллельно после него и читают промпт из кэша.
            seen, warm = set(), []
            for item in queue:
                key = (item.get("kind"), item.get("stage"))
                if key not in seen:
                    seen.add(key)
                    warm.append(item)
            for item in warm:
                queue.remove(item)
            for item in warm:
                if _stop_requested(token):
                    break
                process(item)

            def worker():
                while True:
                    # «Остановить» — новых не берём, начатые дорабатывают
                    if _stop_requested(token):
                        return
                    with lock:
                        if not queue:
                            return
                        item = queue.pop(0)
                    process(item)

            threads = [threading.Thread(target=worker, daemon=True, name=f"analis-regen-{i}")
                       for i in range(min(MAX_WORKERS, len(queue)))]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if _stop_requested(token):
                break
    finally:
        finished.set()
        stopped = _stop_requested(token)
        with lock:
            total = sum(map(len, phases))
            _update(token, running=0, current_json="[]", done=prog["done"],
                    errors_json=json.dumps(prog["errors"], ensure_ascii=False), finished_at=_now(),
                    result="stopped" if stopped and prog["done"] < total else "done")
        if after:
            try:
                after()
            except Exception:
                logger.exception("regen: after failed")
