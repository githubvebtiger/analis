"""Доработки по UX-аудиту: страница ошибок, удаление загрузки, споры «устарел»,
пагинация поиска, фильтр статистики, обязательная роль на загрузке, единые форматы."""
import re
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.db import (
    add_ai_feedback, create_user, delete_operator, ensure_operator, get_ai_feedback,
    get_analyses_for_operator, get_user_by_username, save_analysis, save_chat,
)
from app.services.chat_search import search_chats
from tests.conftest import extract_csrf, login_client


@pytest.fixture
def admin_client(client: TestClient):
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    return login_client(client, "admin", "admin-test-password-ok")


@pytest.fixture
def op_id():
    oid = ensure_operator(f"ux_op_{time.time()}")
    yield oid
    delete_operator(oid)


def _batch(op_id: int, uploader: int, n: int, chars=(100, 50), stage: int = 2, transcript: str = None) -> list:
    """Одна загрузка (общий batch_id) из n переписок."""
    bid = uuid.uuid4().hex
    ids = []
    for i in range(n):
        tr = transcript or f"[10:00] Клиент: привет {i}\n[10:01] Я: привет"
        chat_id = save_chat(op_id, f"Клиент{i}_{uuid.uuid4().hex[:6]}", f"c{i}.pdf", 2, 1, {"transcript": tr})
        ids.append(save_analysis(chat_id, op_id, 2, 2, {"chars_op": chars[0], "chars_cl": chars[1], "n": 1, "median": 60},
                                 {}, {}, batch_id=bid, stage=stage, uploaded_by=uploader))
        time.sleep(0.002)   # порядок created_at
    return ids


# ── Страница ошибок ──

def test_unknown_page_is_html_404(admin_client: TestClient):
    r = admin_client.get("/no-such-page")
    assert r.status_code == 404
    assert "text/html" in r.headers["content-type"]
    assert "Страница не найдена" in r.text and "На главную" in r.text


def test_unknown_page_json_for_fetch(admin_client: TestClient):
    r = admin_client.get("/no-such-page", headers={"Accept": "application/json"})
    assert r.status_code == 404 and r.json()["detail"]


def test_missing_and_foreign_analysis_are_404(client: TestClient, admin_client: TestClient, op_id):
    admin = get_user_by_username("admin")
    aid = _batch(op_id, admin["id"], 1)[0]
    assert admin_client.get("/analysis/99999999").status_code == 404
    # Оператор чужой отчёт не видит и не узнаёт, что он есть: тот же 404
    from app.main import app
    name = f"ux_viewer_{time.time()}"
    create_user(name, "viewerpass12345", role="operator", operator_id=op_id)
    c2 = login_client(TestClient(app), name, "viewerpass12345")
    r = c2.get(f"/analysis/{aid}", follow_redirects=False)
    assert r.status_code == 404 and "Отчёт не найден" in r.text
    assert c2.get(f"/analysis/{aid}/export", follow_redirects=False).status_code == 404


def test_non_admin_on_admin_pages_gets_403_page(client: TestClient, test_operator):
    assert client.get("/admin", follow_redirects=False).status_code == 302   # без входа — на логин
    login_client(client, test_operator["name"], test_operator["password"])
    for url in ("/admin", "/admin/operators", "/admin/scripts", "/admin/feedback", "/admin/usage",
                f"/admin/operator/{test_operator['id']}"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 403, url
        assert "Нет доступа" in r.text, url


def test_admin_missing_operator_404(admin_client: TestClient):
    assert admin_client.get("/admin/operator/99999999").status_code == 404


# ── /analyses: строка на загрузку, название, удаление именно этой загрузки ──

def test_analyses_row_per_upload_title_and_delete(admin_client: TestClient, op_id):
    from app.db import get_batch_titles, get_analysis_by_id
    admin = get_user_by_username("admin")
    first = _batch(op_id, admin["id"], 3)
    last = _batch(op_id, admin["id"], 2)
    page = admin_client.get("/analyses").text
    assert f'href="/analysis/{first[0]}"' in page and f'href="/analysis/{last[0]}"' in page
    assert "— 2 переписки. Остальные загрузки оператора останутся." in page
    assert "— 3 переписки. Остальные загрузки оператора останутся." in page
    token = extract_csrf(page)
    # Название даётся загрузке целиком (по любой её переписке), лишние пробелы убираются
    r = admin_client.post(f"/analysis/{first[1]}/title", follow_redirects=False,
                          data={"csrf_token": token, "title": "  Неделя   17–23 ноября ", "next": "/analyses?stage=2"})
    assert r.status_code == 303 and r.headers["location"] == "/analyses?stage=2"
    bid = get_analysis_by_id(first[0])["batch_id"]
    assert get_batch_titles([bid]) == {bid: "Неделя 17–23 ноября"}
    page = admin_client.get("/analyses").text
    assert "Неделя 17–23 ноября" in page and "«Неделя 17–23 ноября», загрузка от" in page
    # Название видно и в админке оператора
    assert "Неделя 17–23 ноября" in admin_client.get(f"/admin/operator/{op_id}").text
    # Чужой адрес возврата не принимаем; пустое название — снять
    r = admin_client.post(f"/analysis/{first[0]}/title", follow_redirects=False,
                          data={"csrf_token": token, "title": "", "next": "//evil.example/analyses"})
    assert r.status_code == 303 and r.headers["location"] == "/analyses"
    assert get_batch_titles([bid]) == {}
    admin_client.post(f"/analysis/{first[0]}/title", data={"csrf_token": token, "title": "Старая неделя"})
    # Удаляется именно выбранная загрузка (не обязательно последняя), вместе с названием
    r = admin_client.post(f"/analysis/{first[0]}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    left = {a["id"] for a in get_analyses_for_operator(op_id, 50)}
    assert left == set(last)
    assert get_batch_titles([bid]) == {}
    page = admin_client.get("/analyses").text
    assert "Загрузка от" in page and "— 2 переписки. Действие необратимо." in page


def test_title_of_foreign_upload_is_404(admin_client: TestClient, op_id):
    from app.db import get_batch_titles, get_analysis_by_id
    from app.main import app
    admin = get_user_by_username("admin")
    aid = _batch(op_id, admin["id"], 1)[0]
    name = f"ux_title_{time.time()}"
    create_user(name, "viewerpass12345", role="admin", operator_id=op_id)   # обычный админ: только свои загрузки
    c2 = login_client(TestClient(app), name, "viewerpass12345")
    token = extract_csrf(c2.get("/analyses").text)
    r = c2.post(f"/analysis/{aid}/title", data={"csrf_token": token, "title": "Чужое"}, follow_redirects=False)
    assert r.status_code == 404
    assert get_batch_titles([get_analysis_by_id(aid)["batch_id"]]) == {}


def test_bound_admin_cannot_delete_or_extend_foreign_upload(admin_client: TestClient, op_id):
    """Чужую загрузку (её не видно в списке, отчёт — 404) нельзя ни удалить, ни дополнить по подобранному id."""
    from app.db import get_group_summary, save_group_summary
    from app.groups import scope_of
    from app.db import get_analysis_by_id
    from app.main import app
    admin = get_user_by_username("admin")
    ids = _batch(op_id, admin["id"], 2)
    scope = scope_of(get_analysis_by_id(ids[0]))
    save_group_summary(op_id, 2, scope, "### Общий вердикт по группе\nИтог.", "m", 2)
    name = f"ux_bound_{time.time()}"
    create_user(name, "viewerpass12345", role="admin", operator_id=op_id)
    c2 = login_client(TestClient(app), name, "viewerpass12345")
    token = extract_csrf(c2.get("/analyses").text)
    r = c2.post(f"/analysis/{ids[0]}/delete", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 404
    assert {a["id"] for a in get_analyses_for_operator(op_id, 50)} == set(ids)
    assert get_group_summary(op_id, 2, scope) is not None
    r = c2.post("/analyze", follow_redirects=False,
                files=[("files", ("x.pdf", b"%PDF-1.4 x", "application/pdf"))],
                data={"csrf_token": token, "add_to": str(ids[0]), "operator_name": "x", "stage": "2"})
    assert r.status_code == 303 and "/upload?error=" in r.headers["location"]
    assert len(get_analyses_for_operator(op_id, 50)) == 2


def test_upload_cleanup_keeps_archive_and_dead_upload_gets_no_summary(admin_client: TestClient, op_id, monkeypatch):
    from app.db import delete_analysis, delete_batch, get_analysis_by_id, get_group_summary, save_group_summary
    from app.groups import scope_of
    from app.services import ai_jobs
    admin = get_user_by_username("admin")
    ids = _batch(op_id, admin["id"], 3)
    scope, legacy = scope_of(get_analysis_by_id(ids[0])), f"u{admin['id']}"
    save_group_summary(op_id, 2, scope, "Итог загрузки.", "m", 3)
    save_group_summary(op_id, 2, legacy, "Старая общая сводка.", "m", 9)   # архив прежнего формата
    # Удалили одну переписку — сводка загрузки остаётся
    assert delete_analysis(ids[2]) and get_group_summary(op_id, 2, scope) is not None
    # Удалили загрузку — её сводка ушла, архив не тронут
    assert delete_batch(ids[0]) == 2
    assert get_group_summary(op_id, 2, scope) is None and get_group_summary(op_id, 2, legacy) is not None
    # Сводка, которую дособрали уже после удаления загрузки, не сохраняется
    monkeypatch.setattr(ai_jobs, "summarize_group", lambda items, stage: "поздняя сводка")
    ai_jobs._finalize_and_save_summary(op_id, 2, scope, [{"client_name": "А", "analysis_md": "x", "rid": 1}], [], "m")
    assert get_group_summary(op_id, 2, scope) is None


def test_added_later_mark_in_list_and_report():
    from app.services.analyses_filter import group_uploads
    rows = [{"id": 3, "operator_id": 1, "batch_id": "b", "client_name": "C", "created_at": "2026-11-20T09:00:00"},
            {"id": 2, "operator_id": 1, "batch_id": "b", "client_name": "B", "created_at": "2026-10-27T22:29:05"},
            {"id": 1, "operator_id": 1, "batch_id": "b", "client_name": "A", "created_at": "2026-10-27T22:29:00"},
            {"id": 4, "operator_id": 1, "batch_id": "c", "client_name": "D", "created_at": "2026-11-01T10:00:00"}]
    g = {x["key"]: x for x in group_uploads(rows)}
    assert g["b"]["created_at"] == "2026-10-27T22:29:00" and g["b"]["added_at"] == "2026-11-20T09:00:00"
    assert g["c"]["added_at"] == ""


def test_group_uploads_counts_and_months():
    from app.services.analyses_filter import group_uploads, month_sections, clean_title
    rows = [  # новые первыми
        {"id": 5, "operator_id": 1, "batch_id": "b2", "client_name": "A", "created_at": "2026-10-30T14:40:01", "ai_overall": 8},
        {"id": 4, "operator_id": 1, "batch_id": "b2", "client_name": "B", "created_at": "2026-10-30T14:40:00",
         "ai_overall": 2, "interim": 1},
        {"id": 3, "operator_id": 1, "batch_id": "b1", "client_name": "C", "created_at": "2026-10-01T10:00:00"},
        {"id": 2, "operator_id": 1, "batch_id": None, "client_name": "D", "created_at": "2026-09-01T10:00:00"},
        {"id": 1, "operator_id": 2, "batch_id": "x", "client_name": "E", "created_at": "2026-09-01T10:00:00", "ai_overall": 6},
    ]
    g = {x["key"]: x for x in group_uploads(rows, {"b2": "Неделя 1"})}
    assert set(g) == {"b2", "b1", "solo2", "x"}
    # Отчёт открывается на первой переписке загрузки; промежуточная переписка идёт в балл наравне с остальными
    assert (g["b2"]["id"], g["b2"]["n"], g["b2"]["title"], g["b2"]["ai_avg"], g["b2"]["ai_n"]) == (4, 2, "Неделя 1", 5.0, 2)
    assert g["b2"]["created_at"] == "2026-10-30T14:40:00" and g["b2"]["clients"] == ["A", "B"]
    assert (g["b1"]["title"], g["b1"]["ai_avg"]) == ("", None)
    months = month_sections(list(g.values()), "date")
    assert [m["label"] for m in months] == ["Октябрь 2026", "Сентябрь 2026"]
    assert [x["key"] for x in months[0]["items"]] == ["b2", "b1"] and months[0]["chats"] == 3
    assert [x["key"] for x in month_sections(list(g.values()), "ai")[1]["items"]] == ["x", "solo2"]
    assert clean_title("  a \n b  ") == "a b" and len(clean_title("я" * 200)) == 80


# ── Коэффициент группы — отношение сумм ──

def test_admin_operator_group_ratio_is_sum_ratio(admin_client: TestClient, op_id):
    admin = get_user_by_username("admin")
    bid = uuid.uuid4().hex
    for chars in ((300, 100), (100, 900)):   # среднее коэффициентов 1.56, отношение сумм 0.40
        cid = save_chat(op_id, f"K{uuid.uuid4().hex[:6]}", "k.pdf", 2, 1, {"transcript": "x"})
        save_analysis(cid, op_id, 2, 2, {"chars_op": chars[0], "chars_cl": chars[1]}, {}, {},
                      batch_id=bid, uploaded_by=admin["id"])
    page = admin_client.get(f"/admin/operator/{op_id}").text
    # Ищем среднее как отдельное число в разметке, а не подстроку (иначе ловит CSRF-токен/хеши)
    assert ">0.40<" in page and not re.search(r">\s*1\.56\s*<", page)


# ── Споры: «Закрыть как устаревший» ──

def test_feedback_outdated_close(admin_client: TestClient, op_id):
    admin = get_user_by_username("admin")
    aid = _batch(op_id, admin["id"], 1)[0]
    # Разбора нет — пункта в отчёте нет: спор устаревший
    f1 = add_ai_feedback(aid, "analysis", op_id, 2, None, "strength", "deadbeef1", "Тёплый тон", "не так", admin["id"])
    f2 = add_ai_feedback(aid, "analysis", op_id, 2, None, "weakness", "deadbeef2", "Сухо", "не так", admin["id"])
    page = admin_client.get("/admin/feedback").text
    assert "Закрыть как устаревший" in page and "Закрыть все устаревшие (" in page
    item = page.split("Тёплый тон")[0].rsplit("fbl-item", 1)[1] + page.split("Тёплый тон")[1].split("fbl-item")[0]
    assert "Принять и скрыть" not in item
    token = extract_csrf(page)
    r = admin_client.post(f"/admin/feedback/{f1}/outdate", data={"csrf_token": token, "back": "open"},
                          follow_redirects=False)
    assert r.status_code == 303 and get_ai_feedback(f1)["status"] == "outdated"
    r = admin_client.post("/admin/feedback/close-outdated", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and "closed=" in r.headers["location"]
    assert get_ai_feedback(f2)["status"] == "outdated"
    assert "Тёплый тон" in admin_client.get("/admin/feedback?status=outdated").text


# ── Поиск: страницы по 50 ──

def test_search_chats_offset():
    tr = "\n".join(f"[10:{i:02d}] Клиент: слово {i}" for i in range(60))
    rows = [{"analysis_id": 1, "transcript": tr}, {"analysis_id": 2, "transcript": tr}]
    p1 = search_chats(rows, "слово", limit=50, offset=0)
    p3 = search_chats(rows, "слово", limit=50, offset=100)
    assert (p1["total"], p1["shown"], p1["start"], p1["end"], p1["capped"]) == (120, 50, 1, 50, True)
    assert (p3["shown"], p3["start"], p3["end"], p3["capped"]) == (20, 101, 120, False)
    assert [g["analysis_id"] for g in p3["groups"]] == [2]


def test_search_page_pagination_keeps_filters(admin_client: TestClient, op_id):
    admin = get_user_by_username("admin")
    tr = "\n".join(f"[10:{i:02d}] Клиент: пагинатор {i}" for i in range(55)) + "\n[11:00] Я: ок"
    _batch(op_id, admin["id"], 1, transcript=tr)
    r = admin_client.get(f"/search?q=пагинатор&who=client&op={op_id}&page=2")
    assert r.status_code == 200
    assert "Показаны 51–55 из 55" in r.text
    assert "page=1" in r.text and "who=client" in r.text and f"op={op_id}" in r.text
    assert "Далее" not in r.text.split("Показаны 51–55")[1].split("</nav>")[0]
    # Номер страницы за пределами — последняя страница
    assert "Показаны 51–55 из 55" in admin_client.get(f"/search?q=пагинатор&op={op_id}&page=99").text


# ── Статистика: фильтр по оператору, колонка оператора, формат коэффициента ──

def test_statistics_operator_filter(admin_client: TestClient, op_id):
    admin = get_user_by_username("admin")
    _batch(op_id, admin["id"], 1, chars=(150, 100))
    other = ensure_operator(f"ux_other_{time.time()}")
    try:
        _batch(other, admin["id"], 1, chars=(10, 100))
        page = admin_client.get(f"/statistics?op={op_id}").text
        assert "Знаков оператора" in page and "position: sticky" in page
        assert ">1.50<" in page   # два знака после запятой
        assert ">0.10<" not in page
        assert f'<option value="{op_id}" selected' in page
    finally:
        delete_operator(other)


# ── Загрузка: роль обязательна ──

def test_upload_requires_stage(client: TestClient, test_operator):
    login_client(client, test_operator["name"], test_operator["password"])
    page = client.get("/upload")
    assert not re.search(r'name="stage" value="\d" required checked', page.text)
    token = extract_csrf(page.text)
    r = client.post("/analyze", files=[("files", ("a.pdf", b"%PDF-1.4", "application/pdf"))],
                    data={"csrf_token": token, "operator_name": test_operator["name"]}, follow_redirects=False)
    assert r.status_code == 303 and "/upload?error=" in r.headers["location"]
    from urllib.parse import unquote
    assert "этап" in unquote(r.headers["location"]).lower()


# ── Единые форматы ──

def test_fmt_dt():
    from app.web import fmt_dt
    assert fmt_dt("2026-10-30T14:48:17.704247") == "30.10.2026 14:48"
    assert fmt_dt("2026-10-30 14:48") == "30.10.2026 14:48"
    assert fmt_dt("2026-10-30") == "30.10.2026"
    assert fmt_dt(None) == "—" and fmt_dt("") == "—"


def test_report_has_cost_data_for_confirm(admin_client: TestClient, op_id):
    admin = get_user_by_username("admin")
    aid = _batch(op_id, admin["id"], 2)[0]
    page = admin_client.get(f"/analysis/{aid}").text
    m = re.search(r'id="ai-cost" hidden data-n="(\d+)" data-missing="(\d+)"', page)
    assert m and m.group(1) == "2" and m.group(2) == "2"   # разборов нет — оба доделает сборка сводки
    # Цены в отчёт не отдаются (оценка — только в админке у главного админа)
    assert "data-chat=" not in page and "data-group=" not in page and "Оценка:" not in page
    assert 'data-ai-kind="report"' in page
    # Опрос ai-status отдаёт актуальное число недоделанных разборов
    r = admin_client.get(f"/analysis/{aid}/ai-status", headers={"Accept": "application/json"})
    assert r.json()["ai_missing"] == 2


def test_unicode_digits_in_query_do_not_crash(admin_client: TestClient):
    assert admin_client.get("/statistics?op=²").status_code == 200
    assert admin_client.get("/search?q=привет&page=²&op=٣").status_code == 200
    assert admin_client.get("/admin/regen/estimate?ops=²").status_code == 200


def test_outdate_refused_when_item_still_in_report(admin_client: TestClient, op_id, monkeypatch):
    from app.routers import admin_feedback
    admin = get_user_by_username("admin")
    aid = _batch(op_id, admin["id"], 1)[0]
    fid = add_ai_feedback(aid, "analysis", op_id, 2, None, "strength", "deadbeef3", "Тон", "не так", admin["id"])
    real = admin_feedback._fb_admin_items
    monkeypatch.setattr(admin_feedback, "_fb_admin_items", lambda rows: [{**f, "in_report": True} for f in real(rows)])
    token = extract_csrf(admin_client.get("/admin/feedback").text)
    r = admin_client.post(f"/admin/feedback/{fid}/outdate", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and "error=not_outdated" in r.headers["location"]
    assert get_ai_feedback(fid)["status"] == "open"
    r = admin_client.post(f"/admin/feedback/{fid}/outdate", data={"csrf_token": token},
                          headers={"Accept": "application/json"})
    assert r.status_code == 409


def test_upload_error_keeps_operator_and_stage(client: TestClient, test_operator):
    login_client(client, test_operator["name"], test_operator["password"])
    token = extract_csrf(client.get("/upload").text)
    files = [("files", (f"f{i}.pdf", b"%PDF-1.4", "application/pdf")) for i in range(11)]   # больше 10 — ошибка
    r = client.post("/analyze", files=files, follow_redirects=False,
                    data={"csrf_token": token, "operator_name": test_operator["name"], "stage": "2"})
    loc = r.headers["location"]
    assert r.status_code == 303 and "stage=2" in loc and "operator=" in loc
    page = client.get(loc).text
    assert re.search(r'name="stage" value="2" required\s+checked', page)
    assert "Добавляете переписки" not in page   # это не дозагрузка из отчёта
