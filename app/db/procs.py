"""Кто поставил статус «в работе» и жив ли этот процесс.

Владелец — строка `boot_id:pid:proc_start`. На Linux всё берётся из /proc.
На Windows /proc нет: pid проверяется вызовом os.kill(pid, 0), а «тот же ли это
процесс» — временем старта процесса (CreateToolhelp32Snapshot + GetProcessTimes),
иначе перезапуск с переиспользованным pid выглядел бы живым владельцем.
"""
import ctypes
import os
from ctypes import wintypes
from pathlib import Path
from typing import Optional

_IS_WINDOWS = os.name == "nt"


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


# ── Windows: время старта процесса по pid ────────────────────────────────────

_TH32CS_SNAPPROCESS = 0x00000002
_FILETIME_EPOCH_DELTA = 116444736000000000  # 1601-01-01 .. 1970-01-01, в 100нс


class _PROCENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


class _FILETIME(ctypes.Structure):
    _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.LONG)]


def _win_process_start(pid: int) -> Optional[str]:
    """Время старта процесса-владельца в ISO (UTC) или None, если такого pid нет.
    None вместо значения при сбое — не приговор: owner_alive тогда судит по одному pid."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCENTRY32)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCENTRY32)]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(_FILETIME)] * 4

    snap = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value or not snap:
        return None
    try:
        entry = _PROCENTRY32()
        entry.dwSize = ctypes.sizeof(_PROCENTRY32)
        found = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while found:
            if entry.th32ProcessID == pid:
                break
            found = kernel32.Process32NextW(snap, ctypes.byref(entry))
        else:
            return None
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(snap))

    proc = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)   # QUERY_INFORMATION | ...
    if not proc:
        return None                                            # pid есть в снапшоте, но открыть не дали
    try:
        creation, exit_t, kernel_t, user_t = (_FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(wintypes.HANDLE(proc), ctypes.byref(creation),
                                        ctypes.byref(exit_t), ctypes.byref(kernel_t),
                                        ctypes.byref(user_t)):
            return None
        ticks = (creation.hi << 32) | creation.lo
        # Формат — как поле 22 /proc/<pid>/stat: целые jiffies, БЕЗ двоеточий и таймзоны.
        # Иначе ISO "+00:00" ломает разбор владельца (rsplit(":", 2) режет не там).
        return str(ticks // 10 ** 7)
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(proc))


_BOOT_ID = _read_boot_id()


def _self_proc_start() -> str:
    if not _IS_WINDOWS:
        return _proc_start(os.getpid()) or ""
    start = _win_process_start(os.getpid())
    return start or ""


# Владелец статуса 'running': загрузка ОС + pid + время старта процесса. Воркеры gunicorn
# на одном хосте — по нему видно, жив ли процесс, поставивший статус (после рестарта — нет)
PROCESS_OWNER = f"{_BOOT_ID}:{os.getpid()}:{_self_proc_start()}"


def _pid_alive(pid: int) -> bool:
    """Существует ли процесс на Windows: os.kill(pid, 0) через GenerateConsoleCtrlEvent.
    Мёртвый pid отвечает по-разному — ProcessLookupError (4294967295/ESRCH) или
    OSError 87 (ERROR_INVALID_PARAMETER) для pid вне диапазона; оба — «процесса нет»."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError as exc:
        if getattr(exc, "winerror", None) == 87:
            return False
    return True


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
    if _IS_WINDOWS and not _BOOT_ID:
        # /proc нет: сравниваем время старта, иначе процесс, переиспользовавший pid,
        # выглядит тем же владельцем. Замера нет вовсе (start пуст) или сбой замера — судим по pid.
        if not start:
            return _pid_alive(pid)
        try:
            return _win_process_start(pid) == start
        except OSError:
            return _pid_alive(pid)
    now_start = _proc_start(pid)
    if now_start is None:
        return False                       # процесса нет
    if now_start == "" or not start:
        # /proc недоступен — хотя бы проверяем, что pid существует
        return _pid_alive(pid)
    return now_start == start              # другой процесс с тем же pid — владелец умер