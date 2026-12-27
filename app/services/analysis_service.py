"""
Analysis service - extracted business logic from main.py.
Keeps the web layer thin.
"""
from __future__ import annotations

import logging
import os
import tempfile
import unicodedata
import shutil
from pathlib import Path
from typing import List

import statistics
from fastapi import UploadFile

from src.vk_parser import load_vk_pdf
from src.parser import load_telegram_json
from src.tg_pdf_parser import (
    looks_like_telegram_pdf,
    looks_like_telegram_filename,
    load_telegram_pdf,
    _name_from_filename,
)
from src.turns import attach_turns_to_chat, compute_response_times
from src.validation import ValidationError, run_all_checks
from src.metrics import compute_chat_metrics
from src.qualitative import extract_feedback_quality
from src.analyzer import build_client_profiles
from src.models import ParsedChat
from app.errors import NoMessagesError, UploadFileError, upload_reason

logger = logging.getLogger("analis.upload")


def _load_chat(tmp_path: Path, orig_name: str, client_name: str | None, operator_aliases: List[str] | None = None) -> ParsedChat:
    # Имена файлов с macOS — в NFD («й» = «и» + знак краткости): приводим к NFC,
    # иначе имя собеседника не совпадёт с тем же именем в тексте переписки
    orig_name = unicodedata.normalize("NFC", orig_name or "")
    client_name = unicodedata.normalize("NFC", client_name) if client_name else client_name
    suffix = (tmp_path.suffix or Path(orig_name).suffix or "").lower()
    if suffix == ".json":
        # П.21: алиасы оператора — из имени, выбранного в форме (плюс привычные «Я»/«Me»):
        # раньше список был захардкожен, и оператор с другим именем уходил в собеседника
        aliases = list(operator_aliases or []) + ["Я", "я", "Me", "me"]
        chat = load_telegram_json(
            tmp_path,
            chat_id=f"tg:{tmp_path.stem}",
            client_name=client_name or _name_from_filename(orig_name) or Path(orig_name).stem or "Собеседник",
            operator_account="Я",
            operator_aliases=aliases,
        )
        if client_name:
            chat.client_name = client_name
        return chat
    file_name = _name_from_filename(orig_name)
    cname = client_name or file_name or None
    prefer_tg = looks_like_telegram_pdf(tmp_path) or looks_like_telegram_filename(orig_name)
    if prefer_tg:
        chat = load_telegram_pdf(
            tmp_path, client_name=cname, original_name=orig_name
        )
        if not chat.messages:
            vk = load_vk_pdf(tmp_path, client_name=cname)
            if vk.messages:
                chat = vk
    else:
        chat = load_vk_pdf(tmp_path, client_name=cname)
        if not chat.messages:
            tg = load_telegram_pdf(
                tmp_path, client_name=cname, original_name=orig_name
            )
            if tg.messages:
                chat = tg
    if (not chat.client_name or chat.client_name == "Неизвестный клиент") and file_name:
        chat.client_name = file_name
    return chat


def process_uploaded_pdfs(files: List[UploadFile], client_names: List[str] | None = None,
                          operator_aliases: List[str] | None = None) -> dict:
    """
    Core processing logic for uploaded VK PDFs or Telegram JSON exports.
    operator_aliases — имена/ники оператора из формы загрузки (п.21): по ним Telegram JSON
    распознаёт, где оператор, а где собеседник. None — прежние дефолты («Я»/«Me»).
    Returns rich analysis result (same structure as before for compatibility).
    """
    chats: List[ParsedChat] = []
    results = []

    for i, f in enumerate(files):
        orig_name = getattr(f, "filename", None) or f"file_{i+1}.pdf"
        suffix = Path(orig_name).suffix or ".pdf"
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                shutil.copyfileobj(f.file, tmp)
                tmp_path = Path(tmp.name)

            cname = client_names[i] if client_names and i < len(client_names) and client_names[i] else None
            try:
                if tmp_path.stat().st_size == 0:
                    raise NoMessagesError("empty")
                chat = _load_chat(tmp_path, orig_name, cname, operator_aliases)
                if not chat.messages:
                    raise NoMessagesError("none")
                if not any(m.author == "operator" for m in chat.messages):
                    raise NoMessagesError("operator")
                attach_turns_to_chat(chat)

                # MANDATORY checks - this is critical
                run_all_checks(chat, verbose=False)
            except Exception as e:
                # Пользователю — причина словами и имя файла; подробности — в журнал
                logger.warning("файл %r не принят: %s: %s", orig_name, type(e).__name__, e,
                               exc_info=not isinstance(e, (NoMessagesError, ValidationError)))
                raise UploadFileError(orig_name, upload_reason(e, orig_name)) from e

            metrics = compute_chat_metrics(chat)
            resp_samples = compute_response_times(chat)
            resp_times = [s[2] for s in resp_samples]

            qual = extract_feedback_quality(chat)

            time_series = []
            for s in resp_samples:
                time_series.append({
                    "turn_index": s[0],
                    "seconds": s[2]
                })

            results.append({
                "chat": chat,
                "metrics": metrics,
                "response_times": resp_times,
                "qualitative": qual,
                "time_series": time_series,
                "original_filename": orig_name,
            })
            chats.append(chat)
        finally:
            if tmp_path and tmp_path.exists():
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass  # best effort cleanup

    # Build aggregated client profiles
    all_metrics = [r["metrics"] for r in results]
    client_profiles = build_client_profiles(chats, all_metrics)

    # Operator aggregates
    all_resp = []
    for r in results:
        all_resp.extend(r["response_times"])

    declared = sum(getattr(c, 'declared_messages', 0) or 0 for c in chats)
    parsed = sum(len(c.messages) for c in chats)

    total_op_chars = sum(m.chars_operator for m in all_metrics)
    total_cl_chars = sum(m.chars_client for m in all_metrics)
    avg_ratio = (total_op_chars / total_cl_chars) if total_cl_chars > 0 else None
    total_n = sum(m.n_response for m in all_metrics)

    return {
        "results": results,
        "client_profiles": client_profiles,
        "operator": {
            "total_chats": len(chats),
            "total_messages": sum(len(c.messages) for c in chats),
            "total_turns": sum(len(c.turns) for c in chats),
            "median_response": statistics.median(all_resp) if all_resp else None,
            "n_responses": len(all_resp),
        },
        "declared_messages": declared,
        "parsed_messages": parsed,
        "avg_median_response": statistics.median(all_resp) if all_resp else None,   # по всем ответам, как в отчёте
        "total_op_chars": total_op_chars,
        "total_cl_chars": total_cl_chars,
        "avg_ratio": avg_ratio,
        "total_n": total_n
    }


# ---------- Результат одного файла → JSON для analyses.full_analysis_json ----------


def _safe_qual(q: dict) -> dict:
    if not q:
        return q
    qq = dict(q)
    elab = qq.get("elaboration")
    if hasattr(elab, "turn_index"):
        qq["elaboration"] = {
            "turn_index": elab.turn_index,
            "text": elab.text,
            "char_count": elab.char_count,
            "msg_count": getattr(elab, "msg_count", 0),
        }
    return qq


def _serialize_metrics(m) -> dict:
    return {
        "median_response_seconds": m.median_response_seconds,
        "min_response_seconds": m.min_response_seconds,
        "max_response_seconds": m.max_response_seconds,
        "n_response": m.n_response,
        "chars_operator": m.chars_operator,
        "chars_client": m.chars_client,
        "ratio_operator_over_client": m.ratio_operator_over_client,
        "n_dropped_negative": getattr(m, "n_dropped_negative", 0),
        "n_dropped_gap": getattr(m, "n_dropped_gap", 0),
        "n_attachments": getattr(m, "n_attachments", 0),
        "n_voice": getattr(m, "n_voice", 0),
    }


def _single_file_analysis(r) -> dict:
    m = r["metrics"]
    chat_obj = r["chat"]
    parsed_n = len(chat_obj.messages)
    declared_n = getattr(chat_obj, "declared_messages", parsed_n) or parsed_n
    ratio = m.ratio_operator_over_client if m.chars_client > 0 else None
    return {
        "declared_messages": declared_n,
        "parsed_messages": parsed_n,
        "avg_median_response": m.median_response_seconds,
        "total_op_chars": m.chars_operator,
        "total_cl_chars": m.chars_client,
        "avg_ratio": ratio,
        "total_n": m.n_response,
        "client_profiles": {},
        "results": [{
            "chat": {"client_name": chat_obj.client_name},
            "metrics": _serialize_metrics(m),
            "qualitative": _safe_qual(r.get("qualitative")),
            "original_filename": r.get("original_filename", "uploaded.pdf"),
        }],
    }
