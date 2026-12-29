"""Демо-режим (DEMO_MODE=1): учётка администратора и комплект разобранных PDF при старте."""
from __future__ import annotations

import hashlib
import logging
import os
import uuid

from app.config import BASE_DIR, DEMO_MODE
from app.db import (
    count_users, create_user, ensure_operator, get_all_analyses, get_operator_by_name, get_user_by_username,
    save_analysis, save_chat,
)
from app.services.analysis_service import _single_file_analysis, process_uploaded_pdfs
from app.services.llm_analysis import build_transcript

logger = logging.getLogger("analis")


def _seed_accounts() -> None:
    if count_users() > 0:
        return
    if not DEMO_MODE:
        return
    pw = (os.getenv("ADMIN_PASSWORD") or "").strip()
    if not pw:
        logger.warning("DEMO_MODE включён, но ADMIN_PASSWORD пуст — учётки не создаём")
        return
    create_user("admin", pw, role="admin")
    ensure_operator("Демо-оператор")
    logger.info("Demo admin created")


def _seed_demo_chats() -> None:
    """В DEMO_MODE один раз разбираем комплект PDF, чтобы превью не было пустым."""
    if not DEMO_MODE:
        return
    if get_all_analyses(1):
        return
    op = get_operator_by_name("Демо-оператор")
    if not op:
        return
    admin = get_user_by_username("admin")
    pdfs = sorted(list((BASE_DIR / "data" / "dialogs").glob("VK *.pdf")) +
                  list(BASE_DIR.glob("VK *.pdf")))[:3]   # переписки в data/dialogs, запасной путь — корень
    if not pdfs:
        return
    handles = []
    try:
        from fastapi import UploadFile
        files = []
        for p in pdfs:
            fh = open(p, "rb")
            handles.append(fh)
            files.append(UploadFile(filename=p.name, file=fh))
        analysis = process_uploaded_pdfs(files)
        batch_id = uuid.uuid4().hex
        for idx, r in enumerate(analysis["results"]):
            chat_obj = r["chat"]
            try:
                transcript = build_transcript(chat_obj)
            except Exception:
                transcript = ""
            chat_id = save_chat(
                operator_id=op["id"],
                client_name=chat_obj.client_name,
                filename=r.get("original_filename", "uploaded.pdf"),
                message_count=len(chat_obj.messages),
                turn_count=len(chat_obj.turns),
                raw_summary={"turns": len(chat_obj.turns), "transcript": transcript},
                file_hash=hashlib.sha256(pdfs[idx].read_bytes()).hexdigest(),
            )
            save_analysis(
                chat_id=chat_id,
                operator_id=op["id"],
                declared=getattr(chat_obj, "declared_messages", 0) or len(chat_obj.messages),
                parsed=len(chat_obj.messages),
                metrics={
                    "median": r["metrics"].median_response_seconds,
                    "min": r["metrics"].min_response_seconds,
                    "max": r["metrics"].max_response_seconds,
                    "n": r["metrics"].n_response,
                    "chars_op": r["metrics"].chars_operator,
                    "chars_cl": r["metrics"].chars_client,
                },
                profiles={},
                qualitative={"engagement_count": len(r["qualitative"].get("engagement", []))},
                full_analysis=_single_file_analysis(r),
                batch_id=batch_id,
                stage=2,
                uploaded_by=admin["id"] if admin else None,
            )
        logger.info("Seeded %d demo chats", len(analysis["results"]))
    except Exception:
        logger.exception("demo chat seed failed")
    finally:
        for fh in handles:
            try:
                fh.close()
            except Exception:
                pass
