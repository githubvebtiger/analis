from app.sanitize import render_md_safe, sanitize_html
from src.stage_slice import annotate_stage1
from app.security import get_password_hash, verify_password, needs_rehash


def test_markdown_strips_script():
    html = render_md_safe('ok <script>alert(1)</script> **bold**')
    assert "<script" not in html.lower()
    assert "alert" not in html
    assert "<strong>bold</strong>" in html or "<b>bold</b>" in html or "bold" in html


def test_sanitize_strips_onerror():
    out = sanitize_html('<img src=x onerror="alert(1)"><p>hi</p>')
    assert "onerror" not in out
    assert "<p>hi</p>" in out


def test_stage1_marks_alternatives():
    text = "[01.01 10:00] Оператор: какие у тебя альтернативы?\n[01.01 10:01] Иван: никакие"
    out = annotate_stage1(text)
    assert "НЕ УЧИТЫВАТЬ" in out
    assert "альтернатив" in out.lower()


def test_stage1_marks_script_offer_but_not_reply():
    text = ("[29.10 13:42] Оператор: Слушай, как тебе предложение обмениваться идеями, может, обсуждать какие-то направления по доходу?\n"
            "[29.10 13:50] Сергей: Давай, без проблем\n"
            "[29.10 14:00] Сергей: я бы обмениваться идеями не стал")
    lines = annotate_stage1(text).split("\n")
    assert "ФИНАЛЬНОЕ ПРЕДЛОЖЕНИЕ" in lines[-3]
    assert "[[" not in lines[-2] and "[[" not in lines[-1]   # ответ — финал, учитываем; реплику собеседника не метим


def test_stage1_offer_after_service_question_keeps_reply():
    text = ("[29.10 13:40] Оператор: а альтернативы какие-то рассматривал?\n"
            "[29.10 13:42] Оператор: Слушай, как тебе предложение обмениваться идеями?\n"
            "[29.10 13:50] Сергей: Давай\n"
            "[29.10 13:51] Оператор (переслал(а) от «X»): предлагаю обмен идеями")
    lines = annotate_stage1(text).split("\n")
    assert "НЕ УЧИТЫВАТЬ" in lines[-4] and "ФИНАЛЬНОЕ ПРЕДЛОЖЕНИЕ" in lines[-3]
    assert "[[" not in lines[-2]
    assert "ФИНАЛЬНОЕ" not in lines[-1]   # пересланное — не реплика оператора


def test_password_hash_roundtrip():
    h = get_password_hash("correct-horse-battery")
    assert h.startswith("pbkdf2$")
    assert verify_password("correct-horse-battery", h)
    assert not verify_password("wrong", h)
    assert not needs_rehash(h)


def test_legacy_sha256_still_verifies():
    import hashlib
    salt = "abcd"
    legacy = salt + ":" + hashlib.sha256((salt + "oldpass").encode()).hexdigest()
    assert verify_password("oldpass", legacy)
    assert needs_rehash(legacy)


def test_void_tags_have_no_end_tag():
    # «</br>» браузер читает как второй <br> — строки шли через пустую строку
    from app.sanitize import render_md_safe
    html = render_md_safe("a\nb\n\n---\n\nc")
    assert "</br>" not in html and "</hr>" not in html
    assert "<br>" in html and "<hr>" in html
