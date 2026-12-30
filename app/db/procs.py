"""Кто поставил статус «в работе» и жив ли этот процесс."""
import os
from pathlib import Path
from typing import Optional


def _read_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _proc_start(pid: int) -> Optional[str]:
    """Время старта процесса (поле 22 /proc/<pid>/stat) — отличает процесс от нового с тем же pid.
    None — процесса нет; "" — /proc недоступен вовсе (например, Windows): pid судят отдельно."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        # На Windows /proc отсутствует вовсе — это не «процесса нет», а «/proc недоступен»
        if not Path("/proc").exists():
            return ""
        return None
    except OSError:
        return ""
    fields = raw.rpartition(")")[2].split()
    return fields[19] if len(fields) > 19 else ""


_BOOT_ID = _read_boot_id()
# Владелец статуса 'running': загрузка ОС + pid + время старта процесса. Воркеры gunicorn
# на одном хосте — по нему видно, жив ли процесс, поставивший статус (после рестарта — нет)
PROCESS_OWNER = f"{_BOOT_ID}:{os.getpid()}:{_proc_start(os.getpid()) or ''}"


def owner_alive(owner: Optional[str]) -> Optional[bool]:
    """Жив ли процесс-владелец статуса. None — владелец не записан (старая запись): судим по возрасту."""
    if not owner:
        return None
    try:
        boot, pid_s, start = owner.rsplit(":", 2)
        pid = int(pid_s)
    except ValueError:
        return False
    if boot and _BOOT_ID and boot != _BOOT_ID:
        return False                       # машину перезагружали
    now_start = _proc_start(pid)
    if now_start is None:
        return False                       # процесса нет
    if now_start == "" or not start:
        # /proc недоступен — хотя бы проверяем, что pid существует
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True
    return now_start == start              # другой процесс с тем же pid — владелец умер
