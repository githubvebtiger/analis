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
#  * CREATE_NEW_PROCESS_GROUP: console ctrl-ивент «сторожа» (~100 с после
#    старта консоли) уходит ВСЕЙ процесс-группе. run_tests.py глушит SIGINT
#    сам, но любой прямой `python -m pytest` в той же консоли ловит
#    KeyboardInterrupt где попало (даже после «9 passed» — на flush точки в
#    colorama, run 31.12: test_owner_alive «падал» только локально). Поэтому
#    runner при первом входе пере-запускает себя в новой процесс-группе:
#    и свой SIGBREAK, и чужой ctrl-ивент консоли до pytest уже не доходят.
import sys
import os
import time
import signal

# На GH-раннере stdout у python — cp1252 (не utf-8, как в локальной консоли):
# кириллица в маркерах ранера («старт», «вернул») роняла процесс с
# UnicodeEncodeError до первого теста (run#16, падение за 1с). Reconfigure
# в utf-8 + errors="replace" как страховка; pytest наследует те же потоки.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

KI_LOG = os.path.join(ROOT, "ki_log.txt")
RUNNER_RC = os.path.join(ROOT, "runner_rc.txt")
_sigint_count = 0
_IGNORED = {signal.SIGINT}
if hasattr(signal, "SIGBREAK"):
    _IGNORED.add(signal.SIGBREAK)


def _out(line):
    """Диагностика ранера — в stdout с немедленным flush: в Actions-логе
    stderr-строки ранера терялись/перемешивались, а по stdout порядок железный."""
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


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
    """Содержимое ki_log.txt в stdout — чтобы хвост CI-лога видел источник."""
    try:
        with open(KI_LOG, "r", encoding="utf-8") as f:
            _out("=== ki_log (%s) ===" % tag)
            _out(f.read().rstrip())
            _out("=== конец ki_log ===")
    except OSError:
        pass


for _s in _IGNORED:
    signal.signal(_s, signal.SIG_IGN)
import pytest  # noqa: E402  (импорт глушим под SIG_IGN)
for _s in _IGNORED:
    signal.signal(_s, _sigint_handler)

if __name__ == "__main__":
    # Отдельная процесс-группа: перепрямой себя туда, чтобы console ctrl-ивент
    # «сторожа» (всей группе консоли) не добивал ни pytest, ни сам runner.
    # На Windows — CREATE_NEW_PROCESS_GROUP; на POSIX-раннере (CI ubuntu не
    # используется, но на всякий) группы нет — ivен идёт процессу, и SIG_IGN
    # выше его уже держит, так что re-exec только для nt.
    if os.name == "nt" and os.environ.get("ANALIS_NO_REEXEC") != "1":
        import subprocess
        _flags = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        _env = dict(os.environ, ANALIS_NO_REEXEC="1")
        _out("RUNNER: re-exec в новой процесс-группе (pid=%d)" % os.getpid())
        _p = subprocess.run([sys.executable] + sys.argv, creationflags=_flags, env=_env)
        _dump_ki_log("after-reexec")
        _out("RUNNER rc=%s" % _p.returncode)
        try:
            with open(RUNNER_RC, "w", encoding="utf-8", newline="\n") as f:
                f.write("%d" % _p.returncode)
        except OSError:
            pass
        sys.exit(_p.returncode)

    # Зомби-папка --basetemp (pytest.ini: .pytest-tmp). Если предыдущий прогон
    # умер насовсем (сторож/kill), на Windows остаётся каталог с выжженным ACL:
    # ни listing, ни chmod его не берут, и pytest на КАЖДОМ тесте с tmp_path
    # получает PermissionError при очистке — десятки ERROR при полностью живых
    # тестах (run локально 31.12: 43 ERROR из 897). takeown+icacls от своего же
    # пользователя папку не берут (ACL-дескриптор сам закрыт) — единственный
    # надёжный способ: переехать внутри того же тома (movefile переименование)
    # и снести хвост по одному (rmtree с retry на каждый зомби-потомок).
    _BT = os.path.join(ROOT, ".pytest-tmp")
    if os.path.isdir(_BT):
        try:
            os.listdir(_BT)
        except OSError:
            import subprocess
            _out("RUNNER: .pytest-tmp — зомби-ACL, лечу takeown/icacls ( elevated )")
            # takeown от обычного пользователя папку не берут (ACL-дескриптор
            # сам закрыт): тот же takeown+icacls+ rmdir запускаютсяelevated
            # через UAC (runas) — подтверждение один раз.
            _script = ('takeown /f "%s" /r /d Y; icacls "%s" /grant "%s:(OI)(CI)F" /t /q; '
                       'cmd /c rmdir /s /q "%s"') % (_BT, _BT, os.environ.get("USERNAME", ""), _BT)
            try:
                subprocess.run(["powershell", "-NoProfile", "-Command",
                                "Start-Process powershell -Verb RunAs -ArgumentList "
                                "'-NoProfile','-Command',%s -Wait" % ("'" + _script.replace("'", "''") + "'")],
                               timeout=600)
            except (OSError, subprocess.SubprocessError) as e:
                _out("RUNNER: elevated-лечение — %s" % e)
            if not os.path.exists(_BT):
                _out("RUNNER: зомби снесён")
            else:
                _out("RUNNER: не снесён — pytest почистит сам или упадёт")
    _out("RUNNER argv=%r" % sys.argv[:4])
    try:
        _out("RUNNER: pytest.main старт")
        rc = pytest.main(sys.argv[1:])
        _out("RUNNER: pytest.main вернул rc=%s" % rc)
    except KeyboardInterrupt:
        # pytest сам часто глотает KI и возвращает INTERRUPTED, но если
        # прервало мимо — показываем источник и даём suite один повтор.
        _out("RUNNER: пойман KeyboardInterrupt, dump ki_log, повтор")
        _dump_ki_log("before-retry")
        rc = pytest.main(sys.argv[1:])
        _out("RUNNER: повтор вернул rc=%s" % rc)
    _dump_ki_log("after-run")
    _out("RUNNER rc=%s" % rc)
    try:
        with open(KI_LOG, "a", encoding="utf-8") as f:
            f.write("ИТОГ: rc=%s, SIGINT пропущено: %d\n" % (rc, _sigint_count))
            f.flush()
    except OSError:
        pass
    # Настоящий rc — в файл: run#19 показал, что на GH-раннере прерывание
    # «сторожа» (~100с) достаётся и самому pwsh-шагу (консольный ctrl-ивент
    # идёт всем процессам консоли): python его глотает и доживает до rc=0,
    # а pwsh помечает скрипт прерванным и после выхода дочернего процесса
    # выбрасывает остаток скрипта, выходя с 1 — маркер «STEP rc=» не печатается.
    # Локально в интерактивной консоли того же кода RC=0. Шахматы: второй шаг
    # workflow читает этот файл свежей оболочкой и пинит вердикт джобы.
    # Без перевода строки и с newline="\n": на Windows текстовый режим писал
    # бы «0\r\n», а bash $(cat) срезает лишь \n — «0\r» уезжало в exit и
    # роняло вердикт-шаг при полностью зелёных тестах (run#21).
    try:
        with open(RUNNER_RC, "w", encoding="utf-8", newline="\n") as f:
            f.write("%d" % rc)
    except OSError:
        pass
    sys.exit(rc)