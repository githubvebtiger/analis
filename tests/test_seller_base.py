"""База продажника: итог по пункту, доли среди «был повод», статусы. Без БД — на готовых словарях."""
import json

from app.services import seller_base as B
from app.services import seller_progress as P


def _row(phases=None, interim=0, scale=2, overall=7.0, chance=5):
    return {"interim": interim, "llm_qualitative_json": json.dumps(
        {"md": "x", "data": {"phases": phases or {"reached": 4}, "scale": scale, "overall": overall,
                             "continuation_chance": chance, "scores": {"emotion": 7}}})}


def _tag(**states):
    return {"status": "done", "result_json": json.dumps({c: {"state": s, "v": 1, "quote": "q"} for c, s in states.items()})}


def test_chat_items_priority():
    items = B.chat_items(_row(phases={"reached": 3}), _tag(e_pushes="yes", e_goals="yes", s_warm="disputed"),
                         {"s_warm": "yes"}, rem={"errors": [{"label": "x", "when": ["01.10 10:00"]}]})
    assert items["e_pushes"]["state"] == "na" and items["e_pushes"]["source"] == "code"   # Ф4 не было — код главнее ИИ
    assert items["e_goals"]["state"] == "yes" and items["e_goals"]["source"] == "ai"
    assert items["s_warm"]["state"] == "yes" and items["s_warm"]["source"] == "user"     # ручная главнее
    assert items["e_reminders"]["state"] == "yes"
    assert items["s_story"]["state"] == "untagged"
    assert B.chat_items(_row(), None, {}, rem=None)["e_reminders"]["state"] == "na"       # нет меток времени


def _upload(states):
    """states — список словарей {code: state} по перепискам загрузки."""
    chats = [{"items": {c: {"state": "untagged", "source": "", "v": None} for c in B.T.BY_CODE}, "data": {}, "metrics": {},
              "outcome": {}, "interim": False, "script": None} for _ in states]
    for ch, st in zip(chats, states):
        for c, s in st.items():
            ch["items"][c] = {"state": s, "source": "ai", "v": 1}
    return B.upload_stats(chats)


def _series(*pcts_and_n):
    """(доля «есть» в %, переписок с поводом) → статистика пункта e_goals по загрузкам."""
    out = []
    for pct, n in pcts_and_n:
        yes = round(pct * n / 100)
        out.append(_upload([{"e_goals": "yes"}] * yes + [{"e_goals": "no"}] * (n - yes))["items"]["e_goals"])
    return out


def test_share_counts_only_applicable():
    st = _upload([{"e_goals": "yes"}, {"e_goals": "no"}, {"e_goals": "na"}, {"e_goals": "disputed"}, {}])
    g = st["items"]["e_goals"]
    assert (g["yes"], g["applicable"], g["pct"], g["disputed"], g["untagged"]) == (1, 2, 50, 1, 1)


def _st(kind, *x):
    """Статус пункта на последней загрузке ряда (seller_progress) — код или None."""
    r = P.item_progress(kind, _series(*x), len(x) - 1)["status"]
    return r and r["code"]


def test_progress_error_statuses():
    assert _st("error", (60, 10), (10, 10)) == "improving"                 # 6 из 10 → 1 из 10
    assert _st("error", (60, 10), (0, 10)) == "fixed"
    assert _st("error", (60, 10), (0, 10), (0, 10)) == "holds"             # исправилось и держится
    assert _st("error", (0, 10), (50, 10)) == "new"
    assert _st("error", (20, 10), (70, 10)) == "worse"
    assert _st("error", (40, 10), (40, 10)) == "repeats"                   # изменения нет, ошибки есть
    assert _st("error", (40, 2), (40, 2)) == "few"                         # мало переписок с поводом
    assert _st("error", (0, 10), (0, 10)) is None                          # не было и нет
    assert _st("error", (60, 5), (0, 4)) == "maybe_better"                 # тенденция, но переписок мало


def test_progress_rollback_and_hold_counter():
    ser = _series((70, 10), (0, 10), (0, 10), (60, 10))
    assert P.item_progress("error", ser, 2)["status"]["n"] == 2            # «держится 2 загрузки»
    st = P.item_progress("error", ser, 3)["status"]
    assert st["code"] == "rollback" and "загрузки 2" in st["hint"]
    # откат не пропадает через загрузку, пока продажник не вернулся к лучшему уровню
    assert _st("error", (70, 10), (0, 10), (0, 10), (60, 10), (60, 10)) == "rollback"


def test_progress_windows():
    ser = _series((50, 4), (50, 4), (50, 4), (50, 4), (50, 4), (50, 4))
    ws, wr = P.windows(ser, 5)
    assert ws == (0, 1) and wr == (4, 5)                                   # начало до 8 переписок, недавно до 8
    assert P.windows(ser, 1) == ((0, 0), (1, 1))                           # две загрузки — начало и сейчас
    assert P.windows(ser, 0) == (None, (0, 0))                             # одна загрузка — сравнивать не с чем
    big = _series((50, 20), (50, 20), (50, 20))
    assert P.windows(big, 2) == ((0, 0), (2, 2))                           # хватает одной загрузки с каждой стороны
    empty_first = _series((50, 0), (100, 6), (0, 6))                      # в первой загрузке повода не было
    assert P.windows(empty_first, 2) == ((1, 1), (2, 2))                   # начало — с первой загрузки, где был повод
    small = _series((50, 2), (50, 2), (50, 2), (50, 2), (50, 3))
    assert P.windows(small, 4) == ((0, 2), (3, 4))                         # началу 6, недавно 5 — поровну, как вышло


def test_progress_strength_statuses():
    assert _st("strength", (0, 10), (60, 10)) == "appeared"
    assert _st("strength", (70, 10), (0, 10)) == "gone"
    assert _st("strength", (20, 10), (80, 10)) == "better"
    assert _st("strength", (90, 10), (30, 10)) == "dropped"
    assert _st("strength", (60, 10), (60, 10)) == "holds"                  # стабильно высоко — держится


def test_progress_probability():
    assert round(P.p_lower(2, 5, 1, 3), 2) == 0.57                         # 1 из 3 против 2 из 5 — почти монетка
    assert P.p_lower(6, 12, 2, 12) > 0.9
    assert abs(P.p_lower(3, 6, 3, 6) - 0.5) < 0.01


def test_mixed_versions_no_status():
    a = _series((40, 10))[0]
    b = dict(_series((10, 10))[0], versions=[1, 2], old=True)
    assert P.item_progress("error", [a, b], 1)["status"]["code"] == "old"


def test_old_uploads_left_out_of_comparison():
    ser = _series((90, 10), (90, 10), (60, 10), (0, 10))
    ser[0], ser[1] = dict(ser[0], old=True), dict(ser[1], old=True)       # первые две — по прежнему описанию
    assert P.item_progress("error", ser, 3)["status"]["code"] == "fixed"   # сравнение по загрузкам 3 и 4
    assert P.windows(ser, 3)[0] == (2, 2)


def test_late_start_item_gets_firm_status():
    """Пункт, у которого в первых загрузках не было повода, не застревает в «мало данных»."""
    ser = _series(*([(0, 0)] * 4 + [(100, 8)] * 3 + [(0, 8)] * 6))
    st = P.item_progress("error", ser, 12)["status"]
    assert st["code"] == "holds" and st["n"] >= 4
    assert P.windows(ser, 12)[0] == (4, 4)


def test_rollback_on_one_bad_upload_and_best_level():
    ser = _series((100, 8), (100, 8), (0, 8), (0, 8), (0, 8), (100, 4))
    assert P.item_progress("error", ser, 4)["status"]["code"] == "holds"
    assert P.item_progress("error", ser, 5)["status"]["code"] == "rollback"   # плохая загрузка — сразу откат
    # «похоже, лучше» после твёрдого улучшения не сбрасывает «держится»
    ser2 = _series((100, 8), (0, 8), (0, 2), (0, 2))
    assert P.item_progress("error", ser2, 3)["status"]["code"] in ("holds", "fixed")


def test_score_delta_scales():
    new = {"scale": "new", "overall": 7.0}
    old = {"scale": "old", "overall": 8.0}
    assert B.score_delta(new, dict(new, overall=7.5), "overall") == {"delta": 0.5, "note": ""}
    assert B.score_delta(old, new, "overall")["delta"] is None
    assert "шкал" in B.score_delta(old, new, "overall")["note"]


def test_build_page_and_list():
    from app import db
    from tests.test_seller_tags import _seller_chat
    b1, b2 = "bb1_" + str(id(object())), "bb2_" + str(id(object()))
    a1 = _seller_chat(batch=b1)
    op = db.get_analysis_by_id(a1)["operator_id"]
    conn = db.get_conn()
    conn.execute("UPDATE analyses SET created_at = '2026-10-01T10:00:00' WHERE id = ?", (a1,))
    conn.commit()
    conn.close()
    # Вторая загрузка того же оператора
    from app.db import save_analysis, save_chat, save_llm_qualitative
    chat = save_chat(op, "Вася", "v.pdf", 2, 2, {"transcript": "Переписка: Оператор ↔ Вася\n\n[02.10 10:00] Оператор: привет"})
    a2 = save_analysis(chat, op, 2, 2, {}, {}, {}, full_analysis={"results": [{"chat": {"client_name": "Вася"}}]},
                       stage=2, batch_id=b2)
    save_llm_qualitative(a2, "md", "m", data={"phases": {"reached": 2}, "scale": 2, "overall": 8.0})
    db.save_seller_tag(a1, None, {"src": "s", "result": {"e_goals": {"state": "yes", "v": 1, "quote": "q"}}, "raw": {},
                                  "phases": {}, "model": "m"})
    page = B.build_page(op, viewer={"role": "admin", "operator_id": None, "id": 1})
    assert [u["batch_id"] for u in page["uploads"]] == [b1, b2]
    assert page["sel_b"] == 1 and page["sel_a"] == 0
    goals = next(r for r in page["error_rows"] if r["code"] == "e_goals")
    assert (goals["cells"][0]["yes"], goals["cells"][0]["applicable"]) == (1, 1)
    assert B.build_page(op, a_batch=b2, b_batch=b1, viewer={"role": "admin", "operator_id": None, "id": 1})["sel_b"] == 0
    lst = B.build_list()
    assert any(s["operator_id"] == op and s["uploads"] == 2 for s in lst)


# --- замечания ревью задачи 7 ---

_ADMIN = {"role": "admin", "operator_id": None, "id": 1}


def _plain_chat(**kw):
    ch = {"items": {c: {"state": "untagged", "source": "", "v": None} for c in B.T.BY_CODE}, "data": {}, "metrics": {},
          "outcome": {}, "interim": False, "script": None}
    ch.update(kw)
    return ch


def _uploads_of(n, **kw):
    """n загрузок одного продажника (по одной переписке, по порядку дней) → (op, [analysis_id])."""
    from app import db
    from tests.test_seller_tags import _seller_chat
    ids = [_seller_chat(created_at="2026-10-01T10:00:00", **kw)]
    op = db.get_analysis_by_id(ids[0])["operator_id"]
    for k in range(1, n):
        ids.append(_seller_chat(operator_id=op, created_at=f"2026-10-0{1 + k}T10:00:00", **kw))
    return op, ids


def _sql(q, args):
    from app import db
    conn = db.get_conn()
    conn.execute(q, args)
    conn.commit()
    conn.close()


def test_script_share_keeps_precision():
    # доля 0..1, шаблон умножает на 100: 0.149 не должна стать 0.1 (14,9% → 10%)
    assert B.upload_stats([_plain_chat(script={"copied": 0.149})])["script"] == 0.149
    assert B._avg([7.26, 7.0]) == 7.1                                       # оценки — по-прежнему 1 знак


def test_thresholds_sure_vs_likely():
    # твёрдый статус — от SURE_N переписок с каждой стороны; при меньшем числе тот же сдвиг — только «похоже»
    assert _st("error", (100, 6), (0, 6)) == "fixed"
    assert _st("error", (100, 5), (0, 5)) == "maybe_better"
    assert _st("error", (50, 10), (40, 10)) == "repeats"                   # 5 из 10 → 4 из 10 — не изменение


def test_score_delta_no_scores_no_note():
    assert B.score_delta({"scale": "none", "overall": None}, {"scale": "none", "overall": None}, "overall") == \
        {"delta": None, "note": ""}


def test_state_as_of_upload():
    op, _ = _uploads_of(3)
    b1, b2, b3 = [u["batch_id"] for u in B.build_page(op, viewer=_ADMIN)["uploads"]]
    p = B.build_page(op, a_batch=b3, b_batch=b1, viewer=_ADMIN)           # на первую загрузку: сравнивать не с чем
    assert p["sel_a"] == p["sel_b"] == 0
    assert all(r["status"] is None for r in p["error_rows"] + p["strength_rows"])
    assert p["near"]["before"] is None and all(c["verdict"] is None for c in p["near"]["cmp"].values())
    assert all(len(r["cells"]) == 1 for r in p["error_rows"])             # история — только до выбранной загрузки
    p = B.build_page(op, a_batch=b3, b_batch=b2, viewer=_ADMIN)           # a= из старых ссылок не учитывается
    assert (p["sel_a"], p["sel_b"]) == (0, 1) and p["near"]["before"]["span"] == "загрузка 1"
    p = B.build_page(op, viewer=_ADMIN)
    assert (p["sel_a"], p["sel_b"]) == (1, 2) and p["near"]["recent"]["span"] == "загрузки 2–3"


def test_can_open_uploads_and_drill():
    op, ids = _uploads_of(2)
    stranger = {"role": "operator", "operator_id": None, "id": 987654321}
    for viewer, want in ((None, False), (stranger, False), (_ADMIN, True)):
        p = B.build_page(op, code="e_pushes", cell_batch=None, viewer=viewer)   # Ф4 не было → e_pushes «na» кодом
        assert [u["can_open"] for u in p["uploads"]] == [want, want]
        p = B.build_page(op, code="e_pushes", cell_batch=p["uploads"][0]["batch_id"], viewer=viewer)
        assert p["drill"]["chats"] and all(c["can_open"] is want for c in p["drill"]["chats"])


def test_shared_text_no_reminders_no_script(monkeypatch):
    import app.db
    import src.reminders
    import src.script_match
    monkeypatch.setattr(app.db, "list_scripts", lambda stage: [{"text": "скрипт"}])
    monkeypatch.setattr(src.reminders, "reminders", lambda text, ref=None: {"errors": [{"label": "x", "when": ["01.10"]}]})
    monkeypatch.setattr(src.script_match, "script_usage", lambda text, scripts: {"copied": 0.5, "own": 0.5, "flag": False})
    op, (single, shared) = _uploads_of(2)
    _sql("UPDATE analyses SET full_analysis_json = ? WHERE id = ?",
         (json.dumps({"results": [{"chat": {"client_name": "А"}}, {"chat": {"client_name": "Б"}}]}), shared))
    p = B.build_page(op, viewer=_ADMIN)
    chats = {c["id"]: c for u in p["uploads"] for c in u["chats"]}
    assert chats[single]["script"] == {"copied": 0.5, "own": 0.5, "flag": False}
    assert chats[single]["items"]["e_reminders"]["state"] == "yes"
    assert chats[shared]["script"] is None and chats[shared]["items"]["e_reminders"]["state"] == "na"


def test_count_failure_does_not_break_page(monkeypatch):
    import app.db
    import src.reminders
    import src.script_match

    def boom(*a, **kw):
        raise RuntimeError("сбой")
    monkeypatch.setattr(app.db, "list_scripts", lambda stage: [{"text": "скрипт"}])
    monkeypatch.setattr(src.reminders, "reminders", boom)
    monkeypatch.setattr(src.script_match, "script_usage", boom)
    op, (aid,) = _uploads_of(1)
    p = B.build_page(op, viewer=_ADMIN)
    ch = p["uploads"][0]["chats"][0]
    assert ch["script"] is None and ch["items"]["e_reminders"]["state"] == "na"


def test_note_untagged_counts_only_retaggable(monkeypatch):
    import app.db
    from tests.test_seller_tags import _seller_chat
    codes = ["none", "error", "interrupted", "running", "stale_text", "no_text", "no_messages", "analysis_newer", "done"]
    op, (first,) = _uploads_of(1)
    batch = app.db.get_analysis_by_id(first)["batch_id"]
    ids = [first] + [_seller_chat(operator_id=op, batch=batch) for _ in codes[1:]]
    by_id = dict(zip(ids, codes))
    monkeypatch.setattr(B, "tag_state", lambda row, tag: {"code": by_id.get(row["id"], "done"), "label": ""})
    monkeypatch.setattr(app.db, "get_seller_notes",
                        lambda op_id: {batch: {"batch_id": batch, "src": "x", "result_json": "{}"}})
    p = B.build_page(op, viewer=_ADMIN)
    assert p["note"]["untagged"] == 5
    t = p["uploads"][0]["tagging"]
    assert t["no_messages"] == 1 and t["analysis_newer"] == 1
    lst = next(s for s in B.build_list() if s["operator_id"] == op)
    assert lst["tagging"]["no_messages"] == 1 and lst["tagging"]["analysis_newer"] == 1 and lst["tagging"]["done"] == 1


def test_retag_old_when_new_item_untagged(monkeypatch):
    from app import db
    op, (part, full) = _uploads_of(2)
    db.save_seller_tag(part, None, {"src": "s", "result": {"e_goals": {"state": "yes", "v": 1, "quote": "q"}}, "raw": {},
                                    "phases": {}, "model": "m"})
    db.save_seller_tag(full, None, {"src": "s", "result": {c: {"state": "no", "v": B.T.BY_CODE[c]["v"]} for c in B.T.AI_CODES},
                                    "raw": {}, "phases": {}, "model": "m"})
    monkeypatch.setattr(B, "tag_state", lambda row, tag: {"code": "done", "label": ""})
    p = B.build_page(op, viewer=_ADMIN)
    assert part in p["retag_old"] and full not in p["retag_old"]


def test_no_batch_is_own_upload():
    op, (a1, a2) = _uploads_of(2)
    _sql("UPDATE analyses SET batch_id = NULL WHERE id IN (?, ?)", (a1, a2))
    p = B.build_page(op, viewer=_ADMIN)
    assert [u["batch_id"] for u in p["uploads"]] == [f"solo{a1}", f"solo{a2}"]
    p = B.build_page(op, code="e_pushes", cell_batch=f"solo{a1}", viewer=_ADMIN)
    assert [c["id"] for c in p["drill"]["chats"]] == [a1]


def test_list_card_fields():
    """Карточка списка: до трёх частых ошибок по убыванию, счёт к прошлой загрузке только при двух загрузках."""
    from app import db
    op, (first, second) = _uploads_of(2)
    for aid, st in ((first, "no"), (second, "yes")):
        db.save_seller_tag(aid, None, {"src": db.text_stamp(db.get_analysis_by_id(aid)),
                                       "result": {c: {"state": st, "v": B.T.BY_CODE[c]["v"]} for c in B.T.AI_CODES},
                                       "raw": {}, "phases": {"reached": 4}, "model": "m"})
    s = next(x for x in B.build_list() if x["operator_id"] == op)
    assert len(s["tops"]) <= 3 and s["tops"] == sorted(s["tops"], key=lambda e: -e["pct"])
    assert s["tally"] is not None and set(s["tally"]) == {"win", "lose"}
    assert "summary" not in s and s["n_last"] >= 1 and "f4" in s and s["near"]["recent"]["span"] == "загрузка 2"
    op1, _ = _uploads_of(1)
    assert next(x for x in B.build_list() if x["operator_id"] == op1)["tally"] is None


def test_list_card_focus_and_tally_count_maybe(monkeypatch):
    """Карточка: не больше трёх пунктов (2 «внимания» + улучшение); «похоже, …» входит в итог, как на плашках."""
    op, _ = _uploads_of(2)
    sts = [{"code": "maybe_worse", "tone": "muted"}, {"code": "maybe_better", "tone": "muted"},
           {"code": "rollback", "tone": "lose"}, {"code": "holds", "tone": "win"}, {"code": "few", "tone": "muted"},
           {"code": "repeats", "tone": "lose"}]
    n = len(B.T.ITEMS)
    it = iter(range(10 ** 6))      # у каждого продажника пункты идут по порядку T.ITEMS — n вызовов подряд
    monkeypatch.setattr(B.P, "item_progress", lambda kind, series, j, critical=False, sizes=None: {
        "status": dict(sts[(next(it) % n) % len(sts)], label="x"), "start": None, "recent": None})
    s = next(x for x in B.build_list() if x["operator_id"] == op)
    cnt = lambda codes: sum(1 for i in range(n) if sts[i % len(sts)]["code"] in codes)
    assert s["tally"] == {"win": cnt({"maybe_better", "holds"}), "lose": cnt({"maybe_worse", "rollback", "repeats"})}
    codes = [f["status"]["code"] for f in s["focus"]]
    assert len(codes) == 3 and codes == ["rollback", "rollback", "holds"]       # по важности; твёрдое улучшение раньше «похоже»


def test_list_card_pills_same_format():
    """Плашка пункта у всех «слово · сколько из скольких»: слово без своих цифр, цифры — по тем же загрузкам."""
    assert [B._often_word("e_reminders", p) for p in (12.5, 100 / 3, 62.5, 200 / 3, 75, 100)] == \
        ["Иногда", "Иногда", "Часто", "Часто", "Почти всегда", "Почти всегда"]
    assert B._often_word("e_pushes", 12.5) == "Критично"
    ser = _series((0, 8), (12, 8))
    st = P.item_progress("error", ser, 1, critical=True, sizes=[8, 8])["status"]
    sh = B._card_share("error", st, None, ser, [8, 8])
    assert (B._CARD_WORDS[st["code"]], sh["yes"], sh["applicable"], sh["first"], sh["last"]) == ("Критично", 1, 8, 2, 2)
    rec = {"yes": 7, "applicable": 8, "first": 2, "last": 2}
    assert B._card_share("strength", {"code": "holds"}, rec, ser, [8, 8]) is rec
    # у ошибки держится улучшение — «Держится» рядом с её названием читалось бы наоборот
    assert B._card_word("strength", {"code": "holds"}, rec) == "Держится"
    assert B._card_word("error", {"code": "holds"}, rec) == "Исправляется"
    assert B._card_word("error", {"code": "holds"}, dict(rec, yes=0)) == "Исправлено"
    # откат по последней загрузке — её цифры, а не разбавленные прошлыми
    ser = _series((87.5, 8), (0, 8), (0, 3), (33.4, 3))
    pr = P.item_progress("error", ser, 3)
    assert pr["status"]["code"] == "rollback" and pr["recent"]["applicable"] == 14
    assert B._card_share("error", pr["status"], pr["recent"], ser, [8, 8, 3, 3]) == {"yes": 1, "applicable": 3, "first": 4, "last": 4}


def test_point_advice_drops_numbers_lead():
    """Совет в выводе ИИ — без вступления с цифрами: они и статус стоят рядом на странице."""
    f = B.point_advice
    assert f("Было 2 из 6 (загрузка 1), стало 2 из 3 (загрузка 2), похоже, хуже. На сомнение отвечай.") == "На сомнение отвечай."
    assert f("Было 3 из 3 (загрузки 1–2), стало 5 из 5 (загрузка 3). Так и продолжай!") == "Так и продолжай!"
    assert f("Совет без цифр. Второе предложение.") == "Совет без цифр. Второе предложение."
    assert f("Было бы лучше в каждой загрузке напоминать. Пиши через день.").startswith("Было бы лучше")
    assert f("Было 2 из 6 (загрузка 1), стало 2 из 3.") == "Было 2 из 6 (загрузка 1), стало 2 из 3."   # больше нечего показать


def test_human_stages_names_stage_in_words():
    assert B.human_stages("все 5 переписок дошли до Ф4, но") == "все 5 переписок дошли до желания купить, но"
    assert B.human_stages("до  Ф4 теперь доходят") == "до желания купить теперь доходят"
    assert B.human_stages("Ф4 провалена; до Ф41") == "Ф4 провалена; до Ф41"
    assert B.human_stages(None) is None
    assert B.human_stages("До Ф4 дошли все; до фазы Ф4 — половина") == \
        "До желания купить дошли все; до желания купить — половина"


def test_upload_stats_tells_strict_seller_scale_apart():
    """Строгая шкала продажника (4) — своя: с разборами по шкале 2–3 баллы не сравниваем."""
    def up(*scales):
        return B.upload_stats([{"items": {c: {"state": "untagged", "source": "", "v": None} for c in B.T.BY_CODE},
                                "data": {"scale": s, "overall": 8.0, "continuation_chance": 5, "scores": {"emotion": 8}}, "metrics": {},
                                "outcome": {}, "interim": False, "script": None} for s in scales])
    a, b, c = up(2, 3), up(4, 4), up(3, 4)
    assert (a["scale"], b["scale"], c["scale"]) == ("new", "strict", "mixed")
    assert B.score_delta(a, b, "overall")["delta"] is None and B.score_delta(a, b, "overall")["note"]
    assert B.score_delta(b, up(4), "overall")["delta"] == 0
    # «готовность купить» строгая шкала не меняет — её тренд не прячем; со старой мягкой — прячем
    assert B.score_delta(a, b, "chance") == {"delta": 0, "note": ""} and B.score_delta(up(None), b, "chance")["note"]


def test_near_windows_and_verdicts():
    """«Недавно / до этого»: по две загрузки; проверка на случайность — та же, что у статусов пунктов."""
    five = [5] * 10
    assert P.near_windows(five, 0) == (None, (0, 0))
    assert P.near_windows(five, 1) == ((0, 0), (1, 1))
    assert P.near_windows(five, 2) == ((0, 0), (1, 2))
    assert P.near_windows(five, 4) == ((1, 2), (3, 4))
    assert P.near_windows(five, 9) == ((6, 7), (8, 9))
    assert P.prop_verdict(2, 10, 8, 10)["code"] == "better"
    assert P.prop_verdict(2, 10, 8, 10, good_up=False)["code"] == "worse"
    assert P.prop_verdict(1, 2, 2, 2)["code"] == "few"                 # меньше трёх переписок — не сравниваем
    assert P.prop_verdict(5, 10, 5, 10)["code"] == "same"
    assert P.mean_verdict([8.0] * 6, [6.0] * 6)["code"] == "worse"
    assert P.mean_verdict([8.0] * 6, [8.1] * 6)["code"] == "same"         # мельче 0,3 балла — шум
    assert P.mean_verdict([8.0] * 3, [7.0] * 3)["code"] in ("maybe_worse", "same")   # мало — не «уверенно»
    assert P.mean_verdict([8.0], [6.0] * 6)["code"] == "few"


def test_near_windows_take_third_upload_when_small():
    """Маленькие загрузки: две вместе меньше 8 переписок — берём третью, но не больше трёх и не в ущерб «до этого»."""
    assert P.near_windows([10] * 6, 5) == ((2, 3), (4, 5))             # большие — всегда по две, а не по одной
    assert P.near_windows([4] * 6, 5) == ((2, 3), (4, 5))              # ровно 8 — хватает двух
    assert P.near_windows([2] * 10, 9) == ((4, 6), (7, 9))             # по три, дальше не идём
    assert P.near_windows([8, 8, 2, 2, 2], 4) == ((0, 1), (2, 4))      # маленькие только последние
    assert P.near_windows([2, 2, 2, 8, 8], 4) == ((0, 2), (3, 4))      # маленькие только прежние
    assert P.near_windows([2, 2, 2, 2], 3) == ((0, 1), (2, 3))         # «до этого» осталось бы 2 — не забираем
    assert P.near_windows([6, 2, 2, 2], 3) == ((0, 0), (1, 3))         # осталось 6 — можно
    assert P.near_windows([6, 1, 1, 1, 6, 3, 4], 6) == ((2, 4), (5, 6))   # «до этого» — не вся история, а до 3 загрузок
    assert P.near_windows([2] * 10, 2) == ((0, 0), (1, 2))             # более поздние загрузки не влияют
    ser = _series((0, 8), (50, 2), (0, 2), (0, 2))                     # критичная ошибка — по тому же «недавно»
    st = P.item_progress("error", ser, 3, critical=True, sizes=[8, 2, 2, 2])["status"]
    assert st["label"] == "1 случай в загрузках 2–4"


def test_small_uploads_same_recent_everywhere(monkeypatch):
    """Маленькие загрузки: плитки, «Команда» и вкладка «Команда» берут одно и то же «недавно» — три загрузки."""
    def ups_of(op):
        def chat():
            return {"items": {c: {"state": "no", "source": "ai", "v": None} for c in B.T.BY_CODE},
                    "data": {"phases": {"reached": 2}}, "metrics": {}, "outcome": {}, "interim": False, "script": None,
                    "tag_state": {"code": "done"}, "operator_id": op, "operator_name": f"П{op}"}
        out = []
        for n in (8, 2, 2, 2):
            chats = [chat() for _ in range(n)]
            out.append({"chats": chats, "stats": B.upload_stats(chats), "at": "2026-12-01"})
        return out
    by = {op: ups_of(op) for op in (901, 902, 903)}
    nb = B.near_block(by[901], 3)
    assert nb["recent"]["span"] == "загрузки 2–4" and nb["before"]["span"] == "загрузка 1" and nb["stats_r"]["n"] == 6
    tm = B._team_from(by, 901, "", set())
    assert tm["n_ops"] == 2 and tm["n"] == 12
    monkeypatch.setattr(B, "_load", lambda op=None: [c for ups in by.values() for u in ups for c in u["chats"]])
    monkeypatch.setattr(B, "_uploads", lambda cs: by[cs[0]["operator_id"]])
    m = B._team_matrix()
    assert [(o["span"], o["n"]) for o in m["ops"]] == [("загрузки 2–4", 6)] * 3


def test_critical_errors_counted_one_by_one():
    """Критичная ошибка: хоть один случай «недавно» — статус «N случаев недавно» вместо доли."""
    ser = _series((0, 8), (12, 8))                 # 0 из 8 → 1 из 8: по доле — шум
    assert (P.item_progress("error", ser, 1)["status"] or {}).get("code") != "critical"
    st = P.item_progress("error", ser, 1, critical=True, sizes=[s["applicable"] for s in ser])["status"]
    assert st["code"] == "critical" and st["label"] == "1 случай в загрузке 2" and st["tone"] == "lose"
    one = _series((25, 4))
    assert P.item_progress("error", one, 0, critical=True, sizes=[s["applicable"] for s in one])["status"]["label"] == "1 случай в загрузке 1"
    three = _series((25, 4), (25, 4), (50, 4))      # «недавно» — две последние загрузки, как у карточек
    assert P.item_progress("error", three, 2, critical=True, sizes=[s["applicable"] for s in three])["status"]["label"] == "3 случая в загрузках 2–3"
    old = [dict(s, old=True) for s in _series((0, 4), (50, 4))]   # по прежнему описанию — поштучно всё равно считаем
    assert P.item_progress("error", old, 1, critical=True, sizes=[s["applicable"] for s in old])["status"]["n"] == 2
    clean = _series((50, 4), (0, 6))
    assert P.item_progress("error", clean, 1, critical=True, sizes=[s["applicable"] for s in clean])["status"]["code"] != "critical"
    assert P.ORDER["critical"] < P.ORDER["rollback"] and "e_legend" in B.T.CRITICAL


def test_near_block_pools_two_uploads_and_hides_scores_across_scales():
    def up(scale, overall, reach):
        chats = [{"items": {c: {"state": "untagged", "source": "", "v": None} for c in B.T.BY_CODE},
                  "data": {"scale": scale, "overall": o, "continuation_chance": 5, "scores": {"emotion": o},
                           "phases": {"reached": r}},
                  "metrics": {}, "outcome": {}, "interim": False, "script": None} for o, r in zip(overall, reach)]
        return {"chats": chats, "stats": B.upload_stats(chats)}
    ups = [up(4, [8] * 4, [4] * 4), up(4, [8] * 4, [4] * 4), up(4, [6] * 4, [2] * 4), up(4, [6] * 4, [2] * 4)]
    nb = B.near_block(ups, 3)
    assert nb["recent"]["span"] == "загрузки 3–4" and nb["before"]["span"] == "загрузки 1–2"
    assert nb["cmp"]["overall"]["now"] == 6.0 and nb["cmp"]["overall"]["before"] == 8.0
    assert nb["cmp"]["overall"]["verdict"]["code"] == "worse" and nb["cmp"]["f4"]["verdict"]["code"] == "worse"
    assert (nb["cmp"]["f4"]["before"], nb["cmp"]["f4"]["now"]) == (100, 0)
    ups[1] = up(2, [8] * 4, [4] * 4)                # «до этого» — смесь шкал: баллы не сравниваем, доли — да
    nb = B.near_block(ups, 3)
    assert nb["cmp"]["overall"]["verdict"]["code"] == "scale" and nb["cmp"]["f4"]["verdict"]["code"] == "worse"
    first = B.near_block(ups, 0)
    assert first["before"] is None and first["cmp"]["overall"]["verdict"] is None


def test_near_block_without_scores_says_nothing_about_scales():
    """В окнах нет оценок вовсе — сравнения баллов нет, а не «шкалы разные»."""
    def up():
        chats = [{"items": {c: {"state": "untagged", "source": "", "v": None} for c in B.T.BY_CODE},
                  "data": {"phases": {"reached": 2}}, "metrics": {}, "outcome": {}, "interim": False, "script": None}
                 for _ in range(3)]
        return {"chats": chats, "stats": B.upload_stats(chats)}
    nb = B.near_block([up(), up()], 1)
    assert nb["cmp"]["overall"]["verdict"] is None and nb["cmp"]["chance"]["verdict"] is None


def test_list_card_team_only_without_prev(monkeypatch):
    """Карточка списка: при одной загрузке рядом с цифрами — команда; с прошлой загрузкой — сравнение с ней, команды нет."""
    op1, _ = _uploads_of(1)
    op2, _ = _uploads_of(2)
    B._team_cache.clear()
    monkeypatch.setattr(B, "_team_from", lambda ups_by, op, ref_at, hidden: {
        "n_ops": 3, "f4": 50, "rem": 10, "overall": 7.0, "chance": 4.0, "scale": "old"})
    lst = {s["operator_id"]: s for s in B.build_list()}
    t = lst[op1]["team"]
    assert t["n_ops"] == 3 and t["f4"] == 50 and t["rem"] == 10
    assert t["overall"] is None and t["chance"] is None          # другая шкала — баллы команды рядом не ставим
    assert lst[op2]["team"] is None
    B._team_cache.clear()


def test_team_from_matches_team_block():
    """Команда в списке (из уже разобранных загрузок) — та же, что на странице продажника."""
    op1, _ = _uploads_of(1)
    _uploads_of(2)
    _uploads_of(1)
    B._team_cache.clear()
    by = {}
    for c in B._load(None):
        by.setdefault(c["operator_id"], []).append(c)
    ups_by = {op: B._uploads(cs) for op, cs in by.items()}
    ref = ups_by[op1][-1]["at"] or ""
    assert B._team_from(ups_by, op1, ref, B._hidden_ops()) == B.team_block(op1, ref)
    B._team_cache.clear()


def test_all_table_pools_early_uploads():
    """«Все загрузки таблицей»: до пяти загрузок — столбец на каждую; с шести ранние вместе, средние — по всем их перепискам."""
    op, _ = _uploads_of(6)
    ups = B.build_page(op, viewer=_ADMIN)["uploads"]
    cols = B.all_table_cols(ups)
    d1, d2 = (u["label"].split(" · ")[1] for u in ups[:2])
    assert cols[0]["label"] == f"Загрузки 1–2 · {d1}–{d2}" and len(cols) == 5
    assert cols[0]["stats"]["n"] == ups[0]["stats"]["n"] + ups[1]["stats"]["n"]
    assert [c["label"] for c in cols[1:]] == [u["label"] for u in ups[-4:]]
    assert [c["label"] for c in B.all_table_cols(ups[:5])] == [u["label"] for u in ups[:5]]
