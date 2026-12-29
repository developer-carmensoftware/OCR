"""The review queue: a BU's own view of what email automation is holding for them.

Separate from `settings_api.py`, which answers Carmen's server by proving the customer's
raw Carmen token (`_caller` / `_resolve`). This one answers our own frontend, which holds
a session JWT, so it uses `get_current_session` like every tenant-facing route.

Only what a human needs to act on a parked document lives here; what a machine decided is
on the ledger row, visible at `#/admin/email`.

Design: docs/email-automation/07-human-in-the-loop.md
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import SessionInfo, get_current_session
from app.constants import DocType
from app.database import get_db
from app.exceptions import NotFoundError
from app.models.email_automation import EmailDocument
from app.models.identity import Tenant
from app.models.schemas import ExtractedCreditCardData
from app.models.schemas.common import Page
from app.models.schemas.email_automation import (
    ApproveIn,
    ApproveResult,
    RejectIn,
    ReviewDocument,
    ReviewDocumentDetail,
    ReviewStatus,
)
from app.services.credit_card import ar_reconcile as ar_svc
from app.services.email_automation import ingest_settings as es
from app.services.email_automation import review
from app.utils.pagination import paginate

router = APIRouter(prefix="/api/v1/email", tags=["Email Review"])

PENDING = "pending_review"

# Tab -> ledger statuses, grouped by what the answer means to the person looking:
#   review   needs you now
#   posted   went through: the evidence the automation works
#   problem  did not reach Carmen: `failed` (a gate or Carmen said no) and `rejected` (a
#            human said no) differ in who decided, not in what is now owed
#   skipped  the BU's own filename/sender rules said "not this file": free, mostly noise
TABS: dict[str, tuple[str, ...]] = {
    "review": (PENDING,),
    "posted": ("posted",),
    "problem": ("failed", "rejected"),
    "skipped": ("skipped", "received"),
}


@router.get("/documents", response_model=Page[ReviewDocument])
async def list_documents(
    tab: str = Query("review", description="review | posted | problem | skipped"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """One tab of this BU's mail, newest first.

    An unknown tab falls back to `review` rather than 400ing, so a stale bookmark lands on
    the useful tab.
    """
    statuses = TABS.get(tab, TABS["review"])
    stmt = (
        select(EmailDocument)
        .where(
            EmailDocument.tenant_id == uuid.UUID(str(session.tenant_id)),
            EmailDocument.status.in_(statuses),
        )
        .order_by(EmailDocument.created_at.desc())
    )
    rows, total = await paginate(db, stmt, limit, offset)
    return Page[ReviewDocument](
        total=total, limit=limit, offset=offset, data=[review.to_review_row(r) for r in rows]
    )


@router.get("/documents/{document_id}", response_model=ReviewDocumentDetail)
async def get_pending(
    document_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """One parked document, with the payload the review screen edits.

    The tenant filter is in the WHERE clause: this is the only endpoint returning extracted
    line items, and "not yours" must read as "no such row".
    """
    row = await db.scalar(
        select(EmailDocument).where(
            EmailDocument.id == document_id,
            EmailDocument.tenant_id == uuid.UUID(str(session.tenant_id)),
            EmailDocument.status == PENDING,
        )
    )
    if row is None:
        raise NotFoundError("This document is not waiting for review")
    payload = row.review_payload or {}
    doc_type = payload.get("doc_type") or DocType.FEE_INVOICE
    ar_jv = None
    if doc_type == DocType.AR_RECONCILE:
        built = await ar_svc.jv_for_document(
            db,
            str(session.tenant_id),
            str(row.bank_code) if row.bank_code else None,
            payload.get("extracted") or {},
        )
        ar_jv = built.model_dump() if built else None
    return ReviewDocumentDetail(
        **review.to_review_row(row).model_dump(),
        extracted=payload.get("extracted") or {},
        # Not in `_summarise`, which the list endpoint and `credit_card/activity.py` share.
        suggested=payload.get("suggested") or {},
        doc_type=doc_type,
        ar_jv=ar_jv,
    )


@router.get("/status", response_model=ReviewStatus)
async def review_status(
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """Which of the automation page's four states to render, in one call.

    `blockers` comes from the settings service, so the queue and settings screens agree on
    whether a BU is set up.
    """
    tenant = await db.get(Tenant, uuid.UUID(str(session.tenant_id)))
    if tenant is None:
        raise NotFoundError("Unknown business unit")
    row = await es.get_settings(db, tenant)
    body = await es.build_settings_response(db, tenant, row)
    # One grouped count for every tab.
    per_status = {
        r.status: r.n
        for r in (
            await db.execute(
                select(EmailDocument.status, func.count().label("n"))
                .where(EmailDocument.tenant_id == tenant.id)
                .group_by(EmailDocument.status)
            )
        ).all()
    }
    counts = {tab: sum(per_status.get(st, 0) for st in statuses) for tab, statuses in TABS.items()}
    return ReviewStatus(
        enabled=bool(body.get("enabled")),
        auto_post=bool(body.get("auto_post")),
        entitled=bool(body.get("entitled")),
        ingest_address=body.get("ingest_address"),
        blockers=list((body.get("status") or {}).get("blockers") or []),
        counts=counts,
    )


@router.post("/documents/{document_id}/approve", response_model=ApproveResult)
async def approve(
    document_id: uuid.UUID,
    body: ApproveIn,
    session: SessionInfo = Depends(get_current_session),
):
    """Post the document the reviewer just checked, under the BU's own credential.

    Synchronous: Carmen rejects JVs for reasons only the human sitting here can fix (a
    closed period, an unknown dept code).

    No `db` dependency: the service opens short sessions around the lock, the Carmen call
    and the ledger write, so a slow Carmen never holds a pooled connection (pool is 10;
    Supavisor caps the project at 15).
    """
    result = await review.approve_document(
        document_id,
        tenant_id=str(session.tenant_id),
        reviewer=session.carmen_user_id,
        reviewer_name=session.username,
        extracted=ExtractedCreditCardData.model_validate(body.extracted),
        rows=body.rows,
        post_input_tax_record=body.post_input_tax,
        input_tax=body.input_tax,
    )
    return ApproveResult(**result)


@router.post("/documents/{document_id}/reject", status_code=204)
async def reject(
    document_id: uuid.UUID,
    body: RejectIn,
    session: SessionInfo = Depends(get_current_session),
):
    """Terminal, and not a refund: the vision call ran, which is what the credit paid for.
    The reason is optional free text that reaches `#/admin/email`."""
    await review.reject_document(
        document_id,
        tenant_id=str(session.tenant_id),
        reviewer=session.carmen_user_id,
        reviewer_name=session.username,
        reason=body.reason,
    )
