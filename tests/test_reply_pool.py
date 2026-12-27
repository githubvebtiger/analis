"""Время ответа по оператору и загрузке: медиана по всем ответам сразу, пометки «мало данных» и «все ответы позже 2 часов»."""
from datetime import date

from src.reply_pool import chat_replies, pool

REF = date(2026, 11, 24)


def _text(waits, name="Иван"):
    """Переписка, где на каждое сообщение клиента оператор ответил через waits[i] минут."""
    out = [f"Переписка: Оператор ↔ {name}", ""]
    for i, w in enumerate(waits):
        out += [f"[{i + 1:02d}.10 08:00] {name}: вопрос", f"[{i + 1:02d}.10 {8 + w // 60:02d}:{w % 60:02d}] Оператор: ответ"]
    return "\n".join(out)


def test_all_replies_weigh_the_same():
    """Одна переписка с 9 быстрыми ответами и две с одним медленным: по всем ответам — 5 минут, а медиана медиан дала бы 60."""
    a = chat_replies(_text([5] * 9), REF, 9, 300)
    b, c = (chat_replies(_text([60]), REF, 1, 3600) for _ in range(2))
    r = pool([a, b, c])
    assert r["median"] == 300 and r["n"] == 11 and not r["few"] and not r["all_late"]


def test_few_and_all_late():
    few = pool([chat_replies(_text([5, 7, 9, 200]), REF, 3, 420)])
    assert few["few"] and few["median"] == 420 and (few["late_n"], few["late_total"], few["late_pct"]) == (1, 4, 25)
    late = pool([chat_replies(_text([200, 300]), REF, 0, None)])
    assert late["all_late"] and late["median"] is None and not late["few"] and late["late_pct"] == 100
    assert not pool([chat_replies(_text([5] * 5), REF, 5, 300)])["few"]


def test_empty():
    for r in (pool([]), pool([None]), pool([chat_replies(None)]), pool([chat_replies("без меток времени", REF)])):
        assert r["median"] is None and r["n"] == 0 and not r["few"] and not r["all_late"] and r["late_pct"] is None


def test_incomplete_text_uses_saved_median_with_weight():
    """В тексте 1 ответ, в файле было 6 — берём сохранённую медиану шесть раз."""
    a = chat_replies(_text([5]), REF, 6, 1200)
    assert a["times"] == [1200.0] * 6 and a["late"]["approx"]
    r = pool([a, chat_replies(_text([1] * 5), REF, 5, 60)])
    assert r["median"] == 1200 and r["late_approx"]
    assert pool([chat_replies(None, None, None, 60)])["few"]          # старая строка без числа ответов


def test_nearly_complete_text_keeps_real_times():
    """В тексте 5 из 6 ответов — берём настоящие времена, а не шесть одинаковых медиан."""
    a = chat_replies(_text([1, 1, 20, 40, 60]), REF, 6, 1200)
    assert a["times"] == [60, 60, 1200, 2400, 3600] and a["n"] == 6 and a["late"]["approx"]


def test_old_row_without_count_takes_it_from_text():
    a = chat_replies(_text([5] * 10 + [200, 200]), REF, None, None)
    assert a["n"] == 10 and a["late"] == {"n": 2, "total": 12, "approx": False}
    r = pool([a])
    assert r["median"] == 300 and r["total"] == 12 and not r["few"] and not r["all_late"]


def test_changed_gap_setting_does_not_mix_numbers(monkeypatch):
    """Порог выключили после загрузки: в тексте «своевременных» стало больше, чем посчитано, — остаётся сохранённое."""
    monkeypatch.setattr("src.late_replies.DEFAULT_SESSION_GAP_SECONDS", 0)
    assert chat_replies(_text([5, 5, 5, 600, 600]), REF, 3, 300)["times"] == [300.0] * 3


def test_duration_text_is_the_same_as_on_pages():
    from app.formatting import fmt_dur
    from app.web import templates
    dur = templates.env.get_template("_macros.html").module.dur
    for sec in (0, 20, 30, 40, 90, 340, 3570, 3600, 5400, 7199.5):
        assert fmt_dur(sec) == str(dur(sec)), sec


def test_single_chat_keeps_its_own_median():
    """По тексту 5 минут ровно, по файлу 5 мин 20 с: у загрузки из одной переписки — то же число, что у переписки."""
    assert pool([chat_replies(_text([5] * 5), REF, 5, 320), chat_replies(_text([200]), REF, 0, None)])["median"] == 320


def test_pct_is_never_falsely_zero_or_full():
    c = {"times": [1.0] * 500, "n": 500, "median": 1.0, "late": {"n": 1, "total": 501, "approx": False}}
    assert pool([c])["late_pct"] == 1
    c = {"times": [1.0], "n": 1, "median": 1.0, "late": {"n": 500, "total": 501, "approx": False}}
    assert pool([c])["late_pct"] == 99


# ── Страницы: одно и то же число везде ──
def test_same_number_on_all_pages():
    import csv
    import io
    import re
    from tests.test_features_nov import _uniq, _user      # первым: импорт приложения создаёт тестовую БД
    from app.db import delete_operator, ensure_operator, init_db, save_analysis, save_chat
    from app.services.seller_base import _load, upload_stats
    init_db()
    op = ensure_operator(_uniq("pool_op"))
    u, adm = _user("operator", op), _user("admin")
    batch = _uniq("b")
    try:
        aids = []
        for waits, med in (([5] * 9, 300), ([60], 3600), ([61], 3660), ([200, 300], None)):
            name = _uniq("Клиент")
            n = sum(w <= 120 for w in waits)
            chat_id = save_chat(op, name, f"{name}.pdf", 2, 2, {"transcript": _text(waits, name)})
            m = {"median_response_seconds": med, "min_response_seconds": med, "max_response_seconds": med, "n_response": n,
                 "chars_operator": 30, "chars_client": 10, "ratio_operator_over_client": 3.0}
            aids.append(save_analysis(
                chat_id, op, 2, 2, {"median": med, "min": med, "max": med, "n": n, "chars_op": 30, "chars_cl": 10}, {}, {},
                full_analysis={"results": [{"chat": {"client_name": name}, "qualitative": {}, "metrics": m}]},
                stage=2, uploaded_by=u["id"], batch_id=batch))
        # 11 ответов в пределах 2 часов, медиана 5 минут; ещё 2 из 13 позже (15 %)
        page = " ".join(u["client"].get(f"/analysis/{aids[0]}").text.split())
        assert "медиана ответа 5 мин · позже 2 часов — 2 из 13 ответов" in page
        assert re.search(r"По загрузке</td><td>5 мин</td>", page)
        assert "мало данных" in page and "все позже 2 ч" in page
        cab = " ".join(u["client"].get("/my").text.split())
        assert re.search(r'kpi-num">5 мин</div> <div class="kpi-label">Медиана ответа оператора', cab)
        assert "позже 2 ч — 15%" in cab and "все ответы позже 2 часов" in cab
        ad = " ".join(adm["client"].get(f"/admin/operator/{op}").text.split())
        assert ad.count(">5 мин<") >= 3 and "позже 2 ч — 15%" in ad and "все ответы позже 2 часов" in ad
        assert adm["client"].get("/admin").status_code == 200
        st = " ".join(adm["client"].get(f"/statistics?op={op}").text.split())
        assert re.search(r'kpi-num">5 мин</div> <div class="kpi-label">Медиана ответа</div>', st) and "мало данных" in st
        rows = list(csv.reader(io.StringIO(adm["client"].get(f"/statistics.csv?op={op}").content.decode("utf-8-sig")), delimiter=";"))
        assert sorted(r[-1] for r in rows[1:]) == ["", "все ответы позже 2 часов", "мало данных", "мало данных"]
        md = u["client"].get(f"/analysis/{aids[0]}/export").text
        assert "- Медиана ответа: 5 мин\n" in md and "(мало данных)" in md and "- Медиана ответа: все ответы позже 2 часов" in md
        assert "- Позже 2 часов: 2 из 2" in md
        s = upload_stats(_load(op))["reply"]
        assert (s["median"], s["n"], s["late_n"], s["late_total"]) == (300, 11, 2, 13)
    finally:
        delete_operator(op)


def test_other_users_replies_are_not_counted():
    from tests.test_features_nov import _uniq, _user
    from app.db import delete_operator, ensure_operator, init_db, save_analysis, save_chat
    from app.services.reply_stats import load_replies
    init_db()
    op = ensure_operator(_uniq("pool_scope"))
    a, b = _user("operator", op), _user("operator", op)
    try:
        ids = [save_analysis(save_chat(op, _uniq("К"), "x.pdf", 2, 2, {"transcript": "x"}), op, 2, 2, {"median": 60, "n": 5}, {}, {},
                             full_analysis={"results": []}, stage=2, uploaded_by=x["id"], batch_id=_uniq("b")) for x in (a, b)]
        assert set(load_replies(op)) == set(ids) and set(load_replies(op, a["id"])) == {ids[0]}
        assert set(load_replies(uploaded_by=b["id"])) == {ids[1]}
    finally:
        delete_operator(op)


def test_compare_does_not_judge_by_few_replies():
    from app.services.chat_compare import _reply_text
    from tests.test_chat_compare import _uniq  # noqa: F401
    few, late = pool([chat_replies(_text([5]), REF, 1, 300)]), pool([chat_replies(_text([200]), REF, 0, None)])
    assert _reply_text(few) == "5 мин · мало данных" and _reply_text(late) == "все ответы позже 2 часов"
    assert _reply_text(pool([])) is None
