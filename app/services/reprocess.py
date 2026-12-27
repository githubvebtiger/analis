"""Переразбор метрик старых переписок без исходного файла (п.26 плана improvement-волны).

Файлы загрузок не хранятся, но транскрипт переписки лежит в chats.raw_data. По нему
восстанавливаем сообщения и пересчитываем метрики (время ответа, объём текста, вложения) —
без обращения к ИИ. Разбор ИИ и разметку не трогаем: их пересоздают существующие функции.

Транскрипт — «[дд.мм чч:мм] Роль: текст», одно сообщение — одна строка (build_transcript).
Года в нём нет: ход времени восстанавливаем (месяц убывает — год +1). Транскрипты
с опущенной серединой («…середина переписки опущена…») и без текста — мимо переразбора:
метрики по обрезанному тексту были бы неверными."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from src.models import ParsedChat, RawMessage
from src.turns import attach_turns_to_chat
from src.metrics import compute_chat_metrics
from src.empty_mark import is_empty_mark
from app.db.connection import _db

logger = logging.getLogger("analis.reprocess")

RE_LINE = re.compile(
    r"^\[(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})\]\s*"
    r"(?P<role>.+?)(?:\s*\(переслал\(а\) от «(?P<fwd>.+?)»\))?:\s*(?P<text>.*)$"
)
TRUNCATED_MARK = "середина переписки опущена"


def messages_from_transcript(transcript: str) -> Tuple[List[RawMessage], Optional[str], bool]:
    """Транскрипт → сообщения, имя клиента из шапки, признак обрезанного текста.
    → (messages, client_name, truncated)."""
    msgs: List[RawMessage] = []
    client: Optional[str] = None
    truncated = False
    year = 2000
    prev_month: Optional[int] = None
    for line in (transcript or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if TRUNCATED_MARK in line:
            truncated = True
        m = RE_LINE.match(line)
        if not m:
            if client is None and line.startswith("Переписка:"):
                part = line.split("↔", 1)
                if len(part) == 2:
                    client = part[1].strip() or None
            continue
        day, month, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        if prev_month is not None and month < prev_month:
            year += 1                      # декабрь → январь
        prev_month = month
        try:
            dt = datetime(year, month, day, hh, mm)
        except ValueError:
            continue
        role = m.group("role").strip()
        text = (m.group("text") or "").strip()
        # Пометка «вложение без текста» — сообщение без своего текста (вложения не в объём);
        # «×N» — сколько таких вложений стояло одной строкой
        attachment_only = is_empty_mark(text)
        n_empty = int(re.search(r"×(\d+)", text).group(1)) if (attachment_only and "×" in text) else 1
        raw_text = "" if attachment_only else text
        msgs.append(RawMessage(
            msg_id=len(msgs) + 1,
            dt=dt,
            author="operator" if role == "Оператор" else "client",
            text=raw_text,
            is_forward=bool(m.group("fwd")),
            forwarded_from=(m.group("fwd") or None),
            raw={"attachment_only": attachment_only,
                 "attachments": ([text] * n_empty) if attachment_only else []},
        ))
    return msgs, client, truncated


def recompute_metrics(analysis_id: int) -> Optional[Dict]:
    """Пересчитать метрики одной переписки по сохранённому транскрипту и записать
    в analyses.metrics_json и full_analysis_json. Без обращения к ИИ.
    → сводка {"id", "n_messages", "chars_op", "chars_cl", "median"} или None — нечего переразматывать
    (нет текста / текст обрезан / сообщений не распознано); причина — в журнале."""
    with _db() as conn:
        row = conn.execute(
            "SELECT a.id, a.metrics_json, a.full_analysis_json, c.raw_data "
            "FROM analyses a JOIN chats c ON a.chat_id = c.id WHERE a.id = ?",
            (int(analysis_id),)).fetchone()
    if not row:
        return None
    try:
        data = json.loads(row["raw_data"] or "{}") or {}
    except (TypeError, ValueError):
        data = {}
    transcript = data.get("transcript")
    if not isinstance(transcript, str) or not transcript.strip():
        logger.info("reprocess %s: no transcript", analysis_id)
        return None
    msgs, client, truncated = messages_from_transcript(transcript)
    if truncated:
        logger.info("reprocess %s: transcript truncated, skipped", analysis_id)
        return None
    if len(msgs) < 2:
        logger.info("reprocess %s: too few messages (%s)", analysis_id, len(msgs))
        return None
    chat = ParsedChat(
        chat_id=f"reprocess:{analysis_id}",
        client_name=client or "Собеседник",
        operator_account="Я",
        messages=msgs,
    )
    attach_turns_to_chat(chat)
    m = compute_chat_metrics(chat)

    # Ключи metrics_json — как при загрузке (app/routers/upload.py)
    new_metrics = {
        "median": m.median_response_seconds,
        "min": m.min_response_seconds,
        "max": m.max_response_seconds,
        "n": m.n_response,
        "chars_op": m.chars_operator,
        "chars_cl": m.chars_client,
        "dropped_neg": m.n_dropped_negative,
        "dropped_gap": m.n_dropped_gap,
        "attachments": m.n_attachments,
        "voice": m.n_voice,
    }
    # В full_analysis_json метрики лежат в results[*].metrics — обновляем и их (их читает отчёт)
    try:
        fa = json.loads(row["full_analysis_json"] or "{}") or {}
    except (TypeError, ValueError):
        fa = {}
    if isinstance(fa, dict) and isinstance(fa.get("results"), list):
        from app.services.analysis_service import _serialize_metrics
        for res in fa["results"]:
            if isinstance(res, dict):
                res["metrics"] = _serialize_metrics(m)
        fa_json = json.dumps(fa, ensure_ascii=False, default=str)
    else:
        fa_json = None
    with _db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE analyses SET metrics_json = ?, full_analysis_json = ? WHERE id = ?",
                     (json.dumps(new_metrics, ensure_ascii=False), fa_json, int(analysis_id)))
    logger.info("reprocess %s: metrics recomputed (messages=%s chars_op=%s chars_cl=%s)",
                analysis_id, len(msgs), m.chars_operator, m.chars_client)
    return {"id": int(analysis_id), "n_messages": len(msgs), "chars_op": m.chars_operator,
            "chars_cl": m.chars_client, "median": m.median_response_seconds}


def recompute_batch(batch_id: str) -> Dict[str, int]:
    """Переразбор метрик всех переписок загрузки. → {"ok", "skipped"}."""
    with _db() as conn:
        rows = conn.execute("SELECT id FROM analyses WHERE batch_id = ? ORDER BY id", (batch_id,)).fetchall()
    ok = skipped = 0
    for r in rows:
        try:
            if recompute_metrics(int(r["id"])):
                ok += 1
            else:
                skipped += 1
        except Exception:
            logger.exception("reprocess %s failed", r["id"])
            skipped += 1
    return {"ok": ok, "skipped": skipped}