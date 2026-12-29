"""
Tenant-facing top-up credit endpoints.

  GET  /api/v1/credits/packs               — purchasable pack catalog
  GET  /api/v1/credits/company-profile     — prefill buyer info (Carmen or last-invoice)
  POST /api/v1/credits/orders              — create order + PromptPay QR + proforma
  POST /api/v1/credits/orders/{id}/slip    — upload payment slip → awaiting_review
  GET  /api/v1/credits/orders              — list tenant's own orders (paged)
  GET  /api/v1/credits/orders/{id}         — single order detail
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SessionInfo, get_current_session
from app.database import get_db
from app.models.enums import BillingDocumentType, CreditOrderStatus
from app.models.orm import BillingDocument, CreditOrder, CreditPack
from app.models.schemas import (
    BillingDocumentResponse,
    CompanyProfileResponse,
    CreateOrderRequest,
    CreateOrderResponse,
    CreditOrderResponse,
    CreditPackResponse,
    Page,
    PaymentInfoResponse,
    QrPayloadResponse,
    SlipUploadResponse,
)
from app.services.billing import documents as bds
from app.services.billing import promptpay as promptpay_service
from app.services.billing import slip_storage as storage_service
from app.services.billing.slip_storage import StorageError
from app.services.shared import carmen as carmen_service
from app.services.shared.credits import annual_price, list_active_packs
from app.services.shared.file import FileService
from app.utils.image_processing import resize_if_needed
from app.utils.pagination import paginate
from app.utils.tax import vat_on_top

# Slips only need to be legible to a human; downscale + JPEG re-encode keeps the bucket
# small (more aggressive than the OCR path's 2200/92, since no LLM reads these).
_SLIP_MAX_DIMENSION = 1600
_SLIP_JPEG_QUALITY = 70

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/credits", tags=["Credits"])

# Orders still open: they block a new purchase and accept a slip or a self-serve cancel.
# Mirrors the partial unique index uq_credit_orders_one_open_per_tenant.
_OPEN_STATUSES = (CreditOrderStatus.IN_PROGRESS, CreditOrderStatus.ON_HOLD)


@router.get("/packs", response_model=list[CreditPackResponse])
async def list_packs(
    _session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """The active catalog (plans and top-ups) in display order."""
    return await list_active_packs(db)


@router.get("/company-profile", response_model=CompanyProfileResponse)
async def get_company_profile(
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """
    Return prefilled buyer company info for the order form.
    Tries Carmen first (if configured), then falls back to the last invoice snapshot.
    """
    cfg = await bds._fetch_billing_configs(db)
    carmen_data = await carmen_service.get_company_profile(session.carmen_token, db_cfg=cfg)
    if carmen_data.get("name"):
        return CompanyProfileResponse(**carmen_data, source="carmen")

    last = await bds.get_last_buyer_info(db, session.tenant_id)
    if last.get("name"):
        return CompanyProfileResponse(**last, source="last_invoice")

    return CompanyProfileResponse(source="form")


@router.get("/payment-info", response_model=PaymentInfoResponse)
async def get_payment_info(
    _session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """Company pay-to details (bank transfer + cheque) printed on the proforma."""
    return PaymentInfoResponse(**await bds.get_payment_info(db))


@router.post("/orders", response_model=CreateOrderResponse)
async def create_order(
    body: CreateOrderRequest,
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """
    Create a pending top-up order. Returns the PromptPay QR payload and a proforma invoice.
    Credits are NOT granted here — an admin approves the slip to fulfill.
    """
    has_open = (
        await db.execute(
            select(CreditOrder.id)
            .where(
                CreditOrder.tenant_id == session.tenant_id,
                CreditOrder.status.in_(_OPEN_STATUSES),
                CreditOrder.deleted_at.is_(None),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if has_open:
        raise HTTPException(
            status_code=409,
            detail="You have an active order. Complete or cancel it first.",
        )

    pack = (
        await db.execute(select(CreditPack).where(CreditPack.code == body.pack_code))
    ).scalar_one_or_none()
    if pack is None or not pack.is_active:
        raise HTTPException(status_code=404, detail="Credit pack not found")

    # No purchase guard: a smaller tier and annual to monthly are the buyer's call; the
    # cost is disclosed at slip upload, where money first turns on.
    # ponytail: no proration credit, the provider wants full price on every purchase;
    # services/shared/credits.py proration_credit() stays for an easy re-enable.

    # Annual = 12 months at a 10% discount; subscriptions only (top-ups never expire).
    is_annual = body.billing_period == "annual" and pack.kind == "subscription"
    billing_period = "annual" if is_annual else "monthly"
    net = annual_price(str(pack.price_thb)) if is_annual else Decimal(str(pack.price_thb))
    # Same rate the proforma uses, so amount_thb and billing_documents.total (sent to
    # Carmen by post_ar) stay equal.
    _sub, _vat, gross = vat_on_top(net, await bds.get_vat_rate(db))
    order = CreditOrder(
        tenant_id=session.tenant_id,
        pack_code=pack.code,
        credits=pack.credits,
        amount_thb=gross,
        billing_period=billing_period,
        proration_credit_thb=Decimal("0.00"),
        status=CreditOrderStatus.IN_PROGRESS,
        expires_at=datetime.now(UTC) + timedelta(days=14),
    )
    try:
        db.add(order)
        await db.flush()  # order.id is needed to issue the document
    except IntegrityError:
        # Lost a race to a concurrent create; the open-order unique index caught it.
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="You have an active order. Complete or cancel it first.",
        )

    # Buyer info: body override → Carmen → last invoice → empty
    buyer_override = body.buyer
    if buyer_override and buyer_override.name:
        buyer = bds.BuyerInfo(
            name=buyer_override.name,
            tax_id=buyer_override.tax_id,
            address=buyer_override.address,
            branch=buyer_override.branch,
            email=buyer_override.email,
            contact_name=buyer_override.contact_name,
            tel=buyer_override.tel,
        )
    else:
        cfg = await bds._fetch_billing_configs(db)
        carmen_data = await carmen_service.get_company_profile(session.carmen_token, db_cfg=cfg)
        if carmen_data.get("name"):
            buyer = bds.BuyerInfo(**carmen_data)
        else:
            buyer = await bds.get_last_buyer_info(db, session.tenant_id)

    proforma = await bds.issue_document(
        db,
        tenant_id=session.tenant_id,
        order_id=str(order.id),
        doc_type=BillingDocumentType.PROFORMA,
        pack_code=pack.code,  # type: ignore[arg-type]
        pack_description=(str(pack.description) if pack.description else f"{pack.credits} credits")
        + (" (Annual — 12 months)" if is_annual else ""),
        credits=pack.credits,  # type: ignore[arg-type]
        amount_thb=net,
        buyer=buyer,
    )

    promptpay_id = await bds.get_promptpay_id(db)
    if not promptpay_id:
        logger.warning("billing.promptpay_id not configured — QR payload will be empty")

    total_incl = float(gross)
    qr_payload = promptpay_service.build_payload(promptpay_id, total_incl) if promptpay_id else ""

    await db.commit()
    await db.refresh(order)
    await db.refresh(proforma)

    return CreateOrderResponse(
        order=CreditOrderResponse.model_validate(order),
        qr=QrPayloadResponse(
            payload=qr_payload,
            amount_thb=total_incl,
            promptpay_id=promptpay_id,
        ),
        proforma=BillingDocumentResponse.model_validate(proforma),
    )


@router.post("/orders/{order_id}/slip", response_model=SlipUploadResponse)
async def upload_slip(
    order_id: str,
    file: UploadFile,
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """
    Upload a payment slip for a pending order. Moves status to awaiting_review.
    Accepted: JPG, PNG, PDF (max MAX_FILE_SIZE_MB).
    """
    order = (
        await db.execute(
            select(CreditOrder).where(
                CreditOrder.id == order_id,
                CreditOrder.tenant_id == session.tenant_id,
                CreditOrder.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()

    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status not in _OPEN_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot upload slip for an order in status '{order.status}'",
        )

    # ponytail: the storage upload and the DB update are not atomic: a failed commit
    # orphans the slip, and FileService (no delete endpoint, new fileId per upload) leaks
    # the prior file on a re-upload. Orphans are small and rare; no cleanup job.
    data, _ = await FileService.validate_and_read(file)
    content_type = file.content_type or "application/octet-stream"

    allowed = {"image/jpeg", "image/png", "application/pdf"}
    if content_type not in allowed:
        raise HTTPException(status_code=422, detail=f"Unsupported file type: {content_type}")

    # PDFs pass through; if re-encoding fails keep the original bytes.
    if content_type in ("image/jpeg", "image/png"):
        try:
            data, content_type = resize_if_needed(
                data, max_dimension=_SLIP_MAX_DIMENSION, jpeg_quality=_SLIP_JPEG_QUALITY
            )
        except Exception:
            logger.warning("slip compression failed for order %s; storing original", order_id)

    # File under the order's creation month (yyyymm, UTC, as the proforma number
    # PF-YYYYMM-NNNN), not now(): the upload can fall in a later month.
    path = (order.created_at or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m")

    try:
        key = await storage_service.upload_slip(
            order_id=order_id,
            data=data,
            content_type=content_type,
            path=path,
        )
    except StorageError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    # Re-read FOR UPDATE and re-check status: an admin may decide the order during the
    # slow upload, and without this the write below would revert a PAID order to
    # IN_PROGRESS and let credits be granted twice (cancel_order locks for the same reason).
    await db.refresh(order, with_for_update=True)
    if order.status not in _OPEN_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot upload slip for an order in status '{order.status}'",
        )

    order.slip_object_key = key  # type: ignore[assignment]
    order.slip_uploaded_at = datetime.now(UTC)  # type: ignore[assignment]
    # A slip on a held order means the buyer engaged: back to the normal review queue.
    order.status = CreditOrderStatus.IN_PROGRESS  # type: ignore[assignment]
    await db.commit()

    return SlipUploadResponse(order_id=order_id, status=CreditOrderStatus.IN_PROGRESS.value)


@router.post("/orders/{order_id}/cancel", response_model=CreditOrderResponse)
async def cancel_order(
    order_id: str,
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """
    Discard a pending or awaiting-review order. FOR UPDATE guards against a concurrent
    admin approve/reject.
    """
    order = (
        await db.execute(
            select(CreditOrder)
            .where(
                CreditOrder.id == order_id,
                CreditOrder.tenant_id == session.tenant_id,
                CreditOrder.deleted_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()

    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status not in _OPEN_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot cancel an order in status '{order.status}'",
        )

    order.status = CreditOrderStatus.VOID  # type: ignore[assignment]
    order.deleted_at = datetime.now(UTC)  # type: ignore[assignment]
    await db.commit()
    await db.refresh(order)

    return CreditOrderResponse.model_validate(order)


@router.get("/orders", response_model=Page[CreditOrderResponse])
async def list_orders(
    open_only: bool | None = Query(
        None,
        description="None = every order; true = only open (in_progress/on_hold); false = only settled.",
    ),
    limit: int = Query(8, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """List this tenant's credit orders, newest first.

    `open_only` is a boolean, not a `status` filter, so the frontend does not re-declare
    `_OPEN_STATUSES` and drift from it.
    """
    stmt = select(CreditOrder).where(
        CreditOrder.tenant_id == session.tenant_id,
        CreditOrder.deleted_at.is_(None),
    )
    if open_only is True:
        stmt = stmt.where(CreditOrder.status.in_(_OPEN_STATUSES))
    elif open_only is False:
        stmt = stmt.where(CreditOrder.status.not_in(_OPEN_STATUSES))

    rows, total = await paginate(db, stmt.order_by(CreditOrder.created_at.desc()), limit, offset)
    return Page(
        total=total,
        limit=limit,
        offset=offset,
        data=[CreditOrderResponse.model_validate(r) for r in rows],
    )


@router.get("/orders/{order_id}", response_model=CreditOrderResponse)
async def get_order(
    order_id: str,
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    order = (
        await db.execute(
            select(CreditOrder).where(
                CreditOrder.id == order_id,
                CreditOrder.tenant_id == session.tenant_id,
                CreditOrder.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return CreditOrderResponse.model_validate(order)


@router.get("/orders/{order_id}/documents", response_model=list[BillingDocumentResponse])
async def list_order_documents(
    order_id: str,
    session: SessionInfo = Depends(get_current_session),
    db: AsyncSession = Depends(get_db),
):
    """Return all billing documents (proforma + tax invoice) for an order."""
    order = (
        await db.execute(
            select(CreditOrder).where(
                CreditOrder.id == order_id,
                CreditOrder.tenant_id == session.tenant_id,
                CreditOrder.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    docs = (
        (
            await db.execute(
                select(BillingDocument)
                .where(
                    BillingDocument.order_id == order_id,
                    BillingDocument.deleted_at.is_(None),
                )
                .order_by(BillingDocument.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [BillingDocumentResponse.model_validate(d) for d in docs]
