"""Пункт 10 плана — «Брошенные чаты»: последнее слово за собеседником (services/dropped.py + витрина на /attention)."""
import time

from fastapi.testclient import TestClient

from app.db import create_user, ensure_operator, save_analysis, save_chat
from app.main import app
from app.services import dropped as D
from tests.conftest import login_client


def _uniq(p):
    return f"{p}_{time.time_ns()}"


def _mk(op, uid, client, tail):
    """Переписка с сохранённым транскриптом; tail — последняя строка сообщения."""
    lines = ["[01.10 10:00] Оператор: привет, как дела?", tail]
    tr = f"Переписка: Оператор ↔ {client}\n\n" + "\n".join(lines)
    chat_id = save_chat(op, client, f"{client}.pdf", len(lines), 2, {"transcript": tr})
    return save_analysis(chat_id, op, len(lines), len(lines), {}, {}, {}, stage=2, uploaded_by=uid,
                         batch_id=_uniq("b"))


def test_last_message_and_dropped_rows():
    tr_client = "Переписка: Оператор ↔ Ваня\n\n[01.10 10:00] Оператор: держите до цели\n[01.10 10:05] Ваня: ну я подумаю"
    tr_operator = "Переписка: Оператор ↔ Ваня\n\n[01.10 10:00] Оператор: держите\n[01.10 10:05] Ваня: ок\n[01.10 10:10] Оператор: жду"
    tr_voice = "Переписка: Оператор ↔ Ваня\n\n[01.10 10:00] Оператор: привет\n[01.10 10:05] Ваня: [вложение без текста ×1]"
    lm = D.last_message(tr_client)
    assert lm and not lm["operator"] and lm["text"] == "ну я подумаю" and not lm["empty"]
    assert D.last_message(tr_operator)["operator"]
    assert D.last_message(tr_voice)["empty"]
    assert D.last_message("") is None
    # Витрина — только «хвост за клиентом», транскрипт в отдачу не тащим
    rows = [{"id": 1, "transcript": tr_client}, {"id": 2, "transcript": tr_operator},
            {"id": 3, "transcript": tr_voice}]
    got = D.dropped_rows(rows)
    assert [r["id"] for r in got] == [1, 3]
    assert all("transcript" not in r or r["transcript"] is None for r in got)


def test_attention_page_shows_dropped():
    op = ensure_operator(_uniq("dr_op"))
    name = _uniq("dr_user")
    uid = create_user(name, "testpass12345", role="admin")
    c_left = _uniq("Ваня")       # последнее слово за клиентом — в витрине
    c_right = _uniq("Борис")     # последнее слово за оператором — мимо витрины
    _mk(op, uid, c_left, f"[01.10 10:05] {c_left}: ну я подумаю")
    _mk(op, uid, c_right, f"[01.10 10:10] Оператор: жду вашего решения")
    client = login_client(TestClient(app), name, "testpass12345")
    page = client.get("/attention").text
    assert "Брошенные чаты" in page
    assert c_left in page.split("Брошенные чаты", 1)[1]
    assert c_right not in page            # «хвост за оператором» — мимо витрины и списков