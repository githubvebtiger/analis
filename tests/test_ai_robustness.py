"""Устойчивость ИИ-части: прошлый разбор при неудачной перегенерации, повторы к API, захват в БД
от двойного запуска из разных воркеров, прогрев кэша в массовой перегенерации, опрос статуса
только изменившихся блоков. Реальный API не вызывается."""
import json
import re
import threading
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import jobs
from app.db import (
    get_analyses_for_operator, get_analysis_by_id,
    claim_group_running, claim_llm_running, clear_stale_llm_running, create_user, get_conn,
    get_group_summary, get_llm_qualitative, get_operator_overall_stats, get_user_by_username,
    save_analysis, save_chat, save_group_status, save_group_summary, save_llm_qualitative, save_llm_status,
)
from app.main import app
from app.services import ai_jobs, report_view
from app.services.llm_analysis import LLMCallError
from tests.conftest import tbatch, tscope, login_client

TRANSCRIPT = ("Переписка: Оператор ↔ Собеседник\n"
              "[10.10 10:00] Собеседник: Привет, чем занимаешься по жизни?\n"
              "[10.10 10:01] Оператор: Работаю, торгую понемногу на бирже\n")
GROUP_MD = ("**Общий уровень группы: 7.5 / 10.** Ровно.\n\n### Общий вердикт по группе\nГруппа рабочая.\n"
            "- Получается: тёплый тон.\n- Мешает: скепсис к собеседнику.\nГлавный резерв роста: довод по сути.\n")


def _data(overall=7, strength="Тёплый тон без давления"):
    ph = lambda st: {"status": st, "summary": "", "wins": [], "fails": []}
    return {"overall": overall, "continuation_chance": 6, "verdict": "Нормально.",
            "scores": {"emotion": 7, "human": 7, "reactions": 7, "balance": 7, "finale": 7},
            "strengths": [strength], "weaknesses": ["Длинные сообщения"],
            "phases": {"reached": 2, "f2": ph("achieved"), "f3": ph("not_reached"), "f4": ph("not_reached")}}


def _set_json(aid, payload):
    conn = get_conn()
    conn.execute("UPDATE analyses SET llm_qualitative_json = ? WHERE id = ?",
                 (json.dumps(payload, ensure_ascii=False) if payload is not None else None, aid))
    conn.commit()
    conn.close()


def _add_chat(op_id, uid, name):
    chat_id = save_chat(op_id, f"{name}_{time.time()}", f"{name}.pdf", 2, 1, {"transcript": TRANSCRIPT})
    return save_analysis(chat_id, op_id, 2, 2, {"median": 60, "n": 1, "chars_op": 10, "chars_cl": 10}, {}, {},
                         full_analysis={"results": [{"chat": {"client_name": name}, "qualitative": {},
                                                     "metrics": {"median_response_seconds": 60, "min_response_seconds": 30,
                                                                 "max_response_seconds": 90, "n_response": 1,
                                                                 "chars_operator": 10, "chars_client": 10,
                                                                 "ratio_operator_over_client": 1.0}}]},
                         stage=2, uploaded_by=uid, batch_id=tbatch(op_id, uid))


@pytest.fixture
def grp(test_operator):
    """Группа продажника из двух переписок, загруженных оператором (админ нужен, иначе /login ведёт на /setup)."""
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    uid = get_user_by_username(test_operator["name"])["id"]
    op = test_operator["id"]
    ids = [_add_chat(op, uid, "Анна"), _add_chat(op, uid, "Борис")]
    c = login_client(TestClient(app), test_operator["name"], test_operator["password"])
    return {"ids": ids, "op": op, "uid": uid, "scope": tscope(op, uid), "c": c,
            "csrf": {"X-CSRF-Token": c.cookies.get("csrf_token")}}


def _status(grp, aid=None):
    return grp["c"].get(f"/analysis/{aid or grp['ids'][0]}/ai-status").json()


# ── 1. Неудачная перегенерация не стирает прошлый разбор ─────────────────────

def test_status_keeps_previous_result(grp):
    aid = grp["ids"][0]
    save_llm_qualitative(aid, "## прошлый", "m", data=_data(8))
    save_llm_status(aid, "running")
    q = get_llm_qualitative(aid)
    assert q["md"] == "## прошлый" and q["data"]["overall"] == 8 and q["status"] == "running" and q["status_at"]
    created = q["created_at"]
    save_llm_status(aid, "error", "API вернул ошибку 529")
    q = get_llm_qualitative(aid)
    assert (q["md"], q["status"], q["error"], q["created_at"]) == ("## прошлый", "error", "API вернул ошибку 529", created)
    # Средний балл ИИ считает прошлый результат
    st = get_operator_overall_stats(grp["op"], uploaded_by=grp["uid"])
    assert st["n_ai_scores"] == 1 and st["avg_ai_score"] == 8
    # Успешный разбор снимает статус
    save_llm_qualitative(aid, "## новый", "m", data=_data(6))
    q = get_llm_qualitative(aid)
    assert q["status"] == "done" and not q.get("error") and "status_at" not in q and q["md"] == "## новый"


def test_panel_shows_previous_result_with_marks(grp):
    a0, a1 = grp["ids"]
    save_llm_qualitative(a0, "## прошлый", "m", data=_data())
    save_llm_status(a0, "running")
    j = _status(grp)
    panel = j["panels"][str(a0)]
    assert "Разбор обновляется" in panel and "Тёплый тон без давления" in panel and j["running"]
    page = grp["c"].get(f"/analysis/{a0}").text
    assert "Разбор обновляется" in page and "startPoll();" in page   # страница опрашивает статус

    save_llm_status(a0, "error", "API вернул ошибку 529")
    j = _status(grp)
    panel = j["panels"][str(a0)]
    assert "Не удалось обновить разбор. API вернул ошибку 529. Показан прошлый разбор." in panel and "Тёплый тон без давления" in panel
    assert not j["running"]

    # Без прошлого разбора — как раньше
    save_llm_status(a1, "running")
    assert "ИИ разбирает переписку" in _status(grp)["panels"][str(a1)]
    save_llm_status(a1, "error", "сбой")
    assert "Разбор не получился. Сбой." in _status(grp)["panels"][str(a1)]

    # Зависший 'running' (процесс умер) не крутит спиннер вечно, прошлый разбор на месте
    q = get_llm_qualitative(a0)
    _set_json(a0, {**q, "status": "running", "status_at": (datetime.now() - timedelta(hours=2)).isoformat()})
    j = _status(grp)
    assert "Не удалось обновить разбор. Разбор прервался" in j["panels"][str(a0)] and not j["running"]


def test_group_shows_previous_summary_while_refreshing_or_failed(grp):
    a0, a1 = grp["ids"]
    for a in grp["ids"]:
        save_llm_qualitative(a, "## разбор", "m", data=_data())
    save_group_summary(grp["op"], 2, grp["scope"], GROUP_MD, "m", 2)
    done_at = get_group_summary(grp["op"], 2, grp["scope"])["created_at"]
    assert claim_group_running(grp["op"], 2, grp["scope"])
    j = _status(grp)
    assert "Сводка обновляется" in j["group"] and "Группа рабочая." in j["group"] and j["running"]

    save_group_status(grp["op"], 2, grp["scope"], "error", "сбой API")
    j = _status(grp)
    assert "Не удалось обновить сводку. Сбой API. Показана прошлая сводка." in j["group"] and "Группа рабочая." in j["group"]
    assert "Сводка не собралась" not in j["group"] and not j["running"]
    # Дата — самой сводки, а не статуса
    gs = get_group_summary(grp["op"], 2, grp["scope"])
    assert gs["created_at"] != done_at
    assert report_view._group_meta(gs, grp["op"], 2, grp["scope"])[0]["created_at"] == done_at
    assert "Не удалось обновить сводку. Сбой API. Показана прошлая сводка." in grp["c"].get(f"/analysis/{a0}").text


def test_export_uses_previous_result_after_failed_regen(grp):
    a0, a1 = grp["ids"]
    save_llm_qualitative(a0, "## прошлый", "m", data=_data(strength="Особая сильная сторона"))
    save_llm_status(a0, "error", "сбой")
    body = grp["c"].get(f"/analysis/{a0}/export").text
    assert "Особая сильная сторона" in body and "Разбор не сохранился" not in body


# ── 4. Захват в БД: второй клик из другого процесса не запускает дубль ───────

def test_claim_keeps_md_and_rejects_fresh_running(grp):
    aid = grp["ids"][0]
    save_llm_qualitative(aid, "## прошлый", "m", data=_data())
    assert claim_llm_running(aid)
    assert not claim_llm_running(aid)          # свежий 'running' — уже идёт
    q = get_llm_qualitative(aid)
    assert q["md"] == "## прошлый" and q["status"] == "running"
    _set_json(aid, {**q, "status_at": (datetime.now() - timedelta(hours=1)).isoformat()})
    assert claim_llm_running(aid)              # зависший — перехватываем
    assert get_llm_qualitative(aid)["md"] == "## прошлый"


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "start", lambda key, fn, *a, **k: (calls.append((key, a)) if not key.startswith("outcome") else None) or True)
    return calls


def test_buttons_do_not_start_duplicates(grp, started):
    a0, a1 = grp["ids"]
    c, csrf = grp["c"], grp["csrf"]
    for a in grp["ids"]:
        save_llm_qualitative(a, "## прошлый", "m", data=_data())
    # Переписку уже разбирает другой воркер gunicorn ('running' в БД, в этом процессе задачи нет)
    assert claim_llm_running(a0)
    c.post(f"/analysis/{a0}/qualitative", headers=csrf, follow_redirects=False)
    assert started == []
    c.post(f"/analysis/{a1}/qualitative", headers=csrf, follow_redirects=False)
    assert [k for k, _ in started] == [f"single-{a1}"]
    q = get_llm_qualitative(a1)
    assert q["status"] == "running" and q["md"] == "## прошлый"

    started.clear()
    assert claim_group_running(grp["op"], 2, grp["scope"])
    c.post(f"/analysis/{a0}/summary", headers=csrf, follow_redirects=False)
    c.post(f"/analysis/{a0}/ai-report", headers=csrf, follow_redirects=False)
    assert started == []
    save_group_status(grp["op"], 2, grp["scope"], "error", "сбой")
    c.post(f"/analysis/{a0}/summary", headers=csrf, follow_redirects=False)
    assert [k for k, _ in started] == [f"group-{grp['op']}-2-{grp['scope']}"]

    # «Пересоздать отчёт»: свежие 'running' переписок не захватываются, сводка — захвачена
    started.clear()
    save_group_status(grp["op"], 2, grp["scope"], "error", "сбой")
    save_llm_qualitative(a1, "## прошлый", "m", data=_data())
    c.post(f"/analysis/{a0}/ai-report", headers=csrf, follow_redirects=False)
    (key, args), = started
    assert key == f"report-{grp['op']}-2-{grp['scope']}"
    assert args[-2] == {a1} and args[-1] is True     # a0 занят другим воркером
    assert get_group_summary(grp["op"], 2, grp["scope"])["status"] == "running"


def test_auto_report_after_upload_claims_in_db(client, test_operator, create_telegram_json, monkeypatch, started):
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    c = login_client(client, test_operator["name"], test_operator["password"])
    csrf = {"X-CSRF-Token": c.cookies.get("csrf_token")}

    def upload(*names):
        files = [("files", (f"{n}.json", create_telegram_json(n).read_bytes(), "application/json")) for n in names]
        r = c.post("/analyze", files=files, headers=csrf, follow_redirects=False,
                   data={"operator_name": test_operator["name"], "stage": "2"})
        assert r.status_code == 303, r.text

    upload("Авто1", "Авто2")
    (key, args), = started
    ids = {a["id"] for a in get_analyses_for_operator(test_operator["id"], 50)}
    assert key.startswith(f"report-{test_operator['id']}-2-") and args[-2] == ids and args[-1] is True
    assert all(get_llm_qualitative(a)["status"] == "running" for a in ids)
    # Вторая загрузка, пока первая «идёт» в другом процессе: занятые не трогаем, сводку не перехватываем
    started.clear()
    upload("Авто3")
    (key, args), = started
    new = {a["id"] for a in get_analyses_for_operator(test_operator["id"], 50)} - ids
    assert args[-2] == new and args[-1] is False


def test_clear_stale_respects_age(grp, test_operator):
    a0, a1 = grp["ids"]
    uid = grp["uid"]
    a2, a3 = _add_chat(grp["op"], uid, "Вера"), _add_chat(grp["op"], uid, "Гоша")
    old = (datetime.now() - timedelta(hours=1)).isoformat()
    save_llm_qualitative(a0, "## свежий", "m", data=_data())
    save_llm_status(a0, "running")                                         # свежий — может быть живой сосед
    _set_json(a1, {"md": "## прошлый", "data": _data(), "created_at": old, "status": "running", "status_at": old})
    _set_json(a2, {"status": "running", "error": None, "created_at": old})  # старый формат «только статус»
    _set_json(a3, {"status": "running"})                                    # без метки времени — устаревший
    clear_stale_llm_running()
    assert get_llm_qualitative(a0)["status"] == "running"
    q1 = get_llm_qualitative(a1)
    assert q1["status"] == "error" and "прервался" in q1["error"] and q1["md"] == "## прошлый"
    assert get_llm_qualitative(a2)["status"] == "error" and get_llm_qualitative(a3)["status"] == "error"

    # Сводки: свежий 'running' не трогаем, старый — завершаем
    save_group_status(grp["op"], 2, grp["scope"], "running")
    save_group_status(grp["op"], 1, grp["scope"], "running")
    conn = get_conn()
    conn.execute("UPDATE llm_group_summaries SET created_at = ? WHERE operator_id = ? AND stage = 1", (old, grp["op"]))
    conn.commit()
    conn.close()
    clear_stale_llm_running()
    assert get_group_summary(grp["op"], 2, grp["scope"])["status"] == "running"
    assert get_group_summary(grp["op"], 1, grp["scope"])["status"] == "error"


# ── 3. Сводка через «ИИ-отчёт» проверяет цитаты, как кнопка «Сводка» ────────

REAL = "Пример (Анна): собеседник: «Привет, чем занимаешься по жизни?» → оператор: «Работаю, торгую понемногу на бирже» → лучше: «Работаю, а ты?»"
FAKE = "Пример (Борис): собеседник: «Я миллионер из Монако» → оператор: «Круто» → лучше: «Ого»"


def test_report_path_drops_unverified_examples(grp, monkeypatch):
    a0, a1 = grp["ids"]
    save_llm_qualitative(a1, "## старый Бориса", "m", data=_data())
    analyzed = []

    def fake_analyze(transcript, name, stage, volume=None, script=None):
        analyzed.append(name)
        return "## новый", _data()

    got = {}

    def fake_summary(items, stage):
        got["items"] = items
        return "1. **Совет — один.** Пояснение.\n" + REAL + "\n2. **Ещё.** Пояснение.\n" + FAKE

    monkeypatch.setattr(ai_jobs, "analyze_single", fake_analyze)
    monkeypatch.setattr(ai_jobs, "summarize_group", fake_summary)
    rows = ai_jobs._scope_rows(grp["op"], 2, grp["scope"])
    # a1 сейчас разбирает другой воркер — его не трогаем, в сводку идёт прошлый разбор
    assert claim_llm_running(a0) and claim_llm_running(a1) and claim_group_running(grp["op"], 2, grp["scope"])
    ai_jobs._gen_report_once(grp["op"], rows, "m", True, 2, grp["scope"], {a0}, True)
    assert len(analyzed) == 1 and len(got["items"]) == 2
    gs = get_group_summary(grp["op"], 2, grp["scope"])
    assert gs["status"] == "done" and "Работаю, а ты?" in gs["content_md"] and "Монако" not in gs["content_md"]
    assert get_llm_qualitative(a0)["status"] == "done" and get_llm_qualitative(a1)["status"] == "running"


def test_report_path_failed_chat_keeps_previous_and_summary_uses_it(grp, monkeypatch):
    a0, a1 = grp["ids"]
    for a in grp["ids"]:
        save_llm_qualitative(a, "## прошлый", "m", data=_data())

    def failing(*a, **k):
        raise LLMCallError("API вернул ошибку 529")

    monkeypatch.setattr(ai_jobs, "analyze_single", failing)
    monkeypatch.setattr(ai_jobs, "summarize_group", lambda items, stage: f"сводка по {len(items)}")
    assert claim_llm_running(a0) and claim_group_running(grp["op"], 2, grp["scope"])
    ai_jobs._gen_report_once(grp["op"], ai_jobs._scope_rows(grp["op"], 2, grp["scope"]), "m", True, 2, grp["scope"], {a0}, True)
    q = get_llm_qualitative(a0)
    assert q["status"] == "error" and q["md"] == "## прошлый"
    assert get_group_summary(grp["op"], 2, grp["scope"])["content_md"] == "сводка по 2"


# ── 2. Повторы к API ─────────────────────────────────────────────────────────

def _api(monkeypatch, responses):
    """Подменный httpx.Client: dict — 200, (код, текст[, заголовки]) — ошибка, Exception — сбой."""
    import httpx
    from app.services import llm_analysis as L
    sent, pauses = [], []

    class Resp:
        def __init__(self, code, body, headers=None):
            self.status_code, self._b, self.headers = code, body, headers or {}
            self.text = body if isinstance(body, str) else json.dumps(body)
        def json(self):
            return self._b

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            sent.append(json)
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return Resp(*r) if isinstance(r, tuple) else Resp(200, r)

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(L, "_headers", lambda: {})
    monkeypatch.setattr(L, "_sleep", pauses.append)
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    return L, sent, pauses


OK = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ответ"}],
      "usage": {"input_tokens": 10, "output_tokens": 5}}


def _usage_rows():
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM llm_usage ORDER BY id").fetchall()]
    conn.close()
    return rows


def test_retry_on_529_then_success_records_usage_once(monkeypatch):
    conn = get_conn()
    conn.execute("DELETE FROM llm_usage")
    conn.commit()
    conn.close()
    L, sent, pauses = _api(monkeypatch, [(529, "overloaded", {"retry-after": "3"}), OK])
    assert L._call_claude("s", "u") == "ответ"
    assert len(sent) == 2 and pauses == [3.0]     # retry-after важнее короткой паузы
    rows = _usage_rows()
    assert [r["ok"] for r in rows] == [0, 1] and rows[1]["input_tokens"] == 10   # успех — ровно одна строка


def test_retry_after_capped_and_connection_errors_retried(monkeypatch):
    import httpx
    L, sent, pauses = _api(monkeypatch, [(429, "rate", {"retry-after": "1000"}), httpx.ConnectError("refused"),
                                         httpx.ConnectTimeout("slow connect"), OK])
    assert L._call_claude("s", "u") == "ответ"
    assert len(sent) == 4 and pauses[0] == L.RETRY_AFTER_MAX and len(pauses) == 3


def test_sent_request_not_retried(monkeypatch):
    """Таймаут чтения и обрыв посреди ответа: запрос уже ушёл и оплачен — повтор был бы вторым платным."""
    import httpx
    for err in (httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("dropped")):
        L, sent, pauses = _api(monkeypatch, [err, OK])
        with pytest.raises(L.LLMCallError):
            L._call_claude("s", "u")
        assert len(sent) == 1 and pauses == []


def test_no_retry_on_400(monkeypatch):
    L, sent, pauses = _api(monkeypatch, [(400, "bad request"), OK])
    with pytest.raises(L.LLMCallError, match="отклонил запрос"):
        L._call_claude("s", "u")
    assert len(sent) == 1 and pauses == []


def test_retries_exhausted_raise(monkeypatch):
    L, sent, pauses = _api(monkeypatch, [(503, "unavailable")] * 4 + [OK])
    with pytest.raises(L.LLMCallError, match="перегружен"):
        L._call_claude_structured("s", "u", {"name": "t", "input_schema": {"type": "object", "properties": {}}})
    assert len(sent) == 1 + len(L.RETRY_DELAYS) == 4
    # Экспоненциальные паузы с джиттером ±25%
    assert [lo * 0.75 <= p <= lo * 1.25 for p, lo in zip(pauses, L.RETRY_DELAYS)] == [True] * 3


# ── 5. Прогрев кэша: первый элемент вида идёт один ──────────────────────────

def test_regen_first_item_of_each_kind_runs_alone():
    from app import regen
    token = regen.claim({"stage": 2, "what": "test", "started_by": "test"}, 5)
    assert token
    log, lock = [], threading.Lock()

    def run_item(item):
        with lock:
            log.append(("start", item["label"], time.monotonic()))
        time.sleep(0.4)   # 0.05 хватало мало: на загруженном CI-раннере старты
                          # и концы ложились на один тик — max(start) == min(end)
        with lock:
            log.append(("end", item["label"], time.monotonic()))

    items = [{"kind": "chat", "stage": 2, "label": f"c{i}"} for i in range(4)]
    groups = [{"kind": "group", "stage": 2, "label": "g0"}]
    regen._run(token, [items, groups], run_item)
    at = lambda kind, label: next(t for k, l, t in log if k == kind and l == label)
    assert log[0][:2] == ("start", "c0")
    rest = [f"c{i}" for i in (1, 2, 3)]
    assert all(at("start", l) >= at("end", "c0") for l in rest)
    # Остальные — параллельно (MAX_WORKERS = 3): все начались до конца первого из них
    assert max(at("start", l) for l in rest) < min(at("end", l) for l in rest)
    st = regen.status()
    assert st["done"] == 5 and not st["running"] and st["result"] == "done"


# ── 7. Опрос статуса: только изменившиеся блоки, без запросов на каждую переписку ──

def test_ai_status_sends_only_changed_blocks(grp, monkeypatch):
    a0, a1 = grp["ids"]
    for a in grp["ids"]:
        save_llm_qualitative(a, "## разбор", "m", data=_data())
    save_group_summary(grp["op"], 2, grp["scope"], GROUP_MD, "m", 2)
    c, csrf = grp["c"], grp["csrf"]
    page = c.get(f"/analysis/{a0}").text
    vers = dict(re.findall(r'data-ai-panel="(\d+)" data-ai-ver="([0-9a-f]+)"', page))
    gver = re.search(r'id="ai-group" data-ai-ver="([0-9a-f]+)"', page).group(1)
    assert set(vers) == {str(a0), str(a1)}

    # N+1 нет: разбор и текст переписки по одной при опросе не читаются
    for mod in (report_view, ai_jobs):
        monkeypatch.setattr(mod, "get_llm_qualitative", lambda *a: pytest.fail("N+1: get_llm_qualitative"))
        monkeypatch.setattr(mod, "get_chat_transcript", lambda *a: pytest.fail("N+1: get_chat_transcript"))
    url = f"/analysis/{a0}/ai-status"
    j = c.post(url, json={"have": vers, "group": gver}, headers=csrf).json()
    assert j["panels"] == {} and j["group"] == "" and j["vers"] == vers and j["gver"] == gver

    save_llm_status(a1, "running")
    j = c.post(url, json={"have": vers, "group": gver}, headers=csrf).json()
    assert list(j["panels"]) == [str(a1)] and "Разбор обновляется" in j["panels"][str(a1)] and j["running"]
    assert j["vers"][str(a0)] == vers[str(a0)] and j["vers"][str(a1)] != vers[str(a1)]
    # Пульс (новый status_at) вид не меняет — панель не перерисовывается
    vers2 = j["vers"]
    q = json.loads(get_analysis_by_id(a1)["llm_qualitative_json"])
    _set_json(a1, {**q, "status_at": datetime.now().isoformat()})
    j = c.post(url, json={"have": vers2, "group": j["gver"]}, headers=csrf).json()
    assert j["panels"] == {} and j["group"] == ""

    # GET — как раньше: все панели и «Итог»
    j = c.get(url).json()
    assert set(j["panels"]) == {str(a0), str(a1)} and j["group"]


# ── Волна 2: владелец статуса, пульс, снятие своего 'running', версия «Итога» ──

def test_dead_owner_running_is_released_immediately(grp):
    import os
    from app import db
    a0, a1 = grp["ids"]
    now = datetime.now().isoformat()
    dead = f"{db._BOOT_ID}:999999:1"                        # процесса нет
    reused = f"{db._BOOT_ID}:{os.getpid()}:1"               # pid жив, но это другой процесс
    for aid, owner in ((a0, dead), (a1, reused)):
        _set_json(aid, {"md": "## прошлый", "data": _data(), "created_at": now,
                        "status": "running", "status_at": now, "owner": owner})
        assert db.owner_alive(owner) is False and db.llm_running_stale(get_llm_qualitative(aid))
    assert "Разбор прервался" in _status(grp)["panels"][str(a0)]
    assert claim_llm_running(a0)                            # кнопка после рестарта не отклоняется
    assert get_llm_qualitative(a0)["owner"] == db.PROCESS_OWNER and get_llm_qualitative(a0)["md"] == "## прошлый"
    assert not claim_llm_running(a0)                        # живой владелец (мы) — не перехватываем
    clear_stale_llm_running()                               # свежий, но владелец умер — снимаем на старте
    q1 = get_llm_qualitative(a1)
    assert q1["status"] == "error" and q1["md"] == "## прошлый" and "owner" not in q1
    assert get_llm_qualitative(a0)["status"] == "running"   # наш (живой) не трогаем

    # Сводка: то же, текст прошлой сводки сохраняется, дата — из истории
    save_group_summary(grp["op"], 2, grp["scope"], GROUP_MD, "m", 2)
    done_at = get_group_summary(grp["op"], 2, grp["scope"])["created_at"]
    conn = get_conn()
    conn.execute("UPDATE llm_group_summaries SET status = 'running', created_at = ?, owner = ? "
                 "WHERE operator_id = ? AND stage = 2 AND scope = ?", (now, dead, grp["op"], grp["scope"]))
    conn.commit()
    conn.close()
    gs = get_group_summary(grp["op"], 2, grp["scope"])
    meta, state, pending = report_view._group_meta(gs, grp["op"], 2, grp["scope"])
    assert (state, pending, meta["created_at"]) == ("done", "error", done_at)
    clear_stale_llm_running()
    gs = get_group_summary(grp["op"], 2, grp["scope"])
    assert gs["status"] == "error" and gs["content_md"] == GROUP_MD and "прервалась" in gs["error"]
    assert claim_group_running(grp["op"], 2, grp["scope"])
    assert not claim_group_running(grp["op"], 2, grp["scope"])


def test_owned_but_already_ready_releases_running(grp, monkeypatch):
    a0, a1 = grp["ids"]
    for a in grp["ids"]:
        save_llm_qualitative(a, "## готов", "m", data=_data())
    assert claim_llm_running(a0)
    monkeypatch.setattr(ai_jobs, "analyze_single", lambda *a, **k: pytest.fail("разбор уже готов"))
    items = ai_jobs._collect_items(grp["op"], ai_jobs._scope_rows(grp["op"], 2, grp["scope"]), "m", 2, grp["scope"],
                                own={a0})
    q = get_llm_qualitative(a0)
    assert len(items) == 2 and q["status"] == "done" and q["md"] == "## готов" and "status_at" not in q


def test_single_worker_pulses_while_running(grp, monkeypatch):
    aid = grp["ids"][0]
    monkeypatch.setattr(ai_jobs, "HEARTBEAT_EVERY", 0.02)
    seen = {}

    def slow(aid_, *a):
        old = (datetime.now() - timedelta(hours=1)).isoformat()
        _set_json(aid_, {"status": "running", "status_at": old})
        time.sleep(0.2)
        seen["at"] = get_llm_qualitative(aid_)["status_at"]
        save_llm_qualitative(aid_, "## новый", "m", data=_data())

    monkeypatch.setattr(ai_jobs, "_run_analyze_single", slow)
    ai_jobs._gen_single_worker(aid, TRANSCRIPT, "Анна", "m", 2)
    assert seen["at"] > (datetime.now() - timedelta(minutes=1)).isoformat()


def test_chat_status_change_does_not_rerender_group(grp):
    a0, a1 = grp["ids"]
    for a in grp["ids"]:
        save_llm_qualitative(a, "## разбор", "m", data=_data())
    save_group_summary(grp["op"], 2, grp["scope"], GROUP_MD, "m", 2)
    gver = _status(grp)["gver"]
    save_llm_status(a1, "running")
    j = grp["c"].post(f"/analysis/{a0}/ai-status", json={"have": {}, "group": gver}, headers=grp["csrf"]).json()
    assert j["gver"] == gver and j["group"] == "" and j["running"]
    save_llm_qualitative(a1, "## новый", "m", data=_data(5))   # новый результат — «Итог» обновится
    j = grp["c"].post(f"/analysis/{a0}/ai-status", json={"have": {}, "group": gver}, headers=grp["csrf"]).json()
    assert j["gver"] != gver and j["group"]
