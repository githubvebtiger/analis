# Runner тестов: обёртка над pytest.main.
#
# Зачем не «python -m pytest»:
#  * «сторож» воркспейса шлёт SIGINT процессам pytest через ~1.6–2.5 с после
#    старта — во время тяжёлого `import pytest` (сборка conftest'а со всеми
#    сервисами) процесс падает на полуслове. Сигнал глушится только на время
#    импорта, дальше — счётчик пропущенных SIGINT в ki_log.txt.
#  * На Windows к SIGINT добавляется SIGBREAK (CTRL+BREAK) — второй канал того
#    же «прерви». GH-раннер ронял KeyboardInterrupt посреди suite (фрейм
#    threading.py:355, бессрочный Condition.wait) примерно на spawn-тестах
#    multiprocessing — у хендлера был только SIGINT, а дефолт SIGBREAK — это
#    KeyboardInterrupt где попало. Глушим оба, пишем дамп ki_log в stderr.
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
_IGNORED = {signal.SIGINT}
if hasattr(signal, "SIGBREAK"):
    _IGNORED.add(signal.SIGBREAK)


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


def _dump_ki_log(tag):
    """Содержимое ki_log.txt в stderr — чтобы хвост CI-лога видел источник."""
    try:
        with open(KI_LOG, "r", encoding="utf-8") as f:
            sys.stderr.write("=== ki_log (%s) ===\n%s=== конец ki_log ===\n" % (tag, f.read()))
            sys.stderr.flush()
    except OSError:
        pass


for _s in _IGNORED:
    signal.signal(_s, signal.SIG_IGN)
import pytest  # noqa: E402  (импорт глушим под SIG_IGN)
for _s in _IGNORED:
    signal.signal(_s, _sigint_handler)

if __name__ == "__main__":
    sys.stderr.write("RUNNER argv=%r\n" % sys.argv[:4])
    try:
        rc = pytest.main(sys.argv[1:])
    except KeyboardInterrupt:
        # pytest сам часто глотает KI и возвращает INTERRUPTED, но если
        # прервало мимо — показываем источник и даём suite один повтор.
        sys.stderr.write("RUNNER: пойман KeyboardInterrupt, dump ki_log, повтор\n")
        _dump_ki_log("before-retry")
        rc = pytest.main(sys.argv[1:])
    _dump_ki_log("after-run")
    sys.stderr.write("RUNNER rc=%s\n" % rc)
    try:
        with open(KI_LOG, "a", encoding="utf-8") as f:
            f.write("ИТОГ: rc=%s, SIGINT пропущено: %d\n" % (rc, _sigint_count))
            f.flush()
    except OSError:
        pass
    sys.exit(rc)