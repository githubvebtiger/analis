"""Группа отчёта = одна загрузка (пакет analyses.batch_id).

У загрузки свой отчёт, сводка ИИ, история сводок, вопросы к ИИ и споры по сводке. Ключ группы
в их таблицах — (operator_id, stage, scope), scope = 'u<кто загрузил>.<batch_id>'.
Дозагрузка из отчёта кладёт переписки в ту же загрузку — группа та же.

Старый формат scope 'u<id>' (одна сводка на все загрузки оператора) — архив: такие строки
остались в БД, но не показываются (см. db._migrate_group_scopes).
"""
from typing import List, Optional

from app.db import get_analyses_for_batch
from app.services.analyses_filter import upload_key as batch_key  # ключ загрузки переписки ('solo<id>' у одиночных)


def scope_of(a: dict) -> str:
    """scope группы, в которую входит переписка a (строка analyses)."""
    return f"u{a.get('uploaded_by') or 0}.{batch_key(a)}"


def scope_uploader(scope: Optional[str]) -> Optional[int]:
    """Кто загрузил: из 'u<id>.<batch>' и из старого 'u<id>'."""
    head = (scope or "").split(".", 1)[0]
    return int(head[1:]) if head.startswith("u") and head[1:].isascii() and head[1:].isdigit() else None


def scope_batch(scope: Optional[str]) -> Optional[str]:
    """batch_id из scope; у старого формата без загрузки — None."""
    parts = (scope or "").split(".", 1)
    return parts[1] if len(parts) == 2 and parts[1] else None


def scope_rows(scope: Optional[str]) -> List[dict]:
    """Актуальные переписки группы из БД, по id. Старый scope без загрузки — пусто."""
    batch = scope_batch(scope)
    return get_analyses_for_batch(batch) if batch else []


def group_rows(a: dict) -> List[dict]:
    """Переписки той же загрузки, что и a (включая её), по id."""
    return get_analyses_for_batch(a["batch_id"]) if a.get("batch_id") else [a]
