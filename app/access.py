"""Права доступа: общие для web (роутеры и шаблоны) и сервисов.

Раньше сервисы тянули эти функции из презентационного app.web — слой был пробит:
web импортирует сервисы, а сервисы импортировали web обратно (цикл держался по случайности).
Теперь и web, и сервисы импортируют права отсюда; app.web реэкспортирует их для роутеров.
"""
from __future__ import annotations

from typing import Optional


def _sees_all_reports(user: dict) -> bool:
    """Главный админ (роль admin, без привязки к оператору) видит все отчёты."""
    return bool(user) and user.get("role") == "admin" and not user.get("operator_id")


def can_see_seller_base(user: Optional[dict]) -> bool:
    """База продажника: главный админ и админы с галочкой «База продажников» (users.seller_base)."""
    return bool(user) and (_sees_all_reports(user) or (user.get("role") == "admin" and bool(user.get("seller_base"))))


def _can_access_analysis(current_user: dict, db_analysis: dict) -> bool:
    if not db_analysis:
        return False
    if _sees_all_reports(current_user):
        return True
    return db_analysis.get("uploaded_by") == current_user.get("id")