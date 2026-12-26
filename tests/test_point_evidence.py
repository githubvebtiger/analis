"""Пример «где это было» под пунктами вывода ИИ на странице базы продажника (seller_base.point_evidence)."""
from app.services.seller_base import point_evidence


def _up(num, chats):
    return {"batch_id": f"b{num}", "num": num, "chats": [
        {"id": num * 10 + k, "client_name": name, "items": {code: it}} for k, (name, code, it) in enumerate(chats)]}


def test_error_now_quote_from_selected_upload():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "quote": "старое"})]),
           _up(2, [("Борис", "e_pushes", {"state": "yes", "quote": ""}),
                   ("Вика", "e_pushes", {"state": "yes", "quote": "давай уже бери"})])]
    e = point_evidence("e_pushes", False, ups, 1)
    assert e["kind"] == "quote" and e["when"] == "now" and e["num"] == 2
    assert e["client_name"] == "Вика" and e["quote"] == "давай уже бери" and e["more"] == 1


def test_error_gone_falls_back_to_earlier_upload():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "quote": "давай бери"})]),
           _up(2, [("Борис", "e_pushes", {"state": "no"})])]
    e = point_evidence("e_pushes", False, ups, 1)
    assert e["when"] == "before" and e["num"] == 1 and e["client_name"] == "Анна"


def test_fixed_error_in_praise_shows_how_it_was():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "quote": "было так"})]),
           _up(2, [("Борис", "e_pushes", {"state": "yes", "quote": "и сейчас"})])]
    e = point_evidence("e_pushes", True, ups, 1)
    assert e["when"] == "before" and e["quote"] == "было так"


def test_missing_strength_lists_clients():
    ups = [_up(1, [(n, "s_accepts_no", {"state": "no"}) for n in ("А", "Б", "В", "Г", "Д")])]
    e = point_evidence("s_accepts_no", False, ups, 0)
    assert e["kind"] == "missed" and e["names"] == ["А", "Б", "В"] and e["rest"] == 2


def test_nothing_found_or_unknown_code():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "na"})])]
    assert point_evidence("e_pushes", False, ups, 0) is None
    assert point_evidence("nope", False, ups, 0) is None


def test_fixed_error_on_first_upload_shows_nothing():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "quote": "сейчас"})])]
    assert point_evidence("e_pushes", True, ups, 0) is None


def test_user_override_does_not_borrow_stale_ai_quote():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "source": "user", "ai_state": "no", "quote": "о другом"})])]
    e = point_evidence("e_pushes", False, ups, 0)
    assert e["kind"] == "names" and e["names"] == ["Анна"]
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "source": "user", "ai_state": "yes", "quote": "та же"})])]
    assert point_evidence("e_pushes", False, ups, 0)["quote"] == "та же"


def test_strength_in_praise_falls_back_to_earlier_upload():
    ups = [_up(1, [("Анна", "s_warm", {"state": "yes", "quote": "тепло"})]), _up(2, [("Борис", "s_warm", {"state": "no"})])]
    e = point_evidence("s_warm", True, ups, 1)
    assert e["when"] == "before" and e["quote"] == "тепло"


def test_odd_code_values():
    ups = [_up(1, [("Анна", "e_pushes", {"state": "yes", "quote": "x"})])]
    assert point_evidence(["e_pushes"], False, ups, 0) is None
    assert point_evidence(None, False, ups, 0) is None
