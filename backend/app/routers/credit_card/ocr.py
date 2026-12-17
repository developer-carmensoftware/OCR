"""
OCR API Routes — thin HTTP layer.

Business logic lives in:
  app/services/credit_card/ocr.py         — stateless extract + task listing
  app/services/credit_card/extraction.py  — finalize_extraction / mark_task_failed
  app/services/shared/task.py             — shared OCRTask creation
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth import SessionInfo, get_current_session
from app.constants import Module
from app.context import current_document_ref
from app.database import async_session, get_db
from app.models import ExtractedCreditCardData, OCRTask, TaskStatus
from app.services.credit_card import ocr as ocr_service
from app.services.credit_card.extraction import finalize_extraction, mark_task_failed
from app.services.shared import audit as audit_service
from app.services.shared.audit import AuditAction
from app.services.shared.correction import get_correction_hints
from app.services.shared.credits import consume_document, refund_document
from app.services.shared.file import file_service
from app.services.shared.module_gate import assert_module_enabled
from app.services.shared.task import create_task
from app.utils.client_ip import get_client_ip
from app.utils.date_parsing import format_doc_date
from app.utils.pdf_utils import ensure_pdf_openable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/credit-card", tags=["Credit Card OCR"])

# Cap on files per extract request: each is read fully into memory, gets its own vision
# call and its own document credit, so an unbounded batch is an OOM vector and a billing surprise.
MAX_FILES_PER_EXTRACT = 10


def _task_to_dict(task: OCRTask) -> dict:
    return {
        "id": str(task.id),
        "original_filename": task.original_filename,
        "module_id": task.module_id,
        "status": task.status.value if hasattr(task.status, "value") else task.status,
        "ocr_engine": task.ocr_engine,
        "error_message": task.error_message,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
    }


@router.post("/extract", response_model=list[ExtractedCreditCardData])
async def extract_card(
    request: Request,
    files: list[UploadFile] = File(...),
    bank_code: str | None = Query(
        None, description="Bank code: BBL / KBANK / SCB / BAY / KTC / GHL / PAYPAL / SIAMPAY"
    ),
    pdf_password: str | None = Form(None, description="Password for an encrypted PDF"),
    session: SessionInfo = Depends(get_current_session),
):
    """Stateless extraction — reads files, calls LLM, returns JSON. Does NOT write to DB.

    DB sessions are scoped tightly so no pooled connection is held during the LLM call.
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")
    if len(files) > MAX_FILES_PER_EXTRACT:
        raise HTTPException(
            status_code=422,
            detail=f"Too many files: {len(files)} (max {MAX_FILES_PER_EXTRACT} per request)",
        )

    filenames = file_service.get_filenames_string(files)
    current_document_ref.set(filenames)
    await audit_service.log_action(
        session,
        AuditAction.EXTRACT,
        resource="credit_card",
        resource_id=filenames,
        ip_address=get_client_ip(request),
    )

    # Phase 1: validate + read all files into memory. PDFs are opened here so an
    # encrypted/corrupt PDF fails BEFORE consume_document(): a locked file must not burn a credit.
    file_data: list[tuple[str, bytes]] = []
    for upload_file in files:
        file_bytes, effective_name = await file_service.validate_and_read(upload_file)
        await ensure_pdf_openable(file_bytes, effective_name, pdf_password)
        file_data.append((effective_name, file_bytes))

    # Before any charge, so a disabled module costs nothing.
    await assert_module_enabled(Module.CREDIT_CARD_OCR)

    # One credit per file (each gets its own LLM call). The batch draws from a single
    # tier; refund_document reverses per file.
    charged = await consume_document(increment=len(file_data))

    # Phase 2: short-lived DB session for hints + task rows. A failure here means no LLM
    # call ran, so always refund.
    try:
        task_records: list[tuple[str, bytes, str]] = []
        async with async_session() as db:
            hints = await get_correction_hints(bank_code, db) if bank_code else {}
            for filename, file_bytes in file_data:
                task = await create_task(
                    db,
                    tenant_id=session.tenant_id,
                    module_id=Module.CREDIT_CARD_OCR,
                    original_filename=filename,
                    carmen_user_id=session.carmen_user_id,
                    # One per file, pages do not matter; 0 when consume_document failed open.
                    charged_docs=1 if charged else 0,
                )
                task_records.append((filename, file_bytes, str(task.id)))
    except Exception:
        # Every file was charged and none reached the LLM: give all of them back.
        await refund_document(charged, increment=len(file_data))
        raise

    # Phases 3 and 4: extract each file in parallel; return_exceptions keeps partial
    # success visible.
    async def process_single_task(
        filename: str, file_bytes: bytes, task_id: str
    ) -> ExtractedCreditCardData:
        try:
            extracted = await ocr_service.extract_stateless(
                file_bytes=file_bytes,
                original_filename=filename,
                bank_code=bank_code,
                hints=hints or None,
                task_id=task_id,
                pdf_password=pdf_password,
            )
            extracted.task_id = task_id
            return await finalize_extraction(
                extracted, task_id, session.tenant_id, bank_code, session.carmen_user_id
            )
        except Exception as exc:
            await mark_task_failed(task_id, exc)
            raise

    raw = await asyncio.gather(
        *[
            process_single_task(filename, file_bytes, task_id)
            for filename, file_bytes, task_id in task_records
        ],
        return_exceptions=True,
    )
    errors = [r for r in raw if isinstance(r, BaseException)]
    if errors:
        # Refund exactly the failed files, then surface the first error.
        await refund_document(charged, increment=len(errors))
        raise errors[0]

    return [r for r in raw if not isinstance(r, BaseException)]


@router.get("/tasks")
async def list_tasks(
    status: TaskStatus | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _session: SessionInfo = Depends(get_current_session),
):
    tasks, total = await ocr_service.get_all_tasks(db, status=status, limit=limit, offset=offset)
    return JSONResponse(content={"total": total, "tasks": [_task_to_dict(t) for t in tasks]})


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    result = await db.execute(
        select(OCRTask)
        .options(selectinload(OCRTask.credit_card))
        .where(
            OCRTask.id == task_id,
            OCRTask.tenant_id == session.tenant_id,
            OCRTask.deleted_at.is_(None),
        )
    )
    task = result.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found")

    card = task.credit_card
    card_data = None
    if card:
        card_data = {
            "id": str(card.id),
            "task_id": str(card.task_id),
            "bank_code": card.bank_code,
            "company_name": card.company_name,
            "bank_company_name": card.bank_company_name,
            "doc_date": format_doc_date(card.doc_date),
            "doc_no": card.doc_no,
            "branch_no": card.branch_no,
            "submitted_at": card.submitted_at.isoformat() if card.submitted_at else None,
            "created_at": card.created_at.isoformat() if card.created_at else None,
        }

    return JSONResponse(content={**_task_to_dict(task), "credit_card": card_data})
