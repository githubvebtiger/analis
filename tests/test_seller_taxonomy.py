"""Справочник базы продажника и служебные мелочи вокруг него."""


def test_purposes_registered():
    from app.services.llm_usage import PURPOSES, PURPOSE_RU
    for p in ("seller_tag", "seller_check", "seller_note"):
        assert p in PURPOSES and PURPOSE_RU[p]


def test_auto_ai_moved_and_upload_uses_it(monkeypatch):
    from app.services import ai_auto
    from app.routers import upload
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert ai_auto.auto_ai() is True and upload._auto_ai() is True
    monkeypatch.setenv("AI_AUTO_BLOCKS", "off")
    assert ai_auto.auto_ai() is False and upload._auto_ai() is False
    monkeypatch.setenv("AI_AUTO_BLOCKS", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert ai_auto.auto_ai() is False


def test_seller_errors_are_plain_russian():
    import re
    from app import errors
    for name in ("SELLER_TAG_INTERRUPTED", "SELLER_BUDGET_OVER", "SELLER_NO_MESSAGES", "SELLER_TAXONOMY_UPDATED",
                 "SELLER_NO_ACCESS", "SELLER_NOT_FOUND", "SELLER_BUSY", "SELLER_NOTHING", "SELLER_NOTE_NOTHING"):
        text = getattr(errors, name)
        plain = re.sub(r"\{[^}]*\}", "", text)  # подстановки вроде {n} — не текст
        assert text and not any(c.isascii() and c.isalpha() for c in plain), name


from app.services import seller_taxonomy as T


def test_items_shape():
    codes = [i["code"] for i in T.ITEMS]
    assert len(codes) == len(set(codes)) == 22
    assert len(T.ERRORS) == 14 and len(T.STRENGTHS) == 8
    assert "e_reminders" in T.BY_CODE and "e_reminders" not in T.AI_CODES
    assert len(T.AI_CODES) == 21
    for i in T.ITEMS:
        assert i["kind"] in ("error", "strength") and i["section"] in T.SECTIONS
        assert i["title"] and isinstance(i["v"], int) and i["v"] >= 1
        assert i["code"] == "e_reminders" or i["desc"]


def test_code_na_by_phases_and_interim():
    # Дошли до Ф4 и проиграли её — Ф4-ошибки возможны
    assert T.code_na({"reached": 4, "f4": {"status": "failed"}}, interim=False) == set()
    # До Ф4 не дошли — Ф4-пункты и «оставил повод» без повода; «принял нет» — нет (бывает в Ф3)
    na = T.code_na({"reached": 3}, interim=False)
    assert na == {"e_direct_offer", "e_pushes", "e_devalues", "s_hook_back"}
    assert T.code_na(None, interim=False) == na                      # фаз нет — как не дошли
    # Переписка ещё идёт — финала не было
    na_i = T.code_na({"reached": 4}, interim=True)
    assert na_i == {"e_direct_offer", "e_pushes", "e_devalues", "e_dry_end", "s_accepts_no", "s_hook_back"}


def test_system_block_is_stable():
    a, b = T.taxonomy_text(), T.taxonomy_text()
    assert a == b and "e_goals" in a and "e_reminders" not in a
