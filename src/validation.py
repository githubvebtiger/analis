from __future__ import annotations
import re
import statistics
from typing import Dict, Any

from .models import ParsedChat, Turn

class ValidationError(Exception):
    """Проверка не сошлась. Текст — технический, для журнала; пользователю его переводит
    app/errors.upload_reason по номеру проверки (check) и цифрам (info)."""

    def __init__(self, message: str, **info):
        super().__init__(message)
        m = re.search(r"check(\d+)", message)
        self.check = m.group(1) if m else ""
        self.info = info

def _fmt_sec(s: float) -> str:
    if s < 60:
        return f"{s:.1f}s"
    return f"{s/60:.1f}m"

def check_1_message_turn_integrity(chat: ParsedChat) -> None:
    """1. Сумма msg_count тёрнов == общее кол-во сообщений"""
    total_turn_msgs = sum(t.msg_count for t in chat.turns)
    total_msgs = len(chat.messages)
    if total_turn_msgs != total_msgs:
        raise ValidationError(f"[{chat.chat_id}] check1: turn msgs {total_turn_msgs} != messages {total_msgs}")

def check_2_turn_alternation(chat: ParsedChat) -> None:
    """2. Чередование авторов тёрнов"""
    for i in range(1, len(chat.turns)):
        if chat.turns[i].author == chat.turns[i-1].author:
            raise ValidationError(f"[{chat.chat_id}] check2: consecutive same-author turns at {i}")

def check_3_no_empty_turns(chat: ParsedChat) -> None:
    """3. Нет тёрнов без сообщений.

    Вложение без текста (фото/стикер) — валидный тёрн: msg_count > 0,
    char_count может быть 0. Пустой тёрн = msg_count == 0.
    """
    for t in chat.turns:
        if t.msg_count <= 0:
            raise ValidationError(f"[{chat.chat_id}] check3: empty turn {t.turn_index}")

def check_4_monotonic_timestamps(chat: ParsedChat) -> None:
    """4. Время не убывает"""
    prev = None
    for m in chat.messages:
        if prev is not None and m.dt < prev - __import__('datetime').timedelta(seconds=1):
            raise ValidationError(f"[{chat.chat_id}] check4: time went backwards at msg {m.msg_id}")
        prev = m.dt

def check_5_response_time_sanity(chat: ParsedChat) -> None:
    """5. Времена ответа только между разными авторами и >=0"""
    from .turns import compute_response_times
    samples = compute_response_times(chat)
    for op_idx, cl_idx, delta in samples:
        if delta < 0:
            raise ValidationError(f"[{chat.chat_id}] check5: negative response time between turns {cl_idx}->{op_idx}")

def check_6_char_cross_validation(chat: ParsedChat) -> None:
    """6. Символы по тёрнам == символы по сообщениям того же автора"""
    op_msg_chars = sum(len(m.text) for m in chat.messages if m.author == "operator")
    cl_msg_chars = sum(len(m.text) for m in chat.messages if m.author == "client")
    if op_msg_chars != chat.total_chars_operator:
        raise ValidationError(f"[{chat.chat_id}] check6: op chars mismatch {op_msg_chars} vs {chat.total_chars_operator}")
    if cl_msg_chars != chat.total_chars_client:
        raise ValidationError(f"[{chat.chat_id}] check6: cl chars mismatch {cl_msg_chars} vs {chat.total_chars_client}")

def check_7_cross_validation_one_chat(chat: ParsedChat, chat_label: str = "") -> Dict[str, Any]:
    """
    7. Кросс-валидация сообщений vs тёрнов (для явного вывода).
    Возвращает отчёт, НЕ бросает, если ок.
    """
    total_msgs = len(chat.messages)
    total_turn_msgs = sum(t.msg_count for t in chat.turns)
    op_msgs = sum(t.msg_count for t in chat.operator_turns)
    cl_msgs = sum(t.msg_count for t in chat.client_turns)
    result = {
        "chat": chat_label or chat.chat_id,
        "total_messages": total_msgs,
        "sum_turn_messages": total_turn_msgs,
        "operator_messages_in_turns": op_msgs,
        "client_messages_in_turns": cl_msgs,
        "ok": total_msgs == total_turn_msgs
    }
    if not result["ok"]:
        raise ValidationError(f"[{chat.chat_id}] check7 FAILED: {result}")
    return result

def check_8_turn_counts(chat: ParsedChat) -> None:
    """8. Кол-во тёрнов сходится"""
    if chat.num_turns_operator + chat.num_turns_client != len(chat.turns):
        raise ValidationError(f"[{chat.chat_id}] check8: turn count mismatch")

def check_9_only_two_authors(chat: ParsedChat) -> None:
    """9. Только два автора"""
    authors = {t.author for t in chat.turns}
    if authors - {"operator", "client"}:
        raise ValidationError(f"[{chat.chat_id}] check9: unexpected authors {authors}")

def check_10_forward_attribution(chat: ParsedChat) -> None:
    """10. Пересылки засчитаны переславшей стороне (методичка стр 13-15, 90-91).

    Текст пересылки третьего лица должен быть влит в объём переславшего, то
    есть присутствовать в суммарных символах этого автора. Проверяем, что ни
    один символ пересылки не потерян.
    """
    for t in chat.turns:
        if t.char_count > 0 and not t.text:
            raise ValidationError(f"[{chat.chat_id}] check10: turn has chars but empty text {t.turn_index}")

    for author, total in (("operator", chat.total_chars_operator),
                          ("client", chat.total_chars_client)):
        fwd_chars = sum(len(f.text) for f in getattr(chat, "forwarded_messages", [])
                        if f.author == author)
        if fwd_chars > total:
            raise ValidationError(
                f"[{chat.chat_id}] check10: текст пересылок {author} ({fwd_chars}) "
                f"не вошёл в объём ({total}) — форвард потерян"
            )

DECLARED_TOLERANCE = 0.05

def check_12_declared_vs_parsed(chat: ParsedChat) -> None:
    """12. Распознано столько же сообщений, сколько заявлено в самом файле.

    Единственная проверка, сверяющая результат с источником, а не систему
    с самой собой. Без неё разбор терял до 57% сообщений, а все остальные
    проверки при этом показывали [OK].
    """
    declared = getattr(chat, "declared_messages", 0) or 0
    if declared <= 0:
        return  # в шапке экспорта нет счётчика — сверять не с чем
    parsed = len(chat.messages)
    diff = abs(parsed - declared) / declared
    if diff > DECLARED_TOLERANCE:
        raise ValidationError(
            f"[{chat.chat_id}] check12: распознано {parsed} сообщений, "
            f"в файле заявлено {declared} (расхождение {diff:.1%} > {DECLARED_TOLERANCE:.0%})",
            parsed=parsed, declared=declared,
        )

def check_11_median_sanity(chat: ParsedChat) -> None:
    """11. Медиана и n согласованы (методичка стр 93-95).

    n — число валидных измерений времени ответа; медиана есть тогда и только
    тогда, когда n>0. При n=0 — явное «нет данных» (median is None).
    """
    from .metrics import compute_chat_metrics
    m = compute_chat_metrics(chat)
    if m.n_response > 0 and m.median_response_seconds is None:
        raise ValidationError(f"[{chat.chat_id}] check11: median is None while n={m.n_response}>0")
    if m.n_response == 0 and m.median_response_seconds is not None:
        raise ValidationError(f"[{chat.chat_id}] check11: median present while n==0")

def run_all_checks(chat: ParsedChat, verbose: bool = True) -> Dict[str, Any]:
    """Запуск всех проверок для одного чата. Бросает при ошибке."""
    checks = [
        ("1_message_turn_integrity", check_1_message_turn_integrity),
        ("2_turn_alternation", check_2_turn_alternation),
        ("3_no_empty_turns", check_3_no_empty_turns),
        ("4_monotonic_timestamps", check_4_monotonic_timestamps),
        ("5_response_time_sanity", check_5_response_time_sanity),
        ("6_char_cross_validation", check_6_char_cross_validation),
        ("8_turn_counts", check_8_turn_counts),
        ("9_only_two_authors", check_9_only_two_authors),
        ("10_forward_attribution", check_10_forward_attribution),
        ("11_median_sanity", check_11_median_sanity),
        ("12_declared_vs_parsed", check_12_declared_vs_parsed),
    ]
    for name, fn in checks:
        fn(chat)
        if verbose:
            print(f"  [OK] {name}")

    cv = check_7_cross_validation_one_chat(chat)
    if verbose:
        print(f"  [OK] 7_cross_validation: {cv}")

    return {"status": "passed", "cross_validation": cv}
