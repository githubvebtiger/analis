from __future__ import annotations
import statistics
from pathlib import Path
from typing import List, Dict, Tuple

from .models import ParsedChat, ChatMetrics, ClientProfile, OperatorProfile
from .parser import load_chat_auto
from .turns import attach_turns_to_chat, compute_response_times
from .validation import run_all_checks, ValidationError
from .metrics import compute_chat_metrics, format_seconds

def load_operator_chats(
    base_dir: Path,
    operator_id: str,
    operator_profile: OperatorProfile,
    operator_aliases: List[str]
) -> List[ParsedChat]:
    """
    Ожидаемая структура:
    base_dir / raw_chats / <operator_id> / <client_name> / *.json
    Или позже сделаем маппинг через profiles.
    Пока простая конвенция.
    """
    chats: List[ParsedChat] = []
    op_dir = base_dir / "raw_chats" / operator_id
    if not op_dir.exists():
        raise FileNotFoundError(f"No raw chats for operator {operator_id} at {op_dir}")

    for client_dir in sorted(op_dir.iterdir()):
        if not client_dir.is_dir():
            continue
        client_name = client_dir.name
        for json_file in sorted(client_dir.glob("*.json")):
            chat_id = f"{operator_id}:{client_name}:{json_file.stem}"
            chat = load_chat_auto(
                json_file,
                chat_id=chat_id,
                client_name=client_name,
                operator_account=operator_profile.accounts[0] if operator_profile.accounts else "Я",
                operator_aliases=operator_aliases
            )
            chats.append(chat)
    return chats

def process_chat(chat: ParsedChat, verbose_checks: bool = True) -> ParsedChat:
    """Полная обработка одного чата + обязательные проверки."""
    attach_turns_to_chat(chat)
    run_all_checks(chat, verbose=verbose_checks)
    return chat

def compute_all_metrics(chats: List[ParsedChat]) -> List[ChatMetrics]:
    return [compute_chat_metrics(c) for c in chats]

def collect_all_response_times(chats: List[ParsedChat]) -> List[float]:
    all_t: List[float] = []
    for c in chats:
        samples = compute_response_times(c)
        all_t.extend([s[2] for s in samples])
    return all_t

def build_client_profiles(chats: List[ParsedChat], metrics: List[ChatMetrics]) -> Dict[str, ClientProfile]:
    """Строит профили чатеров. Агрегирует все переписки одного клиента.
    Возвращает сводку: общее время ответа (медиана), соотношение текста, кол-во чатов.
    """
    profiles: Dict[str, ClientProfile] = {}
    times_by_client: Dict[str, List[float]] = {}

    for chat in chats:
        cl = chat.client_name
        if cl not in profiles:
            profiles[cl] = ClientProfile(client_name=cl)
            times_by_client[cl] = []
        p = profiles[cl]

        for t in compute_response_times(chat):
            times_by_client[cl].append(t[2])

        # record per-chat summary for profile
        p.per_chat_stats.append({
            "chat_id": chat.chat_id,
            "operator_turns": chat.num_turns_operator,
            "client_turns": chat.num_turns_client,
            "chars_op": chat.total_chars_operator,
            "chars_cl": chat.total_chars_client,
        })

    for m in metrics:
        p = profiles[m.client_name]
        p.add_chat_metrics(m)

    for cl, p in profiles.items():
        ts = times_by_client[cl]
        p.all_response_times = ts
        if ts:
            p.median_response_seconds = statistics.median(ts)
        p.n_responses_total = len(ts)
        p.finalize()

    return profiles

def full_analysis(
    chats: List[ParsedChat],
    operator_profile: OperatorProfile,
    verbose: bool = True
) -> Dict:
    """
    Главная функция анализа.
    1. Обрабатывает все чаты (прикрепляет тёрны)
    2. Прогоняет все проверки (включая кросс-валидацию)
    3. Считает метрики
    4. Строит профили клиентов
    5. Возвращает всё необходимое для отчёта
    """
    print("=== Обработка чатов и валидация (по методичке раздел 4) ===")
    processed = []
    for chat in chats:
        processed.append(process_chat(chat, verbose_checks=verbose))

    print("\n=== Расчёт метрик ===")
    metrics = compute_all_metrics(processed)

    # Кросс-валидация уже пройдена внутри process_chat
    # Дополнительно: глобальная проверка 11
    all_resp = collect_all_response_times(processed)
    if all_resp:
        median_all = statistics.median(all_resp)
    else:
        median_all = None

    client_profiles = build_client_profiles(processed, metrics)

    # Для оператора
    for cl, prof in client_profiles.items():
        if cl not in operator_profile.client_names:
            operator_profile.client_names.append(cl)
        for cid in prof.chat_ids:
            if cid not in operator_profile.chat_ids:
                operator_profile.chat_ids.append(cid)

    return {
        "operator": operator_profile,
        "chats": processed,
        "metrics": metrics,
        "client_profiles": client_profiles,
        "all_response_times": all_resp,
        "median_all_response": median_all,
        "n_all_responses": len(all_resp),
    }
