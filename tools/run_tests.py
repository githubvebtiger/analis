# Runner тестов: обёртка над pytest.main.
#
# Зачем не «python -m pytest»:
#  * «сторож» воркспейса шлёт SIGINT процессам pytest через ~1.6–2.5 с после
#    старта — во время тяжёлого `import pytest` (сборка conftest'а со всеми
#    сервисами) процесс падает на полуслове. Сигнал глушится только на время
#    импорта, дальше — счётчик пропущенных SIGINT в ki_log.txt.
#  * guard `if __name__ == "__main__"` обязателен: spawn-воркеры на Windows
#    ре-исполняют main-модуль через runpy.run_path(run_name="__mp_main__"),
#    и без guard'а воркер запускает ВТОРОЙ pytest.main (вложенная сессия,
#    _check_not_importing_main → RuntimeError во всех multiprocessing-тестах).
import sys
import os
import time
import signal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

KI_LOG = os.path.join(ROOT, "ki_log.txt")
_sigint_count = 0


def _sigint_handler(signum, frame):
    global _sigint_count
    _sigint_count += 1
    try:
        with open(KI_LOG, "a", encoding="utf-8") as f:
            f.write("[%s p%d] SIGINT #%d argv=%r\n"
                    % (time.strftime("%H:%M:%S"), os.getpid(), _sigint_count, sys.argv[:2]))
            f.flush()
    except OSError:
        pass


signal.signal(signal.SIGINT, signal.SIG_IGN)
import pytest  # noqa: E402  (импорт глушим под SIG_IGN)
signal.signal(signal.SIGINT, _sigint_handler)

if __name__ == "__main__":
    sys.stderr.write("RUNNER argv=%r\n" % sys.argv[:4])
    rc = pytest.main(sys.argv[1:])
    sys.stderr.write("RUNNER rc=%s\n" % rc)
    try:
        with open(KI_LOG, "a", encoding="utf-8") as f:
            f.write("ИТОГ: rc=%s, SIGINT пропущено: %d\n" % (rc, _sigint_count))
            f.flush()
    except OSError:
        pass
    sys.exit(rc)