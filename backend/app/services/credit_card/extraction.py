"""Credit Card OCR Service — DB-write operations after LLM extraction.

Handles: duplicate check → CreditCard row creation → task status finalization.
"""

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.constants import DocType
from app.database import async_session
from app.models.orm import CreditCard, OCRTask, TaskStatus
from app.models.schemas import ExtractedCreditCardData
from app.services.credit_card.postprocess import (
    _BANK_STATEMENT_CODES,
    _clean_transaction_labels,
    _normalize_ar_settlement,
    _normalize_bay_statement,
    _normalize_fee_invoice,
    _strip_noncard_rows,
)
from app.utils.bank_detect import FEE_INVOICE_CODES, detect_bank_code
from app.utils.date_parsing import format_doc_date, parse_doc_date
from app.utils.db_helpers import has_submitted_doc

logger = logging.getLogger(__name__)


async def finalize_extraction(
    extracted: ExtractedCreditCardData,
    task_id: str,
    tenant_id: str,
    bank_code: str | None,
    carmen_user_id: str | None,
    doc_type: str = DocType.FEE_INVOICE,
    original_filename: str | None = None,
) -> ExtractedCreditCardData:
    """Duplicate check, persist CreditCard row, mark task COMPLETED. Returns updated extracted."""
    # Detection (same as the frontend's) only fills in a missing bank. The caller's bank stays
    # authoritative: the wizard's "Re-extract with <bank>" passes the user's choice, and a
    # merchant name the model leaks into the issuer field ("บริษัท โรงแรมกรุงเทพ จำกัด" → BBL)
    # would send a KTC fee invoice down the statement branch, whose non-zero-pay_amt filter
    # drops every row (a fee line carries pay_amt=null by design). It drives the normalizer
    # below but is NOT part of the duplicate key (see `has_submitted_doc`).
    resolved_bank_code = bank_code or detect_bank_code(
        model_bank_code=extracted.bank_code,
        bank_company_name=extracted.bank_company_name,
        bank_name=extracted.bank_name,
        company_name=extracted.company_name,
        doc_name=extracted.doc_name,
    )

    if doc_type == DocType.AR_RECONCILE:
        # By document, not bank: KBANK issues both this and the fee invoice, and only the
        # caller's rule knows which arrived.
        _normalize_ar_settlement(extracted, original_filename)
    elif resolved_bank_code and resolved_bank_code in FEE_INVOICE_CODES:
        _normalize_fee_invoice(extracted, resolved_bank_code)
    elif resolved_bank_code in _BANK_STATEMENT_CODES:
        _normalize_bay_statement(extracted)
    else:
        # Plain statement banks (BBL/KBANK/SCB) + undetected: drop any summary / WHT row the
        # LLM leaked into details, and check the rows against that TOTAL.
        _strip_noncard_rows(extracted, resolved_bank_code)

    # After the normalizers: they match on the raw label (`_is_summary_row` reads "TOTAL")
    # and would answer differently on a trimmed one. The wizard and email ingest both come
    # through here, so the mapping key the browser shows and the pipeline looks up agree.
    _clean_transaction_labels(extracted)

    parsed_date = parse_doc_date(extracted.doc_date)

    async with async_session() as db:
        if extracted.doc_no:
            # bank_code is not in this key: the wizard fills it from the user's dropdown, the
            # email job from the document (`email_automation.pipeline._run_document`), and a
            # disagreement produced two rows that both posted to Carmen. doc_date keeps two
            # banks reusing a doc_no apart: a false positive refuses a real document.
            #
            # doc_type is in it: KBANK prints one tax invoice number across the commission
            # tax invoice and the settlement report, and both post their own JV.
            extracted.is_duplicate = await has_submitted_doc(
                db,
                CreditCard,
                tenant_id=tenant_id,
                doc_no=extracted.doc_no,
                doc_date=parsed_date,
                doc_type=doc_type,
            )

        if not extracted.is_duplicate:
            card_id = uuid.uuid4()
            card = CreditCard(
                id=card_id,
                task_id=uuid.UUID(task_id),
                tenant_id=tenant_id,
                bank_code=resolved_bank_code or None,
                company_name=extracted.company_name,
                bank_company_name=extracted.bank_company_name,
                doc_date=parsed_date,
                doc_no=extracted.doc_no,
                branch_no=extracted.branch_no,
                submitted_at=None,
                carmen_user_id=carmen_user_id or None,
                doc_type=doc_type,
            )
            db.add(card)
            extracted.id = str(card_id)
            if parsed_date:
                extracted.doc_date = format_doc_date(parsed_date)
        else:
            extracted.id = None

        task_res = await db.execute(select(OCRTask).where(OCRTask.id == uuid.UUID(task_id)))
        task = task_res.scalar_one_or_none()
        if task:
            task.status = TaskStatus.COMPLETED  # type: ignore
            task.completed_at = datetime.now(UTC)  # type: ignore

        await db.commit()
    return extracted


async def mark_task_failed(task_id: str, exc: Exception) -> None:
    """Mark a task FAILED and record the error message."""
    logger.error("Failed to process OCR task %s: %s", task_id, exc)
    async with async_session() as db:
        task_res = await db.execute(select(OCRTask).where(OCRTask.id == uuid.UUID(task_id)))
        task = task_res.scalar_one_or_none()
        if task:
            task.status = TaskStatus.FAILED  # type: ignore
            task.error_message = str(exc)  # type: ignore
            await db.commit()
