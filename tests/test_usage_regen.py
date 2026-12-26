"""Учёт расходов на ИИ (/admin/usage) и массовая перегенерация (/admin/regen). API не вызывается."""
import sqlite3
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn, get_user_by_username, create_user, save_chat, save_analysis, add_llm_usage
from tests.conftest import tbatch, tscope, extract_csrf, login_client


@pytest.fixture
def admin_client(client: TestClient):
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    return login_client(client, "admin", "admin-test-password-ok")


@pytest.fixture
def clean_usage():
    conn = get_conn()
    conn.execute("DELETE FROM llm_usage")
    conn.commit()
    conn.close()
    yield


def _usage_rows():
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM llm_usage ORDER BY id").fetchall()]
    conn.close()
    return rows


def _fake_api(monkeypatch, responses):
    """httpx.Client, отдающий заранее заданные ответы (dict — 200, (код, текст) — ошибка, Exception — сбой)."""
    import httpx
    import app.services.llm_analysis as L

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b = code, body
            self.text = body if isinstance(body, str) else __import__("json").dumps(body)
        def json(self):
            return self._b

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            if isinstance(r, tuple):
                return Resp(*r)
            return Resp(200, r)

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    return L


def test_usage_recorded_per_http_call(monkeypatch, clean_usage, test_operator):
    import httpx
    from app.services.llm_usage import llm_context, llm_purpose
    L = _fake_api(monkeypatch, [
        {"stop_reason": "end_turn", "content": [{"type": "text", "text": "вывод"}],
         "usage": {"input_tokens": 1200, "output_tokens": 300,
                   "cache_creation_input_tokens": 5000, "cache_read_input_tokens": 0}},
        # Перегрузка повторяется: 1 попытка + 3 повтора, потом ошибка; таймаут чтения — без повтора
        *[(529, "overloaded")] * 4,
        httpx.ReadTimeout("slow"),
    ])
    # Текстовый вызов ИИ с purpose «conclusions» (бывшая write_conclusions)
    write_conclusions = llm_purpose("conclusions")(
        lambda context: L._call_claude("системный промпт", context, max_tokens=4000))
    with llm_context(operator_id=test_operator["id"]):
        assert write_conclusions("контекст") == "вывод"
        with pytest.raises(L.LLMCallError):
            write_conclusions("контекст")
        with pytest.raises(L.LLMCallError):
            write_conclusions("контекст")
    rows = _usage_rows()
    assert len(rows) == 6   # каждый HTTP-вызов, включая неудачные повторы, — отдельная строка
    ok = rows[0]
    assert (ok["purpose"], ok["model"], ok["operator_id"], ok["ok"]) == ("conclusions", "claude-sonnet-5-5", test_operator["id"], 1)
    assert (ok["input_tokens"], ok["output_tokens"], ok["cache_creation_tokens"], ok["cache_read_tokens"]) == (1200, 300, 5000, 0)
    assert [r["ok"] for r in rows[1:]] == [0] * 5
    assert all(r["input_tokens"] == 0 for r in rows[1:])
    # Без контекста — «other», учёт не падает
    _fake_api(monkeypatch, [{"stop_reason": "end_turn", "content": [{"type": "text", "text": "x"}]}])
    L._call_claude("s", "u")
    assert _usage_rows()[-1]["purpose"] == "other"


def test_usage_recording_never_breaks_call(monkeypatch, clean_usage):
    import app.db
    L = _fake_api(monkeypatch, [{"stop_reason": "end_turn", "content": [{"type": "text", "text": "ок"}],
                                 "usage": {"input_tokens": 1}}])
    monkeypatch.setattr(app.db, "add_llm_usage", lambda **k: (_ for _ in ()).throw(RuntimeError("db locked")))
    assert L._call_claude("s", "u") == "ок"


def test_analysis_context_fills_operator_and_stage(monkeypatch, clean_usage, test_operator):
    """Воркер задаёт только analysis_id — оператор и этап подтягиваются из переписки."""
    from app.services.llm_usage import llm_context
    chat_id = save_chat(test_operator["id"], "Клиент", "f.pdf", 2, 1, {"transcript": "x"})
    aid = save_analysis(chat_id, test_operator["id"], 2, 2, {}, {}, {}, stage=1)
    L = _fake_api(monkeypatch, [{"stop_reason": "end_turn", "content": [{"type": "text", "text": "ок"}],
                                 "usage": {"input_tokens": 10, "output_tokens": 5}}])
    with llm_context(analysis_id=aid, purpose="analysis"):
        L._call_claude("s", "u")
    r = _usage_rows()[-1]
    assert (r["analysis_id"], r["operator_id"], r["stage"], r["purpose"]) == (aid, test_operator["id"], 1, "analysis")
    assert r["run_id"]


def test_cost_calc():
    from app.services.llm_usage import cost_usd, usage_report, avg_run_cost, PRICES_PER_MTOK
    p = PRICES_PER_MTOK["claude-sonnet-5-5"]
    assert cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000) == pytest.approx(
        p["input"] + p["output"] + p["cache_write"] + p["cache_read"])
    assert cost_usd("claude-sonnet-5-5", 2000, 500) == pytest.approx((2000 * 2 + 500 * 10) / 1e6)
    # «claude-sonnet-5» — префикс «claude-sonnet-5-5», не должен перехватить его цену
    assert cost_usd("claude-sonnet-5-5-20260901", 1_000_000) == pytest.approx(p["input"])
    assert cost_usd("some-unknown-model", 1000, 1000) is None

    now = datetime(2026, 11, 20, 12, 0)
    rows = [
        {"id": 1, "created_at": "2026-11-20T10:00:00", "model": "claude-sonnet-5-5", "purpose": "analysis",
         "operator_id": 1, "operator_name": "Аня", "input_tokens": 1_000_000, "output_tokens": 0,
         "cache_creation_tokens": 0, "cache_read_tokens": 0, "ok": 1, "run_id": "a"},
        {"id": 2, "created_at": "2026-11-20T10:01:00", "model": "claude-sonnet-5-5", "purpose": "analysis",
         "operator_id": 1, "operator_name": "Аня", "input_tokens": 0, "output_tokens": 100_000,
         "cache_creation_tokens": 0, "cache_read_tokens": 0, "ok": 1, "run_id": "a"},
        {"id": 3, "created_at": "2026-10-05T10:00:00", "model": "mystery-model", "purpose": "group",
         "operator_id": None, "operator_name": None, "input_tokens": 500, "output_tokens": 500,
         "cache_creation_tokens": 0, "cache_read_tokens": 0, "ok": 0, "run_id": "b"},
    ]
    rep = usage_report(rows, now)
    assert rep["this_month"]["calls"] == 2 and rep["this_month"]["cost"] == pytest.approx(3.0)
    # Неизвестная модель: цена «—», токены считаются
    assert rep["prev_month"]["cost"] is None and rep["prev_month"]["tokens"] == 1000
    assert rep["days"][0]["date"] == "2026-11-20" and rep["days"][0]["pct"] == 100
    assert rep["by_purpose"][0]["purpose"] == "analysis"
    avg, n = avg_run_cost(rows[:2])
    assert n == 1 and avg == pytest.approx(3.0)   # два вызова одного прогона — один разбор


def test_admin_pages_render_and_forbidden_for_operator(admin_client: TestClient, clean_usage):
    add_llm_usage(model="claude-sonnet-5-5", purpose="analysis", input_tokens=1000, output_tokens=200, run_id="r1")
    r = admin_client.get("/admin/usage")
    assert r.status_code == 200 and "Расходы ИИ" in r.text and "kpi-num" in r.text
    assert "Из кэша" in r.text
    assert "более ранних вызовов в данных нет" in r.text
    r = admin_client.get("/admin/regen")
    assert r.status_code == 200 and "Перегенерация" in r.text and "Остановить" in r.text
    page = admin_client.get("/admin")
    assert "/admin/usage" in page.text and "/admin/regen" in page.text


def test_admin_pages_forbidden_for_operator(client: TestClient, test_operator):
    login_client(client, test_operator["name"], test_operator["password"])
    for url in ("/admin/usage", "/admin/regen", "/admin/regen/estimate", "/admin/regen/status"):
        assert client.get(url, follow_redirects=False).status_code == 403, url
    token = extract_csrf(client.get("/upload").text)
    r = client.post("/admin/regen/start", data={"csrf_token": token, "confirm": "1", "stage": "1"},
                    headers={"Accept": "application/json"})
    assert r.status_code == 403
    r = client.post("/admin/regen/stop", data={"csrf_token": token}, headers={"Accept": "application/json"})
    assert r.status_code == 403


def _make_group(op_id: int, uploader: int, n: int, stage: int = 1) -> list:
    ids = []
    for i in range(n):
        chat_id = save_chat(op_id, f"Клиент{i}_{time.time()}", f"c{i}.pdf", 2, 1,
                            {"transcript": f"[10:00] Клиент: привет {i}\n[10:01] Я: привет"})
        ids.append(save_analysis(chat_id, op_id, 2, 2, {}, {}, {}, stage=stage, uploaded_by=uploader,
                                 batch_id=tbatch(op_id, uploader, stage)))
    return ids


def test_estimate_uses_current_model_not_old_cheap_runs(monkeypatch):
    """Старые прогоны на дешёвой модели цену не занижают; на нынешней мало прогонов — по её ценам, приблизительно."""
    from app.services.llm_usage import avg_cost_now
    row = lambda i, model, out: {"id": i, "model": model, "output_tokens": out, "run_id": f"r{i}", "ok": 1}
    old = [row(i, "claude-sonnet-5-5", 100_000) for i in range(1, 11)]
    new = [row(i, "claude-opus-5-5", 200_000) for i in range(11, 14)]
    assert avg_cost_now(old + new, "claude-opus-5-5") == (pytest.approx(4.0), 3, True)       # 200 тыс. × 20 $/млн
    assert avg_cost_now(old + new[:2], "claude-opus-5-5") == (pytest.approx(2.0), 10, False)  # токены старых × новая цена
    assert avg_cost_now(new[:2], "claude-opus-5-5")[0] is None and avg_cost_now(old, "нет такой")[0] is None


def test_regen_estimate(admin_client: TestClient, test_operator, clean_usage, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    from app.services.llm_usage import ROUGH_RUN_COST
    uploader = get_user_by_username("admin")["id"]
    _make_group(test_operator["id"], uploader, 3, stage=1)
    op = test_operator["id"]
    r = admin_client.get(f"/admin/regen/estimate?stage=1&ops={op}&what=both")
    e = r.json()
    assert r.status_code == 200
    assert (e["chats"], e["groups"], e["items"]) == (3, 1, 4)
    assert e["approx"] is True   # истории нет — грубая прикидка
    assert e["cost"] == pytest.approx(round(3 * ROUGH_RUN_COST["analysis"] + ROUGH_RUN_COST["group"], 2))
    assert any(o["id"] == op and o["n"] == 3 for o in e["operators"])
    assert admin_client.get(f"/admin/regen/estimate?stage=1&ops={op}&what=groups").json()["items"] == 1

    # Три прогона разбора в учёте — оценка по средней, без «примерно» для разборов
    for i, out in enumerate((100_000, 200_000, 300_000)):
        add_llm_usage(model="claude-sonnet-5-5", purpose="analysis", stage=1, output_tokens=out, run_id=f"run{i}")
    e = admin_client.get(f"/admin/regen/estimate?stage=1&ops={op}&what=chats").json()
    assert e["approx"] is False and e["parts"]["analysis"]["from_history"] is True
    assert e["cost"] == pytest.approx(3 * 2.0)   # средний прогон $2 (200 тыс. выхода × $10/млн)


def test_regen_start_processes_items_and_backs_up(admin_client: TestClient, test_operator, monkeypatch, tmp_path):
    import threading
    from app import regen
    from app.routers import admin_ai
    from app.db import get_llm_qualitative, save_llm_qualitative, save_group_summary
    uploader = get_user_by_username("admin")["id"]
    ids = _make_group(test_operator["id"], uploader, 3, stage=1)
    op = test_operator["id"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(admin_ai, "REGEN_BACKUP_DIR", tmp_path / "backups")
    gate = threading.Event()
    calls = {"single": [], "group": []}

    def fake_single(aid, transcript, client_name, model, stage=2):
        gate.wait(5)
        calls["single"].append(aid)
        save_llm_qualitative(aid, "разбор", model, data={"scores": {}})

    def fake_group(op_id, rows, model, stage=2, scope="all"):
        calls["group"].append((op_id, stage, scope, [r["id"] for r in rows]))
        save_group_summary(op_id, stage, scope, "сводка", model, len(rows))

    monkeypatch.setattr(admin_ai, "_gen_single_worker", fake_single)
    monkeypatch.setattr(admin_ai, "_gen_group_worker", fake_group)
    token = extract_csrf(admin_client.get("/admin/regen").text)
    form = {"csrf_token": token, "stage": "1", "ops": str(op), "what": "both"}
    hdr = {"Accept": "application/json"}

    assert admin_client.post("/admin/regen/start", data=form, headers=hdr).status_code == 400   # без подтверждения
    r = admin_client.post("/admin/regen/start", data={**form, "confirm": "1"}, headers=hdr)
    assert r.status_code == 200, r.text
    backup = r.json()["backup"]
    # Второй запуск, пока первый идёт, — отказ
    r2 = admin_client.post("/admin/regen/start", data={**form, "confirm": "1"}, headers=hdr)
    assert r2.status_code == 409 and "уже идёт" in r2.json()["error"]
    st = admin_client.get("/admin/regen/status").json()
    assert st["running"] and st["total"] == 4 and st["started_at"]
    gate.set()
    for _ in range(100):
        st = admin_client.get("/admin/regen/status").json()
        if not st["running"]:
            break
        time.sleep(0.05)
    assert not st["running"] and st["finished_at"]
    assert st["done"] == 4 and st["error_count"] == 0, st["errors"]
    assert sorted(calls["single"]) == sorted(ids)
    # Сводка — после разборов, тем же scope, что у отчёта (scope загрузки)
    assert calls["group"] == [(op, 1, tscope(op, uploader, 1), sorted(ids))]
    assert all(get_llm_qualitative(a)["status"] == "done" for a in ids)

    assert backup.startswith(str(tmp_path / "backups" / "before_regen_"))
    conn = sqlite3.connect(backup)
    assert conn.execute("SELECT COUNT(*) FROM analyses WHERE id IN (%s)" % ",".join(map(str, ids))).fetchone()[0] == 3
    conn.close()
    assert not regen.is_running()


def test_regen_stop_and_errors(admin_client: TestClient, test_operator, monkeypatch, tmp_path):
    import threading
    from app import regen
    from app.routers import admin_ai
    from app.db import save_llm_status
    uploader = get_user_by_username("admin")["id"]
    _make_group(test_operator["id"], uploader, 6, stage=1)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(admin_ai, "REGEN_BACKUP_DIR", tmp_path)
    gate = threading.Event()
    seen = []

    def failing_single(aid, transcript, client_name, model, stage=2):
        seen.append(aid)
        if len(seen) > 1:   # первый идёт один (прогрев кэша промпта), остальные ждут на воротах
            gate.wait(5)
        save_llm_status(aid, "error", "API вернул ошибку 529")

    monkeypatch.setattr(admin_ai, "_gen_single_worker", failing_single)
    token = extract_csrf(admin_client.get("/admin/regen").text)
    hdr = {"Accept": "application/json"}
    r = admin_client.post("/admin/regen/start", headers=hdr, data={
        "csrf_token": token, "stage": "1", "ops": str(test_operator["id"]), "what": "chats", "confirm": "1"})
    assert r.status_code == 200, r.text
    for _ in range(100):
        if len(seen) >= 1 + regen.MAX_WORKERS:
            break
        time.sleep(0.02)
    assert admin_client.post("/admin/regen/stop", data={"csrf_token": token}, headers=hdr).status_code == 200
    gate.set()
    for _ in range(100):
        st = regen.status()
        if not st["running"]:
            break
        time.sleep(0.05)
    # Первый (прогрев) и начатые три доработали, остальные два не начались
    assert st["stopped"] and st["done"] == 1 + regen.MAX_WORKERS == len(seen) and st["total"] == 6
    assert st["error_count"] == 4 and "529" in st["errors"][0]["error"]


def test_no_api_key_is_not_an_api_call(monkeypatch, clean_usage):
    """Нет ключа — до API не дошли: строки «неудачный вызов» быть не должно."""
    import app.services.llm_analysis as L
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(L.LLMConfigError):
        L._call_claude("s", "u")
    assert _usage_rows() == []


def test_avg_run_cost_skips_failed_runs():
    from app.services.llm_usage import avg_run_cost
    base = {"model": "claude-sonnet-5-5", "input_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0}
    rows = [
        {**base, "id": 1, "run_id": "good", "ok": 0, "output_tokens": 0},        # повтор после 529
        {**base, "id": 2, "run_id": "good", "ok": 1, "output_tokens": 100_000},
        {**base, "id": 3, "run_id": "dead", "ok": 0, "output_tokens": 0},        # разбор так и не прошёл
        {**base, "id": 4, "run_id": "dead", "ok": 0, "output_tokens": 0},
    ]
    avg, n = avg_run_cost(rows)
    assert n == 1 and avg == pytest.approx(1.0)


def test_bound_admin_forbidden(client: TestClient, test_operator):
    """Админ, привязанный к оператору, видит только свои загрузки — расходы и перегенерация закрыты."""
    name = f"bound_admin_{time.time()}"
    create_user(name, "bound-admin-pass-ok", role="admin", operator_id=test_operator["id"])
    login_client(client, name, "bound-admin-pass-ok")
    for url in ("/admin/usage", "/admin/regen", "/admin/regen/estimate", "/admin/regen/status"):
        assert client.get(url, follow_redirects=False).status_code == 403, url
    token = extract_csrf(client.get("/upload").text)
    r = client.post("/admin/regen/start", data={"csrf_token": token, "confirm": "1", "stage": "1"},
                    headers={"Accept": "application/json"})
    assert r.status_code == 403


def test_regen_db_lock_and_stale_heartbeat():
    """Слот задачи — в БД: второй захват (хоть из другого воркера) отказан, мёртвый владелец освобождает слот."""
    from app import regen
    t1 = regen.claim({"stage": 1, "what": "x", "started_by": "a"}, 5)
    try:
        assert t1
        assert regen.claim({"stage": 1}, 5) is None
        st = regen.status()
        assert st["running"] and st["total"] == 5 and not st["interrupted"]
        # Стоп через БД: флаг видит владелец по своему token
        assert regen.request_stop() and regen._stop_requested(t1)
        assert regen.status()["stopping"]
        # Пульс устарел — процесс-владелец умер (перезапуск сервиса)
        conn = get_conn()
        conn.execute("UPDATE regen_jobs SET updated_at = '2000-01-01T00:00:00' WHERE id = 1")
        conn.commit()
        conn.close()
        st = regen.status()
        assert not st["running"] and st["interrupted"] and st["current"] == []
        assert not regen.request_stop()
        t2 = regen.claim({"stage": 2}, 1)
        assert t2 and t2 != t1
        # Старый владелец, если вдруг ожил, видит перехват как «стоп» и строку не портит
        assert regen._stop_requested(t1)
        regen._update(t1, done=99)
        assert regen.status()["done"] == 0
        regen._update(t2, running=0, result="done", finished_at=regen._now())
    finally:
        conn = get_conn()
        conn.execute("UPDATE regen_jobs SET running = 0 WHERE id = 1")
        conn.commit()
        conn.close()
    assert not regen.is_running()


def test_regen_skips_items_running_elsewhere(admin_client: TestClient, test_operator, monkeypatch, tmp_path):
    """Переписку уже разбирает кнопка/авторазбор (свежий 'running' в БД) — массовая её пропускает."""
    from app import regen
    from app.routers import admin_ai
    from app.db import save_llm_status, get_llm_qualitative, save_llm_qualitative
    uploader = get_user_by_username("admin")["id"]
    a1, a2 = _make_group(test_operator["id"], uploader, 2, stage=1)
    save_llm_status(a1, "running")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(admin_ai, "REGEN_BACKUP_DIR", tmp_path)
    seen = []

    def fake_single(aid, transcript, client_name, model, stage=2):
        seen.append(aid)
        save_llm_qualitative(aid, "разбор", model)

    monkeypatch.setattr(admin_ai, "_gen_single_worker", fake_single)
    token = extract_csrf(admin_client.get("/admin/regen").text)
    r = admin_client.post("/admin/regen/start", headers={"Accept": "application/json"}, data={
        "csrf_token": token, "stage": "1", "ops": str(test_operator["id"]), "what": "chats", "confirm": "1"})
    assert r.status_code == 200, r.text
    for _ in range(100):
        st = regen.status()
        if not st["running"]:
            break
        time.sleep(0.05)
    assert seen == [a2]
    assert st["done"] == 2 and st["error_count"] == 1 and "пропущено" in st["errors"][0]["error"]
    assert get_llm_qualitative(a1)["status"] == "running"   # чужой разбор не тронут


def test_sonnet_5_5_cache_read_price():
    # Скилл claude-api: Sonnet 5.5 — те же цены, что у Sonnet 5, кроме чтения кэша: 0.10 $ за 1 млн
    from app.services.llm_usage import PRICES_PER_MTOK
    assert PRICES_PER_MTOK["claude-sonnet-5-5"]["cache_read"] == pytest.approx(0.10)
    assert PRICES_PER_MTOK["claude-sonnet-5"]["cache_read"] == pytest.approx(0.20)


def test_usage_report_cache_share():
    from app.services.llm_usage import usage_report
    now = datetime(2026, 11, 20, 12, 0)
    base = {"model": "claude-sonnet-5-5", "operator_id": 1, "operator_name": "Аня", "output_tokens": 0, "ok": 1}
    rows = [
        {**base, "id": 1, "created_at": "2026-11-20T10:00:00", "purpose": "analysis", "run_id": "a",
         "input_tokens": 100, "cache_creation_tokens": 300, "cache_read_tokens": 600},
        {**base, "id": 2, "created_at": "2026-11-20T10:01:00", "purpose": "group", "run_id": "b",
         "input_tokens": 50, "cache_creation_tokens": 0, "cache_read_tokens": 0},
        {**base, "id": 3, "created_at": "2026-11-20T10:02:00", "purpose": "qa", "run_id": "c",
         "input_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0},
    ]
    by = {p["purpose"]: p for p in usage_report(rows, now)["by_purpose"]}
    assert by["analysis"]["cache_pct"] == 60     # 600 из 100 + 300 + 600
    assert by["group"]["cache_pct"] == 0
    assert by["qa"]["cache_pct"] is None         # входа не было — доли нет
