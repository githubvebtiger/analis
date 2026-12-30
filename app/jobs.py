"""In-process job lock so LLM rebuilds don't stampede SQLite / the API."""
from __future__ import annotations

import logging
import threading
from typing import Callable

logger = logging.getLogger("analis.jobs")

_lock = threading.Lock()
_running: set[str] = set()


def is_running(key: str) -> bool:
    with _lock:
        return key in _running


def start(key: str, fn: Callable, *args, **kwargs) -> bool:
    """Запустить fn в daemon-потоке, если такой ключ ещё не выполняется.

    Возвращает False, если задача уже идёт (повторный клик).
    """
    with _lock:
        if key in _running:
            logger.info("job %s already running — skip", key)
            return False
        _running.add(key)

    def _wrap():
        try:
            fn(*args, **kwargs)
        except Exception:
            logger.exception("job %s failed", key)
        finally:
            with _lock:
                _running.discard(key)

    try:
        threading.Thread(target=_wrap, name=f"analis-{key[:24]}", daemon=True).start()
    except Exception:
        with _lock:
            _running.discard(key)   # поток не запустился — ключ не должен залипать
        raise
    return True
