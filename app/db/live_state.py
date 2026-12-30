"""Память живого разбора (services/live_assist.py): состояние чата расширения VK между вызовами.

До какой фазы дошёл диалог, профиль клиента и уже предложенные ходы. Ключ — chat_id из запроса
расширения: живой чат ещё не разобран, в analyses его может не быть. Одна строка на чат,
составные части — в JSON-колонках; запись — upsert, чтение — обычный SELECT (WAL, busy_timeout).
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Dict

from app.db.connection import _db


def get_live_state(chat_id: str) -> Dict:
    """Состояние чата: phase, phase_idx, profile, moves (уже предложенные ходы), next_step,
    steps (отработанные шаги сценария). Пустой dict — состояния нет."""
    with _db() as conn:
        row = conn.execute("SELECT phase, phase_idx, profile_json, advised_json, steps_json FROM live_state "
                           "WHERE chat_id = ?", (chat_id,)).fetchone()
    if not row:
        return {}
    advised = json.loads(row["advised_json"] or "{}")
    return {"chat_id": chat_id,
            "phase": row["phase"] or "",
            "phase_idx": row["phase_idx"],
            "profile": json.loads(row["profile_json"] or "{}"),
            "moves": advised.get("moves") or [],
            "steps": json.loads(row["steps_json"] or "[]"),
            "next_step": advised.get("next_step") or ""}


def save_live_state(chat_id: str, phase: str = None, phase_idx: int = None, profile: Dict = None,
                    moves=None, next_step: str = None, steps=None) -> None:
    """Записать состояние чата (upsert по chat_id)."""
    advised = json.dumps({"moves": list(moves or []), "next_step": next_step or ""}, ensure_ascii=False)
    with _db() as conn:
        conn.execute("INSERT INTO live_state (chat_id, phase, phase_idx, profile_json, advised_json, steps_json, updated_at) "
                     "VALUES (?,?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
                     "phase = excluded.phase, phase_idx = excluded.phase_idx, profile_json = excluded.profile_json, "
                     "advised_json = excluded.advised_json, steps_json = excluded.steps_json, updated_at = excluded.updated_at",
                     (chat_id, phase, phase_idx,
                      json.dumps(profile or {}, ensure_ascii=False), advised,
                      json.dumps(list(steps or []), ensure_ascii=False),
                      datetime.now().isoformat(timespec="seconds")))