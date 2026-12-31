"""Скрипты набивщика из репо: data/scripts_nabivshchik.json.

Нарезаны из экспорта конструктора (Тексты диалогов.docx, 31.12.2026): 13 скриптов
по нишам, дерево веток «ответ собеседника → реплика оператора». Триггеры «Собеседник: …»
убраны — остаются только реплики оператора. Для сравнения важны union-шинглы всех
скриптов (метрика own не размывается ветками), copied показывает лучшую нишу.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import List

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "scripts_nabivshchik.json")


@lru_cache(maxsize=1)
def nabiv_scripts() -> List[dict]:
    """[{"title", "text"}, ...] — пусто, если файл не залит (старый деплой)."""
    try:
        with open(_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return [x for x in d.get("scripts", []) if (x.get("text") or "").strip()]
    except Exception:
        return []