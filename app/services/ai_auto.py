"""Включён ли автоматический запуск ИИ после загрузки (AI_AUTO_BLOCKS и ключ API).

Отдельный модуль без зависимостей: его зовут и роутер загрузки, и фоновые сервисы
(разметка базы продажника) — импорт роутера из сервиса замкнул бы импорты по кругу."""
import os
import threading
from collections import Counter
from contextlib import contextmanager


def auto_ai() -> bool:
    auto = os.getenv("AI_AUTO_BLOCKS", "1").strip().lower() not in ("0", "false", "no", "off")
    return auto and bool(os.environ.get("ANTHROPIC_API_KEY"))


# Переписки, которые прямо сейчас обновляет «Обновить устаревшее» (админка): следующие шаги по ним — только из самой
# очереди. Иначе автозапуск оплатил бы то, что админ не отметил, или написал вывод до конца разметки, и его
# пришлось бы оплатить второй раз. Другие переписки и загрузки это не трогает. Исполнитель — этот же процесс.
_by_queue: Counter = Counter()
_lock = threading.Lock()


@contextmanager
def no_auto_after(aid: int):
    with _lock:
        _by_queue[aid] += 1
    try:
        yield
    finally:
        with _lock:
            _by_queue[aid] -= 1
            if _by_queue[aid] <= 0:
                del _by_queue[aid]


def auto_off_for(aid: int) -> bool:
    with _lock:
        return _by_queue.get(aid, 0) > 0
