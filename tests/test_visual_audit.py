"""Визуальный аудит 23.12.2026: дата переписки из имени файла, группы проблем на странице «Внимание»."""
from app.services import attention
from app.web import file_date


def test_file_date_from_export_names():
    assert file_date("VK Иван Петров 2026-11-06 12-45.pdf") == "06.11.2026"
    assert file_date("VK_Иван_Петров_2026_10_09_17_24") == "09.10.2026"
    assert file_date("переписка.pdf") == ""
    assert file_date("2026-13-40.pdf") == ""        # не дата — пусто, а не «40.13.2026»
    assert file_date(None) == ""


def test_attention_issue_groups():
    data = {"phases": {"f2": {"status": "ok"}, "f3": {"status": "failed", "fails": ["Не ответил"]},
                       "f4": {"status": "ok"}},
            "continuation_chance": 2, "overall": 6.0}
    groups = [(i["group"], i["group_label"]) for i in attention.issues_for(data, 2)]
    assert groups == [("phase_f3", "Провал: Ф3 · возражения"), ("buy", "Низкая готовность купить"),
                      ("overall", "Низкая оценка ИИ")]
    # набивщик: шанс продолжения, а не готовность купить
    assert [i["group"] for i in attention.issues_for({"continuation_chance": 1}, 1)] == ["cont"]
