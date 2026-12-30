"""Критичные исправления ревью от 30.12.2026: C1 путь БД, C3 слой доступа, C2 инварианты схемы."""
import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def test_db_path_defaults_to_project_dir_not_cwd(tmp_path):
    """C1: без ANALIS_DB_PATH путь БД абсолютен и привязан к каталогу проекта, а не к каталогу запуска."""
    env = {k: v for k, v in os.environ.items() if k != "ANALIS_DB_PATH"}
    env["PYTHONPATH"] = str(BASE_DIR)
    out = subprocess.run([sys.executable, "-c", "from app.db import DB_PATH; print(DB_PATH)"],
                         env=env, cwd=str(tmp_path), capture_output=True, text=True, timeout=90)
    assert out.returncode == 0, out.stderr
    p = Path(out.stdout.strip())
    assert p.is_absolute(), f"путь не абсолютен: {p}"
    assert p.parent.parent == BASE_DIR, f"БД не под каталогом проекта: {p}"


def test_services_do_not_import_app_web():
    """C3: сервисы не тянут права из презентационного app.web — слой не пробит."""
    for name in ("outcome_sets.py", "seller_outcomes.py", "seller_base.py"):
        src = (BASE_DIR / "app" / "services" / name).read_text(encoding="utf-8")
        assert "from app.web import" not in src, f"сервис {name} всё ещё импортирует app.web"


def test_access_functions_behaviour():
    """C3: права живут в app.access и работают так же, как в web."""
    from app.access import _can_access_analysis, _sees_all_reports, can_see_seller_base
    assert _sees_all_reports({"role": "admin"}) is True
    assert _sees_all_reports({"role": "admin", "operator_id": 3}) is False
    assert _sees_all_reports({"role": "operator", "id": 1}) is False
    assert _sees_all_reports(None) is False
    assert can_see_seller_base({"role": "admin", "seller_base": 1}) is True
    assert can_see_seller_base({"role": "admin", "operator_id": 3}) is False
    assert can_see_seller_base({"role": "operator"}) is False
    assert _can_access_analysis({"id": 5, "role": "admin"}, {"uploaded_by": 9}) is True
    assert _can_access_analysis({"id": 5}, {"uploaded_by": 5}) is True
    assert _can_access_analysis({"id": 5}, {"uploaded_by": 6}) is False
    assert _can_access_analysis({"id": 5}, {}) is False


def test_analyses_unique_chat_and_fk():
    """C2: два разбора на одном чате — отклоняются; chat_id без чата — отклоняется."""
    import sqlite3
    from app.db import delete_operator, ensure_operator, save_chat, save_analysis

    oid = ensure_operator(f"crit_op_{os.getpid()}")
    try:
        cid = save_chat(operator_id=oid, client_name="Крит", filename="crit.pdf",
                        message_count=1, turn_count=1, raw_summary={}, file_hash=f"crit-hash-{os.getpid()}")
        kw = dict(declared=1, parsed=1, metrics={}, profiles={}, qualitative={})
        save_analysis(chat_id=cid, operator_id=oid, **kw)
        try:
            save_analysis(chat_id=cid, operator_id=oid, **kw)
            raise AssertionError("второй разбор на том же чате прошёл — UNIQUE(chat_id) не обеспечен")
        except sqlite3.IntegrityError:
            pass
        try:
            save_analysis(chat_id=999_999, operator_id=oid, **kw)
            raise AssertionError("разбор с чужим chat_id прошёл — FK не обеспечен")
        except sqlite3.IntegrityError:
            pass
    finally:
        delete_operator(oid)