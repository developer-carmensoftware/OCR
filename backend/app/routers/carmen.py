"""
Carmen Proxy Router — thin HTTP layer for Carmen Cloud API calls.

All business logic and HTTP construction lives in `services/shared/carmen.py`.
Session injection (get_current_session) supplies the per-user Carmen token.
The one exception is `GET /ai-status`, which Carmen's page calls with the logged-in
user's Carmen token, the email Settings API way, since that user has no session here.
"""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SessionInfo, get_current_session
from app.constants import Module
from app.database import get_db
from app.exceptions import (
    DuplicateDocumentError,
    FieldValidationError,
    NotFoundError,
    ValidationError,
)
from app.models.orm import CreditCard, OCRTask, TenantCredit
from app.models.schemas import AiStatusOut
from app.models.schemas.credits import AiModule, AiTrial
from app.routers.auth import validate_token, validate_uri
from app.routers.email_automation.settings_api import Caller, _caller, _resolve
from app.services.ap_invoice.service import mark_invoice_submitted
from app.services.shared import audit as audit_service
from app.services.shared.audit import AuditAction
from app.services.shared.carmen import (
    CarmenAPIError,
    get_account_codes,
    get_departments,
    get_gl_prefix,
    get_period_list,
    get_tax_profiles,
    get_vendors,
    post_gljv,
    post_input_tax,
    post_invoice,
    put_gljv,
    put_input_tax,
)
from app.services.shared.credits import SIGNUP_GRANT_CREDITS, active_subscription, trial_used
from app.utils.client_ip import get_client_ip
from app.utils.db_helpers import has_submitted_doc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/carmen", tags=["Carmen"])


@asynccontextmanager
async def _carmen_errors(detail_prefix: str = ""):
    """Translate CarmenAPIError → HTTPException."""
    try:
        yield
    except CarmenAPIError as e:
        msg = f"{detail_prefix}: {e.detail}" if detail_prefix else e.detail
        logger.error("[carmen_proxy] Upstream HTTP %d: %s", e.status_code, e.detail)
        raise HTTPException(status_code=e.status_code, detail=msg) from e


@router.get("/account-codes")
async def proxy_account_codes(session: SessionInfo = Depends(get_current_session)):
    async with _carmen_errors():
        return await get_account_codes(session.carmen_token)


@router.get("/departments")
async def proxy_departments(session: SessionInfo = Depends(get_current_session)):
    async with _carmen_errors():
        return await get_departments(session.carmen_token)


@router.get("/gl-prefix")
async def proxy_gl_prefix(session: SessionInfo = Depends(get_current_session)):
    try:
        return await get_gl_prefix(session.carmen_token)
    except CarmenAPIError as e:
        return {"Data": [], "Status": f"upstream_{e.status_code}"}


def _is_uuid(value: str | None) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, TypeError):
        return False
    return bool(value)


async def _lock_card(
    db: AsyncSession, session: SessionInfo, credit_card_id: str | None
) -> CreditCard | None:
    """This session's tenant's card, locked FOR UPDATE until the request's session closes.

    None for an absent, malformed or cross-tenant id: the caller then posts without a
    guard or bookkeeping. The real wizard always sends a valid id.
    """
    if not credit_card_id:
        return None
    try:
        card_uuid = uuid.UUID(credit_card_id)
        tenant_uuid = uuid.UUID(session.tenant_id)
    except (ValueError, AttributeError):
        # Do not echo the value: it is unbounded request input (the wizard sends doc_no
        # here on a duplicate re-submit), and logging anything named credit_card_* trips
        # CodeQL's py/clear-text-logging-sensitive-data (a false positive: it is our own
        # row UUID, and the schema has no PAN column).
        logger.warning("Skipping duplicate guard / bookkeeping: credit_card_id is not a UUID")
        return None
    return (
        await db.execute(
            select(CreditCard)
            .where(
                CreditCard.id == card_uuid,
                CreditCard.tenant_id == tenant_uuid,
                CreditCard.deleted_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()


@router.post("/gljv")
async def proxy_gljv(
    request: Request,
    credit_card_id: str | None = None,
    doc_no: str | None = None,
    company_name: str | None = None,
    bank_code: str | None = None,
    branch_no: str | None = None,
    commis_amt: Decimal | None = None,
    tax_amt: Decimal | None = None,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    body = await request.json()

    # The card row is locked FOR UPDATE through the Carmen post and stamp, so two
    # concurrent submits serialize and the second is rejected.
    card = await _lock_card(db, session, credit_card_id)
    if card is not None:
        eff_doc = doc_no or card.doc_no
        # (a) this exact card already went to Carmen
        if card.submitted_at is not None:
            raise DuplicateDocumentError(
                f"Document number {eff_doc or ''} has already been submitted to Carmen."
            )
        # (b) a different card with the same (tenant, doc_no, doc_date) already submitted;
        # bank_code is not in the key (services/credit_card/extraction.py).
        if eff_doc and await has_submitted_doc(
            db,
            CreditCard,
            tenant_id=card.tenant_id,
            doc_no=eff_doc,
            doc_date=card.doc_date,
        ):
            raise DuplicateDocumentError(
                f"Document number {eff_doc} has already been submitted to Carmen."
            )

    async with _carmen_errors("Carmen Cloud JV ล้มเหลว"):
        res = await post_gljv(body, session.carmen_token)
        # The bookkeeping below must never turn a successful submit into an HTTP 500.
        # `Code == 0` is Carmen's success contract: a rejected JV must stay re-submittable.
        if res and res.get("Code") == 0 and card is not None:
            card.submitted_at = datetime.now(UTC)  # type: ignore[assignment]
            # Carmen returns the JV number in InternalMessage (as the email pipeline reads it).
            card.jv_no = str(res.get("InternalMessage") or "") or None  # type: ignore[assignment]
            if doc_no:
                card.doc_no = doc_no  # type: ignore[assignment]
            if company_name:
                card.company_name = company_name  # type: ignore[assignment]
            if bank_code:
                card.bank_code = bank_code  # type: ignore[assignment]
            if branch_no:
                card.branch_no = branch_no  # type: ignore[assignment]
            # What the input-tax record will claim, so a JV whose ACTX never followed can be
            # filed from the activity table.
            if commis_amt is not None:
                card.commis_amt = commis_amt  # type: ignore[assignment]
            if tax_amt is not None:
                card.tax_amt = tax_amt  # type: ignore[assignment]
            await db.commit()

            card_doc_no: str | None = card.doc_no  # type: ignore[assignment]

            # audit_logs, not logger.info: queryable by doc_no, and does not trip CodeQL.
            await audit_service.log_action(
                session,
                AuditAction.SUBMIT,
                resource="credit_card",
                resource_id=card_doc_no or str(card.id),
                ip_address=get_client_ip(request),
            )
        return res


@router.put("/gljv/{jvh_seq}")
async def proxy_update_gljv(
    jvh_seq: int, request: Request, session: SessionInfo = Depends(get_current_session)
):
    body = await request.json()
    async with _carmen_errors("Carmen Cloud JV update ล้มเหลว"):
        return await put_gljv(jvh_seq, body, session.carmen_token)


@router.get("/vendors")
async def proxy_vendors(session: SessionInfo = Depends(get_current_session)):
    async with _carmen_errors():
        return await get_vendors(session.carmen_token)


@router.get("/tax-profiles")
async def proxy_tax_profiles(session: SessionInfo = Depends(get_current_session)):
    async with _carmen_errors():
        return await get_tax_profiles(session.carmen_token)


@router.get("/period-list")
async def proxy_period_list(session: SessionInfo = Depends(get_current_session)):
    async with _carmen_errors():
        return await get_period_list(session.carmen_token)


@router.post("/input-tax")
async def proxy_create_input_tax(
    request: Request,
    credit_card_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    body = await request.json()
    # Same lock and no-guard fallback as the JV. With a card, a second filing is refused
    # before it reaches Carmen: a restored draft and the activity table can both file it.
    card = await _lock_card(db, session, credit_card_id)
    if card is None and _is_uuid(credit_card_id):
        # The card was deleted (or is another BU's). Filing would claim VAT for a document
        # that is gone, its JV likely voided; the no-guard path is only for callers with no id.
        raise NotFoundError("This document no longer exists, so its input tax cannot be filed.")
    if card is not None and card.input_tax_at is not None:
        raise DuplicateDocumentError(
            f"The input tax for document {card.doc_no or ''} has already been recorded in Carmen."
        )
    async with _carmen_errors("Carmen Input Tax ล้มเหลว"):
        res = await post_input_tax(body, session.carmen_token)
    if res and res.get("Code") == 0 and card is not None:
        # Carmen has the record; a failed stamp must not become an error whose retry is a second ACTX.
        try:
            card.input_tax_at = datetime.now(UTC)  # type: ignore[assignment]
            card.input_tax_by = session.carmen_user_id  # type: ignore[assignment]
            await db.commit()
        except Exception:
            logger.exception("[carmen_proxy] Input tax posted but input_tax_at not stamped")
    return res


@router.put("/input-tax/{rec_seq}")
async def proxy_update_input_tax(
    rec_seq: int, request: Request, session: SessionInfo = Depends(get_current_session)
):
    body = await request.json()
    async with _carmen_errors("Carmen Input Tax update ล้มเหลว"):
        return await put_input_tax(rec_seq, body, session.carmen_token)


@router.post("/invoice")
async def proxy_create_invoice(
    request: Request,
    ap_invoice_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    body = await request.json()
    async with _carmen_errors("Carmen Invoice ล้มเหลว"):
        res = await post_invoice(body, session.carmen_token)
        if res and res.get("Code", 0) >= 0 and ap_invoice_id:
            await mark_invoice_submitted(db, ap_invoice_id, session.tenant_id)
            await audit_service.log_action(
                session,
                AuditAction.SUBMIT,
                resource=Module.AP_INVOICE,
                resource_id=ap_invoice_id,
                ip_address=get_client_ip(request),
            )
        return res


@router.get("/ai-status", response_model=AiStatusOut)
async def ai_status(
    response: Response,
    uri: str = Query(..., max_length=255),
    bu: str = Query(..., min_length=1, max_length=64),
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
):
    """What Carmen needs to pick this BU's AI sales popup. Carmen owns the rule.

    Authenticated as the email Settings API is (`_caller`/`_resolve`, their limiters
    included): the logged-in user's Carmen token, proven against the BU's Carmen, or our
    admin JWT. A BU that never opened the app reads 0/30 with no modules once the token is
    proven against the `uri` it names. Read-only: no tenant, grant or session is created.
    """
    response.headers["Cache-Control"] = "private, max-age=300"
    try:
        tenant = await _resolve(db, caller, uri, bu)
    except ValidationError as exc:
        # FieldValidationError is a stored host failing the SSRF gate, not an unknown BU.
        if isinstance(exc, FieldValidationError) or caller.carmen_token is None:
            raise
        # ponytail: no rejection cache on this path; switch to settings_api._prove() once
        # PR #293 lands it.
        origin = await asyncio.to_thread(validate_uri, uri)  # blocking DNS, as /auth/exchange
        await validate_token(caller.carmen_token, origin)
        return AiStatusOut(paid=False, trial=AiTrial(used=0, total=SIGNUP_GRANT_CREDITS))

    credit = (
        await db.execute(
            select(TenantCredit.balance, TenantCredit.credits_purchased).where(
                TenantCredit.tenant_id == tenant.id
            )
        )
    ).first()
    # SUM(charged_docs), as the admin summary counts a module's documents: a task the
    # charge failed open on cost nothing. PMS writes no ocr_tasks (it is free).
    per_module = (
        await db.execute(
            select(OCRTask.module_id, func.sum(OCRTask.charged_docs))
            .where(OCRTask.tenant_id == tenant.id, OCRTask.deleted_at.is_(None))
            .group_by(OCRTask.module_id)
        )
    ).all()
    # Carmen sells two things: AP Invoice, and JV (every other module is Credit Card's).
    modules: dict[AiModule, int] = {}
    for module_id, docs in per_module:
        if docs:
            product: AiModule = "ap_invoice" if module_id == Module.AP_INVOICE else "jv"
            modules[product] = modules.get(product, 0) + int(docs)

    paid = (credit is not None and credit.credits_purchased > 0) or (
        await active_subscription(db, str(tenant.id)) is not None
    )
    trial = AiTrial(used=trial_used(credit.balance if credit else None), total=SIGNUP_GRANT_CREDITS)
    return AiStatusOut(
        paid=paid, trial=None if paid else trial, modules=dict(sorted(modules.items()))
    )
