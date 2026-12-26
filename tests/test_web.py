"""Web layer tests using FastAPI TestClient."""
import pytest
from fastapi.testclient import TestClient

from app.db import get_user_by_username, create_user, ensure_operator
from tests.conftest import extract_csrf, login_client


@pytest.fixture
def admin_client(client: TestClient):
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    return login_client(client, "admin", "admin-test-password-ok")


def _scope(aid: int) -> str:
    """scope сводки той загрузки, в которую входит переписка aid."""
    from app.db import get_analysis_by_id
    from app.groups import scope_of
    return scope_of(get_analysis_by_id(aid))


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_login_page(client: TestClient):
    r = client.get("/login")
    assert r.status_code == 200
    assert "Войти" in r.text or "login" in r.text.lower()
    assert extract_csrf(r.text)


def test_admin_requires_login(client: TestClient):
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code in (302, 401, 403, 307)


def test_create_and_delete_operator(admin_client: TestClient):
    page = admin_client.get("/admin/operators")
    token = extract_csrf(page.text)
    resp = admin_client.post(
        "/admin/operators",
        data={"name": "webtestop", "password": "pass1234567", "csrf_token": token},
    )
    assert resp.status_code in (200, 302, 303)

    page = admin_client.get("/admin")
    assert page.status_code == 200

    resp = admin_client.post("/admin/operators/999999/delete", follow_redirects=False,
                             data={"csrf_token": extract_csrf(page.text)})
    assert resp.status_code in (302, 303, 307, 403)


def test_upload_page_requires_login(client: TestClient):
    r = client.get("/upload", follow_redirects=False)
    assert r.status_code == 302
    assert "/login" in r.headers.get("location", "")


def test_analyze_requires_login(client: TestClient):
    r = client.post("/analyze", files={"files": ("x.pdf", b"%PDF-1.4", "application/pdf")},
                    follow_redirects=False)
    # без логина и/или CSRF — закрыто
    assert r.status_code in (302, 303, 401, 403)
    if r.status_code in (302, 303):
        assert "/login" in r.headers.get("location", "")


def test_view_analysis_requires_login(client: TestClient):
    r = client.get("/analysis/999999", follow_redirects=False)
    assert r.status_code == 302
    assert "/login" in r.headers.get("location", "")


def test_analyze_error_redirects_prg(client: TestClient, test_operator):
    login_client(client, test_operator["name"], test_operator["password"])
    page = client.get("/upload")
    token = extract_csrf(page.text)
    files = [("files", (f"f{i}.pdf", b"%PDF-1.4", "application/pdf")) for i in range(11)]
    r = client.post("/analyze", files=files, data={"csrf_token": token, "operator_name": test_operator["name"]},
                    follow_redirects=False)
    assert r.status_code in (303, 403)
    if r.status_code == 303:
        assert "/upload?error=" in r.headers.get("location", "")


def test_upload_shows_error_from_query(client: TestClient, test_operator):
    login_client(client, test_operator["name"], test_operator["password"])
    r = client.get("/upload?error=Проверка%20не%20пройдена")
    assert r.status_code == 200
    assert "Проверка не пройдена" in r.text


def test_csrf_rejects_bare_post(admin_client: TestClient):
    # TestClient хранит cookie, но без токена в теле POST должен отвалиться
    r = admin_client.post("/admin/operators", data={"name": "x", "password": "abcdefghij"},
                          follow_redirects=False)
    # cookie csrf is set; without matching form field → 403
    assert r.status_code in (403, 303, 302)


def test_reupload_skips_duplicates_and_adds_new(client: TestClient, test_operator):
    """Дозагрузка: уже загруженные файлы пропускаются, новые попадают в тот же отчёт."""
    from pathlib import Path
    from app.db import get_analyses_for_operator
    fx = sorted(Path(__file__).parent.glob("fixtures/vk_web/*.pdf"))
    a, b = fx[0].read_bytes(), fx[1].read_bytes()
    login_client(client, test_operator["name"], test_operator["password"])

    def upload(*blobs):
        token = extract_csrf(client.get("/upload").text)
        files = [("files", (f"chat{i}.pdf", blob, "application/pdf")) for i, blob in enumerate(blobs)]
        return client.post("/analyze", files=files, follow_redirects=False,
                           data={"csrf_token": token, "operator_name": test_operator["name"], "stage": "2"})

    r = upload(a)
    assert r.status_code == 303 and r.headers["location"].startswith("/analysis/")
    r = upload(a, b)
    loc = r.headers["location"]
    assert loc.startswith("/analysis/") and "skipped=1" in loc
    assert len(get_analyses_for_operator(test_operator["id"], 50)) == 2
    page = client.get(loc)
    assert "Пропущено файлов: 1" in page.text
    assert "Пропущено" not in client.get(loc.split("?")[0] + "?notice=взлом&skipped=abc").text
    assert test_operator["name"] in page.text and "Добавить переписки" in page.text
    r = upload(a, b)
    assert "/upload?error=" in r.headers["location"]


def test_group_qa_and_digest_pdf(client: TestClient, test_operator, monkeypatch):
    """Вопрос к ИИ по вердикту: ответ сохраняется, виден в отчёте и попадает в выдержку PDF."""
    import time
    from pathlib import Path
    import fitz
    from app.services import ai_jobs
    from app.db import get_analyses_for_operator, save_group_summary
    fx = sorted(Path(__file__).parent.glob("fixtures/vk_web/*.pdf"))
    login_client(client, test_operator["name"], test_operator["password"])
    token = extract_csrf(client.get("/upload").text)
    files = [("files", (f"c{i}.pdf", p.read_bytes(), "application/pdf")) for i, p in enumerate(fx)]
    r = client.post("/analyze", files=files, follow_redirects=False,
                    data={"csrf_token": token, "operator_name": test_operator["name"], "stage": "2"})
    aid = int(r.headers["location"].split("/analysis/")[1].split("?")[0])
    scope = _scope(aid)
    csrf = {"X-CSRF-Token": client.cookies.get("csrf_token") or token}

    # Без сводки спрашивать нельзя
    r = client.post(f"/analysis/{aid}/ask", data={"question": "Где ирония?"}, headers=csrf)
    assert r.status_code == 400

    save_group_summary(test_operator["id"], 2, scope,
                       "## Сводка по группе (2 диалогов)\n\n**Общий уровень группы: 7.0 / 10** — ровно.\n\n"
                       "### Таблица оценок\n| № | Собеседник |\n|---|---|\n| 1 | Азат |\n\n"
                       "### Сильные стороны группы\n- без давления\n\n### Слабые стороны / точки роста\n- ирония\n\n"
                       "### Общий вердикт по группе\nГруппа рабочая.", "test-model", 2)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    seen = {}

    def fake_answer(question, group_md, chats, history):
        seen.update(question=question, n=len(chats), has_text=all(c["transcript"] for c in chats))
        return "**Азат**: собеседник: «шутка» → оператор: «ответ»"
    monkeypatch.setattr(ai_jobs, "answer_group_question", fake_answer)

    r = client.post(f"/analysis/{aid}/ask", data={"question": "Где ирония?"}, headers=csrf)
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    for _ in range(50):
        q = client.get(f"/analysis/{aid}/ask/{qid}").json()
        if q["status"] != "running":
            break
        time.sleep(0.1)
    assert q["status"] == "done" and '>Азат</' in q["html"] and 'class="qa-rep client"' in q["html"]
    assert seen == {"question": "Где ирония?", "n": 2, "has_text": True}

    page = client.get(f"/analysis/{aid}").text
    assert "Вопросы к ИИ по вердикту" in page and "Где ирония?" in page and "Выдержка PDF" in page
    assert 'id="itog"' in page and "уровень группы<" in page and "Задать вопрос" in page
    assert "Модель:" not in page and "Полный текст сводки" in page

    # Вторая сводка: структурный вердикт, история с прошлым уровнем, ссылка на переписку из примера
    save_group_summary(test_operator["id"], 2, scope,
                       "**Общий уровень группы: 7.5 / 10.** Ровно.\n\n### Общий вердикт по группе\nГруппа рабочая.\n"
                       "- Получается: тон.\n- Мешает: скепсис.\nГлавный резерв роста: довод по сути.\n\n"
                       "Главное — Ф3.\n\n**Ф3**\n1. **Признать риск.** Потом довод.\n"
                       "Пример (Азат): собеседник: «развод» → оператор: «нет, я графики сам проверял вчера» → лучше: «Понимаю, нет, я графики сам проверял вчера»",
                       "test-model", 3)
    page = client.get(f"/analysis/{aid}").text
    assert "Главное, что улучшить" in page and "Сильные стороны" in page and "Что мешает результату" in page
    # Пересборка сводки той же загрузки — не «прошлая загрузка»: сноски нет, прошлая версия — в истории
    assert 'class="rp-prev"' not in page
    assert "История сводок" in page
    # Новый формат — всё на странице, полный текст и дубли (сильные/слабые стороны группы) не показываем
    assert "Полный текст сводки" not in page and "Сильные стороны группы" not in page
    assert 'data-open-chat="Азат"' in page and '<mark class="dif">Понимаю, </mark>' in page

    r = client.get(f"/analysis/{aid}/digest.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    text = "".join(p.get_text() for p in fitz.open(stream=r.content, filetype="pdf"))
    assert test_operator["name"] in text and "Общий вердикт" in text and "Где ирония?" in text
    assert "Разбор диалога" not in text



def test_group_qa_access_and_limits(client: TestClient, test_operator, monkeypatch):
    """Чужой пользователь не видит вопрос; второй вопрос, пока идёт первый, — 429; этап 1 — без вопросов."""
    import threading
    from datetime import datetime
    from pathlib import Path
    from app.main import app
    from app.services import ai_jobs
    from app.db import ensure_operator, create_user, delete_operator, get_analyses_for_operator, save_group_summary
    fx = sorted(Path(__file__).parent.glob("fixtures/vk_web/*.pdf"))
    login_client(client, test_operator["name"], test_operator["password"])

    def upload(stage):
        token = extract_csrf(client.get("/upload").text)
        files = [("files", (f"s{stage}c{i}.pdf", p.read_bytes() + str(stage).encode(), "application/pdf"))
                 for i, p in enumerate(fx)]
        r = client.post("/analyze", files=files, follow_redirects=False,
                        data={"csrf_token": token, "operator_name": test_operator["name"], "stage": str(stage)})
        return int(r.headers["location"].split("/analysis/")[1].split("?")[0])

    aid2, aid1 = upload(2), upload(1)
    scope = _scope(aid2)
    save_group_summary(test_operator["id"], 2, scope, "### Общий вердикт по группе\nок", "m", 2)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    gate = threading.Event()
    monkeypatch.setattr(ai_jobs, "answer_group_question", lambda *a, **k: (gate.wait(5), "ответ")[1])
    csrf = {"X-CSRF-Token": client.cookies.get("csrf_token")}

    assert client.post(f"/analysis/{aid1}/ask", data={"question": "вопрос"}, headers=csrf).status_code == 400
    assert client.get(f"/analysis/{aid1}/digest.pdf").status_code == 404
    r = client.post(f"/analysis/{aid2}/ask", data={"question": "первый"}, headers=csrf)
    qid = r.json()["id"]
    assert client.post(f"/analysis/{aid2}/ask", data={"question": "второй"}, headers=csrf).status_code == 429
    gate.set()

    other = f"other_{datetime.now().timestamp()}"
    oid = ensure_operator(other)
    create_user(other, "otherpass12345", role="operator", operator_id=oid)
    try:
        c2 = login_client(TestClient(app), other, "otherpass12345")
        assert c2.get(f"/analysis/{aid2}/ask/{qid}").status_code in (403, 404)
        assert c2.get(f"/analysis/{aid2}/digest.pdf", follow_redirects=False).status_code in (303, 403, 404)
    finally:
        delete_operator(oid)


def test_report_worker_picks_up_chats_added_mid_run(monkeypatch):
    """Дозагрузка во время разбора: воркер подбирает новые переписки сам."""
    from app.services import ai_jobs
    calls = []
    monkeypatch.setattr(ai_jobs, "_gen_report_once", lambda op, rows, *a: calls.append([r["id"] for r in rows]))
    snapshots = iter([[{"id": 1}, {"id": 2}, {"id": 3}], [{"id": 1}, {"id": 2}, {"id": 3}]])
    monkeypatch.setattr(ai_jobs, "_scope_rows", lambda *a: next(snapshots))
    ai_jobs._gen_report_worker(7, [{"id": 1}, {"id": 2}], "m", False, 2, "u1")
    assert calls == [[1, 2], [1, 2, 3]]


def test_admin_scripts_page(admin_client: TestClient, test_operator):
    from app.db import list_scripts
    page = admin_client.get("/admin/scripts")
    assert page.status_code == 200 and "Скрипты" in page.text
    token = extract_csrf(page.text)
    text = "Так вот, написал ему уточнить некоторые моменты и он мне рассказал про крипту, слышал что-то про это?"
    r = admin_client.post("/admin/scripts", data={"csrf_token": token, "title": "Тестовый", "text": text},
                          follow_redirects=False)
    assert r.status_code == 303 and "added=1" in r.headers["location"]
    sc = [x for x in list_scripts(2) if x["title"] == "Тестовый"][0]
    assert "Тестовый" in admin_client.get("/admin/scripts").text
    r = admin_client.post("/admin/scripts", data={"csrf_token": token, "text": "коротко"}, follow_redirects=False)
    assert "error=short" in r.headers["location"]

    from app.main import app
    op = login_client(TestClient(app), test_operator["name"], test_operator["password"])
    otoken = extract_csrf(op.get("/upload").text)
    assert op.post(f"/admin/scripts/{sc['id']}/delete", data={"csrf_token": otoken}).status_code == 403
    assert op.get("/admin/scripts", follow_redirects=False).status_code == 403  # страница ошибки, не редирект
    admin_client.post(f"/admin/scripts/{sc['id']}/delete", data={"csrf_token": token})
    assert not [x for x in list_scripts(2) if x["title"] == "Тестовый"]


def test_all_templates_compile():
    """Синтаксическая ошибка в шаблоне роняет страницу целиком — ловим до рестарта."""
    from pathlib import Path
    from app.web import templates
    for p in Path(__file__).resolve().parent.parent.joinpath("templates").glob("*.html"):
        templates.env.get_template(p.name)


def test_add_to_existing_upload_keeps_one_report(client: TestClient, test_operator):
    """«Добавить переписки» из отчёта: файлы идут в ту же загрузку; обычная загрузка — новый анализ."""
    from pathlib import Path
    from app.db import create_user, ensure_operator, get_analysis_by_id, get_batch_titles
    fx = sorted(Path(__file__).parent.glob("fixtures/vk_web/*.pdf"))[:2]
    login_client(client, test_operator["name"], test_operator["password"])

    def post(body: bytes, name: str, **data):
        token = extract_csrf(client.get("/upload").text)
        return client.post("/analyze", files=[("files", (name, body, "application/pdf"))], follow_redirects=False,
                           data={"csrf_token": token, "operator_name": test_operator["name"], "stage": "2", **data})

    def aid_of(r) -> int:
        assert r.status_code == 303 and "/analysis/" in r.headers["location"], r.headers.get("location")
        return int(r.headers["location"].split("/analysis/")[1].split("?")[0])

    a1 = aid_of(post(fx[0].read_bytes() + b"add1", "a1.pdf", title="Неделя 1"))
    b1 = get_analysis_by_id(a1)["batch_id"]
    page = client.get(f"/upload?add_to={a1}").text
    assert f"Добавляете переписки в анализ <b>{test_operator['name']}</b>" in page and "«Неделя 1»" in page
    assert f'name="operator_name" value="{test_operator["name"]}"' in page
    assert f'name="add_to" value="{a1}"' in page and 'id="f-title"' not in page and 'id="f-operator"' not in page
    # Дозагрузка: та же загрузка, название прежнее (поле названия при дозагрузке игнорируется)
    a2 = aid_of(post(fx[1].read_bytes() + b"add2", "a2.pdf", add_to=str(a1), title="Другое"))
    assert get_analysis_by_id(a2)["batch_id"] == b1 and get_batch_titles([b1]) == {b1: "Неделя 1"}
    report = client.get(f"/analysis/{a1}").text
    assert f'id="ai-panel-{a1}"' in report and f'id="ai-panel-{a2}"' in report
    # Обычная загрузка — отдельный анализ
    a3 = aid_of(post(fx[0].read_bytes() + b"add3", "a3.pdf"))
    assert get_analysis_by_id(a3)["batch_id"] != b1
    assert f'id="ai-panel-{a3}"' not in client.get(f"/analysis/{a1}").text
    # Оператор и роль при дозагрузке берутся у анализа, а не из формы
    a4 = aid_of(post(fx[1].read_bytes() + b"add4", "a4.pdf", add_to=str(a1), stage="1", operator_name="нет такого"))
    assert (get_analysis_by_id(a4)["batch_id"], get_analysis_by_id(a4)["stage"]) == (b1, 2)
    # Чужой или удалённый анализ — отказ, ничего не добавлено
    r = post(fx[1].read_bytes() + b"add5", "a5.pdf", add_to="99999999")
    assert "/upload?error=" in r.headers["location"]
    other_op = ensure_operator(f"add_other_{a1}")
    create_user(f"add_other_{a1}", "other-pass-12345", role="operator", operator_id=other_op)
    from app.main import app
    c2 = login_client(TestClient(app), f"add_other_{a1}", "other-pass-12345")
    assert "Добавляете переписки в анализ" not in c2.get(f"/upload?add_to={a1}").text

