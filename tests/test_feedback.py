"""«Не согласен» (споры с выводами ИИ) и плашка «Сводка устарела»."""
import html
import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import (
    get_analysis_by_id,
    create_user, delete_operator, ensure_operator, get_analyses_for_operator, get_user_by_username,
    list_ai_feedback, save_group_summary, save_llm_qualitative,
)
from app.groups import scope_of
from app.services.group_view import summary_staleness
from tests.conftest import extract_csrf, login_client

GROUP_MD = ("**Общий уровень группы: 7.5 / 10.** Ровно.\n\n### Общий вердикт по группе\nГруппа рабочая.\n"
            "- Получается: тёплый тон.\n- Мешает: скепсис к собеседнику.\nГлавный резерв роста: довод по сути.\n\n"
            "Главное — Ф3.\n\n**Ф3**\n1. **Признать риск.** Потом довод.\n")


def _chat_data(weak: str) -> dict:
    return {
        "overall": 7, "continuation_chance": 6, "verdict": "Нормально.",
        "strengths": ["Тёплый тон без давления"],
        "weaknesses": [weak],
        "missed_signals": [{"quote": "а сколько это стоит", "note": "Не ответил на вопрос о цене",
                            "suggested": "Смотря сколько хочешь вложить, расскажу"}],
        "recommendations": [{"kind": "rewrite", "original": "ок", "suggested": "Окей, понял тебя", "why": "Живее"}],
        "legend_slips": [{"quote": "я из Москвы", "note": "По легенде — Питер"}],
        "phases": {"reached": 3,
                   "f2": {"status": "achieved", "summary": "ок", "wins": ["Расспросил про работу"], "fails": []},
                   "f3": {"status": "failed", "summary": "нет", "wins": [], "fails": ["Не закрыл возражение"]},
                   "f4": {"status": "not_reached", "summary": "", "wins": [], "fails": []}},
    }


@pytest.fixture
def admin_client():
    if not get_user_by_username("admin"):
        create_user("admin", "admin-test-password-ok", role="admin")
    from app.main import app
    return login_client(TestClient(app), "admin", "admin-test-password-ok")


@pytest.fixture
def group(client: TestClient, test_operator, admin_client):
    """Группа продажника из двух переписок с готовыми разборами ИИ (админ нужен, иначе /login ведёт на /setup)."""
    fx = sorted(Path(__file__).parent.glob("fixtures/vk_web/*.pdf"))[:2]
    login_client(client, test_operator["name"], test_operator["password"])
    token = extract_csrf(client.get("/upload").text)
    files = [("files", (f"fb{i}.pdf", p.read_bytes(), "application/pdf")) for i, p in enumerate(fx)]
    r = client.post("/analyze", files=files, follow_redirects=False,
                    data={"csrf_token": token, "operator_name": test_operator["name"], "stage": "2"})
    aid = int(r.headers["location"].split("/analysis/")[1].split("?")[0])
    rows = sorted(get_analyses_for_operator(test_operator["id"], 50), key=lambda a: a["id"])
    for a in rows:
        save_llm_qualitative(a["id"], "## разбор", "test-model", data=_chat_data("Слишком длинные сообщения"))
    return {"aid": aid, "ids": [a["id"] for a in rows], "uid": rows[0]["uploaded_by"],
            "scope": scope_of(get_analysis_by_id(aid)),
            "op": test_operator, "client": client, "csrf": {"X-CSRF-Token": client.cookies.get("csrf_token")}}


def _fb_text(page: str, item_type: str) -> tuple:
    """(aid, текст) первого контрола «Не согласен» нужного типа на странице."""
    m = re.search(r'<span class="fb" data-fb-kind="\w+" data-fb-aid="(\d+)" data-fb-type="%s" data-fb-text="([^"]*)"'
                  % item_type, page)
    assert m, f"нет контрола для {item_type}"
    return m.group(1), html.unescape(m.group(2))


def test_dispute_chat_item_flow(group, admin_client):
    c, aid = group["client"], group["aid"]
    page = c.get(f"/analysis/{aid}").text
    assert "Не согласен" in page
    for t in ("strength", "weakness", "signal", "rewrite", "slip", "phase_win", "phase_fail"):
        _fb_text(page, t)
    target, text = _fb_text(page, "weakness")
    base = {"kind": "analysis", "aid": target, "item_type": "weakness", "item_text": text}

    # Без CSRF, без комментария, слишком длинный, чужой текст — отказ
    assert c.post(f"/analysis/{aid}/feedback", data={**base, "comment": "x"},
                  headers={"Accept": "application/json"}).status_code == 403
    assert c.post(f"/analysis/{aid}/feedback", data={**base, "comment": "  "}, headers=group["csrf"]).status_code == 400
    assert c.post(f"/analysis/{aid}/feedback", data={**base, "comment": "я" * 1001}, headers=group["csrf"]).status_code == 400
    assert c.post(f"/analysis/{aid}/feedback", data={**base, "item_text": "выдуманный пункт", "comment": "x"},
                  headers=group["csrf"]).status_code == 409

    r = c.post(f"/analysis/{aid}/feedback", data={**base, "comment": "Сообщения были короткие"}, headers=group["csrf"])
    assert r.status_code == 200, r.text
    assert r.json()["comments"] == [f"{group['op']['name']}: Сообщения были короткие"]
    page = c.get(f"/analysis/{aid}").text
    assert ">оспорено<" in page and "Сообщения были короткие" in page

    # Админка: спор в списке, счётчик у кнопки «Споры»
    fb = [f for f in list_ai_feedback("open") if f["comment"] == "Сообщения были короткие"]
    assert len(fb) == 1 and fb[0]["status"] == "open" and fb[0]["hidden"] == 0
    fid = fb[0]["id"]
    adm = admin_client.get("/admin/feedback").text
    assert "Сообщения были короткие" in adm and "Разбор · что мешает" in adm and f"/analysis/{target}#detail" in adm
    assert "Споры" in admin_client.get("/admin").text

    # Оператор не админ — ни страницы, ни действий
    assert c.get("/admin/feedback", follow_redirects=False).status_code == 403  # страница ошибки, не редирект
    assert c.post(f"/admin/feedback/{fid}/accept", headers=group["csrf"]).status_code == 403

    # Принять и скрыть: оператор пункт не видит, админ видит серым с «вернуть»
    token = extract_csrf(adm)
    r = admin_client.post(f"/admin/feedback/{fid}/accept", data={"csrf_token": token, "back": "open"},
                          follow_redirects=False)
    assert r.status_code == 303
    assert text not in html.unescape(c.get(f"/analysis/{aid}").text.split('id="ai-panel-%s"' % target)[1].split("chat-panel")[0])
    apage = admin_client.get(f"/analysis/{aid}").text
    assert "скрыто после спора" in apage and f'data-fb-unhide="{fid}"' in apage
    # Опрос ИИ отдаёт те же панели — и там пункт скрыт
    panel = c.get(f"/analysis/{aid}/ai-status").json()["panels"][target]
    assert "Не согласен" in panel and html.escape(text) not in panel

    # Вернуть (как из отчёта — JSON)
    r = admin_client.post(f"/admin/feedback/{fid}/unhide",
                          headers={"X-CSRF-Token": token, "Accept": "application/json"})
    assert r.status_code == 200 and r.json()["ok"]
    assert html.escape(text) in c.get(f"/analysis/{aid}/ai-status").json()["panels"][target]

    # Отклонить
    admin_client.post(f"/admin/feedback/{fid}/reject", data={"csrf_token": token})
    assert [f for f in list_ai_feedback("rejected") if f["id"] == fid]

    # Разбор пересоздали с новыми формулировками — спор остаётся в админке с пометкой
    save_llm_qualitative(int(target), "## разбор", "test-model", data=_chat_data("Другая формулировка"))
    assert ">оспорено<" not in c.get(f"/analysis/{aid}").text
    assert "пункт уже не в отчёте" in admin_client.get("/admin/feedback?status=all").text


def test_dispute_group_item_and_access(group, admin_client):
    c, aid = group["client"], group["aid"]
    save_group_summary(group["op"]["id"], 2, group["scope"], GROUP_MD, "test-model", 2)
    page = c.get(f"/analysis/{aid}").text
    for t in ("g_strength", "g_weak", "tip", "g_main"):
        _fb_text(page, t)
    _, text = _fb_text(page, "g_main")
    data = {"kind": "group", "aid": str(aid), "item_type": "g_main", "item_text": text, "comment": "Главное другое"}
    r = c.post(f"/analysis/{aid}/feedback", data=data, headers=group["csrf"])
    assert r.status_code == 200, r.text
    group_html = c.get(f"/analysis/{aid}/ai-status").json()["group"]
    assert ">оспорено<" in group_html and "Главное другое" in group_html
    # Тип пункта сводки нельзя выдать за пункт разбора
    assert c.post(f"/analysis/{aid}/feedback", data={**data, "kind": "analysis"}, headers=group["csrf"]).status_code == 400

    fid = [f for f in list_ai_feedback("open") if f["comment"] == "Главное другое"][0]["id"]
    token = extract_csrf(admin_client.get("/admin/feedback").text)
    admin_client.post(f"/admin/feedback/{fid}/accept", data={"csrf_token": token})
    assert "Главное, что улучшить" not in c.get(f"/analysis/{aid}").text.split('id="ai-group"')[1].split('id="chats"')[0]
    assert "скрыто после спора" in admin_client.get(f"/analysis/{aid}").text

    # Чужой пользователь оспорить не может
    from app.main import app
    other = f"fb_other_{datetime.now().timestamp()}"
    oid = ensure_operator(other)
    create_user(other, "otherpass12345", role="operator", operator_id=oid)
    try:
        c2 = login_client(TestClient(app), other, "otherpass12345")
        token2 = extract_csrf(c2.get("/upload").text)
        r = c2.post(f"/analysis/{aid}/feedback", data=data, headers={"X-CSRF-Token": token2})
        assert r.status_code == 403
    finally:
        delete_operator(oid)


def test_summary_staleness_unit():
    s = {"content_md": "x", "status": "done", "created_at": "2026-11-01T10:00:00", "n": 2}
    res = lambda *ts: [{"analysis_id": i + 1, "ai_state": "done", "ai_meta": {"created_at": t}} for i, t in enumerate(ts)]
    assert summary_staleness(s, res("2026-11-01T09:00:00", "2026-11-01T09:30:00")) is None
    st = summary_staleness(s, res("2026-11-01T09:00:00", "2026-11-01T11:00:00"))
    assert st["updated"] == 1 and not st["changed"]
    # Добавили готовый разбор, но он старше сводки — всё равно сводка не по всем
    st = summary_staleness(s, res("2026-11-01T09:00:00", "2026-11-01T09:10:00", "2026-11-01T09:20:00"))
    assert st == {"updated": 0, "n_then": 2, "n_now": 3, "changed": True}
    # Разбор без даты — неизвестно, плашки нет
    assert summary_staleness(s, res("2026-11-01T09:00:00", None)) is None
    # Пока разбор пересоздаётся, число не сравниваем
    rows = res("2026-11-01T09:00:00") + [{"analysis_id": 2, "ai_state": "running"}]
    assert summary_staleness(s, rows) is None
    # Статус error: created_at сдвинут — время сводки берём из истории
    err = {**s, "status": "error", "created_at": "2026-11-02T00:00:00"}
    hist = [{"content_md": "x", "created_at": "2026-11-01T10:00:00"}]
    assert summary_staleness(err, res("2026-11-01T09:00:00", "2026-11-01T11:00:00"), hist)["updated"] == 1
    assert summary_staleness(None, res("2026-11-01T11:00:00")) is None


def test_stale_summary_notice(group):
    c, aid = group["client"], group["aid"]
    save_group_summary(group["op"]["id"], 2, group["scope"], GROUP_MD, "test-model", 2)
    page = c.get(f"/analysis/{aid}").text
    assert "Сводка собрана до изменения разборов" not in page
    # Разбор пересоздали после сводки
    save_llm_qualitative(group["ids"][1], "## разбор", "test-model", data=_chat_data("Новый пункт"))
    page = c.get(f"/analysis/{aid}").text
    assert "Сводка собрана до изменения разборов: обновлено 1 разбор после неё." in page
    notice = page.split('class="rp-notice rp-stale"')[1].split("</div>")[0]
    assert f'action="/analysis/{aid}/summary"' in notice and "ai-form" in notice and "Пересоздать сводку" in notice
    assert "Сводка собрана до изменения разборов" in c.get(f"/analysis/{aid}/ai-status").json()["group"]
    # Сводку пересобрали — плашка ушла
    save_group_summary(group["op"]["id"], 2, group["scope"], GROUP_MD, "test-model", 2)
    assert "Сводка собрана до изменения разборов" not in c.get(f"/analysis/{aid}").text


OLD_GROUP_MD = ("## Сводка по группе (2 диалогов)\n\n**Общий уровень группы: 7.0 / 10** — ровно.\n\n"
                "### Сильные стороны группы\n- без давления\n- держит тон\n\n"
                "### Слабые стороны / точки роста\n- ирония не к месту\n  и длинные паузы\n- мало вопросов\n\n"
                "### Общий вердикт по группе\nГруппа рабочая.")


@pytest.mark.parametrize("md", [GROUP_MD + "Пример (Азат): собеседник: «развод» → оператор: «нет» → лучше: «Понимаю, нет»\n",
                                OLD_GROUP_MD])
def test_strip_hidden_group_md(md):
    """Каждый скрытый пункт исчезает из md сводки, остальные остаются."""
    from app.services import ai_feedback as fbsvc
    from app.services.group_view import parse_group_md
    items = fbsvc.group_items(parse_group_md(md))
    assert len(items) >= 4
    for t, o in items:
        h = fbsvc.item_hash(t, fbsvc.item_text(t, o))
        out = fbsvc.strip_hidden_group_md(md, {h})
        left = fbsvc.hashes_of(fbsvc.group_items(parse_group_md(out)))
        assert h not in left, (t, o)
        assert left == fbsvc.hashes_of(items) - {h}, (t, o)
        if t == "tip":
            assert "Пример (Азат)" not in out


def test_hidden_items_excluded_from_exports(group, admin_client):
    """Скрытые после спора пункты не попадают ни в .md, ни в выдержку PDF — ни у оператора, ни у админа."""
    import fitz
    c, aid = group["client"], group["aid"]
    save_group_summary(group["op"]["id"], 2, group["scope"], GROUP_MD, "test-model", 2)
    page = c.get(f"/analysis/{aid}").text
    hide = {}
    for t in ("weakness", "g_weak", "tip"):
        target, text = _fb_text(page, t)
        kind = "analysis" if t == "weakness" else "group"
        r = c.post(f"/analysis/{aid}/feedback", headers=group["csrf"],
                   data={"kind": kind, "aid": target, "item_type": t, "item_text": text, "comment": f"спор {t}"})
        assert r.status_code == 200, r.text
        hide[t] = text
    md_before = c.get(f"/analysis/{aid}/export").text
    assert "Слишком длинные сообщения" in md_before and "скепсис к собеседнику" in md_before.lower()
    assert "Признать риск" in md_before

    token = extract_csrf(admin_client.get("/admin/feedback").text)
    for f in list_ai_feedback("open"):
        if f["comment"].startswith("спор ") and f["operator_id"] == group["op"]["id"]:
            admin_client.post(f"/admin/feedback/{f['id']}/accept", data={"csrf_token": token})

    pdf_text = lambda cl: "".join(p.get_text() for p in fitz.open(
        stream=cl.get(f"/analysis/{aid}/digest.pdf?chats=1").content, filetype="pdf"))
    for cl in (c, admin_client):
        md = cl.get(f"/analysis/{aid}/export").text
        # Скрыт пункт в одном разборе — во втором разборе тот же текст остаётся
        assert md.count("Слишком длинные сообщения") == md_before.count("Слишком длинные сообщения") - 1
        assert "скепсис к собеседнику" not in md.lower() and "Признать риск" not in md
        assert "тёплый тон." in md.lower() and "Тёплый тон без давления" in md and "довод по сути" in md.lower()
        text = pdf_text(cl)
        assert "скепсис" not in text.lower() and "Признать риск" not in text
        assert text.count("Слишком длинные сообщения") == 1 and "Тёплый тон без давления" in text


def _dispute_and_accept(group, admin_client, page, types, comment="спор"):
    """Оспорить первый пункт каждого типа со страницы и принять спор админом. Возвращает {тип: текст}."""
    c, aid = group["client"], group["aid"]
    out = {}
    for t in types:
        target, text = _fb_text(page, t)
        kind = "group" if t in ("g_strength", "g_weak", "tip", "g_main") else "analysis"
        r = c.post(f"/analysis/{aid}/feedback", headers=group["csrf"],
                   data={"kind": kind, "aid": target, "item_type": t, "item_text": text, "comment": f"{comment} {t}"})
        assert r.status_code == 200, r.text
        out[t] = (target, text)
    token = extract_csrf(admin_client.get("/admin/feedback").text)
    for f in list_ai_feedback("open"):
        if f["operator_id"] == group["op"]["id"] and f["comment"].startswith(comment + " "):
            admin_client.post(f"/admin/feedback/{f['id']}/accept", data={"csrf_token": token})
    return out


def _itog(page: str) -> str:
    return page.split('id="ai-group"')[1].split('id="chats"')[0]


def test_all_hidden_keeps_structured_layout(group, admin_client):
    """Скрыли все «Получается / Мешает / Главное» — страница не проваливается в старый формат с полным текстом."""
    c, aid = group["client"], group["aid"]
    save_group_summary(group["op"]["id"], 2, group["scope"], GROUP_MD, "test-model", 2)
    page = c.get(f"/analysis/{aid}").text
    assert "Полный текст сводки" not in page
    _dispute_and_accept(group, admin_client, page, ("g_strength", "g_weak", "g_main"))
    itog = _itog(c.get(f"/analysis/{aid}").text)
    assert "Полный текст сводки" not in itog and "Главное, что улучшить" not in itog
    assert "тёплый тон" not in itog.lower() and "Как оператор проходит фазы продажи" in itog


def test_full_summary_text_hides_disputed_items(group, admin_client):
    """Старая сводка показывается полным текстом — скрытый пункт вырезан и там (кроме админа), и в опросе."""
    c, aid = group["client"], group["aid"]
    save_group_summary(group["op"]["id"], 2, group["scope"], OLD_GROUP_MD, "test-model", 2)
    page = c.get(f"/analysis/{aid}").text
    assert "Полный текст сводки" in page
    page_weak = re.findall(r'data-fb-type="g_weak" data-fb-text="([^"]*)"', page)
    assert "мало вопросов" in page_weak
    token = extract_csrf(admin_client.get("/admin/feedback").text)
    c.post(f"/analysis/{aid}/feedback", headers=group["csrf"],
           data={"kind": "group", "aid": str(aid), "item_type": "g_weak", "item_text": "мало вопросов", "comment": "есть вопросы"})
    fid = [f for f in list_ai_feedback("open") if f["comment"] == "есть вопросы"][0]["id"]
    admin_client.post(f"/admin/feedback/{fid}/accept", data={"csrf_token": token})
    for html_ in (_itog(c.get(f"/analysis/{aid}").text), c.get(f"/analysis/{aid}/ai-status").json()["group"]):
        assert "мало вопросов" not in html_ and "ирония не к месту" in html_ and "Полный текст сводки" in html_
    assert "мало вопросов" in _itog(admin_client.get(f"/analysis/{aid}").text)


def test_delete_report_cleans_feedback(group, admin_client):
    """Удаление отчёта: споры по его разборам удаляются (id переиспользуются), споры по сводке остаются
    и ведут на другой отчёт группы."""
    from app.db import delete_analysis, list_ai_feedback_for_analyses
    from app.routers import admin_feedback
    c, aid = group["client"], group["aid"]
    save_group_summary(group["op"]["id"], 2, group["scope"], GROUP_MD, "test-model", 2)
    page = c.get(f"/analysis/{aid}").text
    for t, kind in (("weakness", "analysis"), ("g_main", "group")):
        target, text = _fb_text(page, t)
        assert c.post(f"/analysis/{aid}/feedback", headers=group["csrf"],
                      data={"kind": kind, "aid": target, "item_type": t, "item_text": text,
                            "comment": f"удаление {t}"}).status_code == 200
    target, _ = _fb_text(page, "weakness")
    assert int(target) == aid  # страница открыта на первом разборе — его и удаляем
    # Повторная отправка того же спора тем же пользователем — без дубля
    r = c.post(f"/analysis/{aid}/feedback", headers=group["csrf"],
               data={"kind": "analysis", "aid": target, "item_type": "weakness", "item_text": _fb_text(page, "weakness")[1],
                     "comment": "удаление weakness"})
    assert r.json()["duplicate"] is True
    assert len([f for f in list_ai_feedback() if f["comment"] == "удаление weakness"]) == 1

    delete_analysis(aid)
    assert not list_ai_feedback_for_analyses([aid])
    g = [f for f in list_ai_feedback() if f["comment"] == "удаление g_main"]
    assert len(g) == 1 and g[0]["analysis_id"] is None
    adm = admin_client.get("/admin/feedback").text
    assert "удаление g_main" in adm and f"/analysis/{group['ids'][1]}#itog" in adm
    # Доступ к спору по сводке — по группе (scope), а не по удалённой странице
    owner = {"role": "admin", "operator_id": 99, "id": group["uid"]}
    assert admin_feedback._fb_row_allowed(owner, g[0]) and not admin_feedback._fb_row_allowed({**owner, "id": -1}, g[0])
    r = admin_client.post(f"/admin/feedback/{g[0]['id']}/accept",
                          headers={"X-CSRF-Token": extract_csrf(adm), "Accept": "application/json"})
    assert r.status_code == 200


def test_all_hidden_lists_show_neutral_dash(group, admin_client):
    """Скрыли единственный «мешает» и «пропущенный» — не пишем «Ничего не мешает» от имени ИИ,
    и цитата скрытого сигнала не всплывает в «Удачных фразах»."""
    c, aid = group["client"], group["aid"]
    page = c.get(f"/analysis/{aid}").text
    hidden = _dispute_and_accept(group, admin_client, page, ("weakness", "signal"), comment="пусто")
    target = hidden["weakness"][0]
    panel = c.get(f"/analysis/{aid}/ai-status").json()["panels"][target]
    assert "Ничего не мешает." not in panel and "Важных реплик собеседника оператор не пропустил." not in panel
    assert "а сколько это стоит" not in panel and "Удачные фразы" not in panel
    assert panel.count('<p class="rp-muted" style="margin: 0">—</p>') >= 2
    # Во втором разборе ничего не скрыто — там всё как было
    other = [i for i in group["ids"] if str(i) != target][0]
    assert "а сколько это стоит" in c.get(f"/analysis/{aid}/ai-status").json()["panels"][str(other)]


def test_strip_hidden_chat_drops_keep_phrase_of_hidden_signal():
    from app.services import ai_feedback as fbsvc
    d = {"missed_signals": [{"quote": "а сколько это стоит", "note": "промах", "suggested": "ответ"}],
         "keep_phrases": [{"quote": "А сколько это стоит", "why": "хорошо"}, {"quote": "другое", "why": "ок"}],
         "weaknesses": ["одно"]}
    h = fbsvc.item_hash("signal", fbsvc.item_text("signal", d["missed_signals"][0]))
    out = fbsvc.strip_hidden_chat(d, {h})
    assert out["missed_signals"] == [] and [k["quote"] for k in out["keep_phrases"]] == ["другое"]
    assert out["fb_stripped"] == ["missed_signals"] and d["missed_signals"]  # исходник не тронут


def test_staleness_counts_like_summary_builder():
    """Продажник: разбор без фаз сборщик сводки не берёт — и плашка его не считает."""
    from app.services import ai_jobs
    s = {"content_md": "x", "status": "done", "created_at": "2026-11-01T10:00:00", "n": 2}
    meta = lambda ts, phases=True: {"created_at": ts, "data": {"phases": {"reached": 2}} if phases else {"overall": 5}}
    rows = [{"analysis_id": i + 1, "ai_state": "done", "ai_meta": m} for i, m in enumerate(
        [meta("2026-11-01T09:00:00"), meta("2026-11-01T09:10:00"), meta("2026-11-01T11:00:00", phases=False)])]
    usable = lambda r: ai_jobs._summary_usable(r.get("ai_meta"), 2)
    assert summary_staleness(s, rows)["changed"]  # без отбора — ложная плашка
    assert summary_staleness(s, rows, usable=usable) is None
    # Набивщику фазы не нужны — там третий разбор считается
    assert summary_staleness(s, rows, usable=lambda r: ai_jobs._summary_usable(r.get("ai_meta"), 1))["updated"] == 1



def test_dispute_on_archived_summary_counts_as_outdated(group, admin_client: TestClient):
    """Спор по сводке старого формата (одна на все загрузки оператора): пункта в отчётах уже нет."""
    from app.db import add_ai_feedback
    from app.services import ai_feedback as fbsvc
    from app.services.group_view import parse_group_md
    from app.routers.admin_feedback import _fb_admin_items
    from app.db import list_ai_feedback
    legacy = f"u{group['uid']}"
    save_group_summary(group["op"]["id"], 2, legacy, GROUP_MD, "test-model", 2)
    items = fbsvc.group_items(parse_group_md(GROUP_MD))
    t, o = items[0]
    h = fbsvc.item_hash(t, fbsvc.item_text(t, o))
    fid = add_ai_feedback(None, "group", group["op"]["id"], 2, legacy, t, h, fbsvc.item_text(t, o), "не так", group["uid"])
    row = next(f for f in _fb_admin_items(list_ai_feedback("open")) if f["id"] == fid)
    assert row["in_report"] is False
