"""Settlement report — per-bank posting profile API.

  GET   /api/v1/ar-reconcile/settings?bank_code=  → the posting profile for one bank
  PUT   /api/v1/ar-reconcile/settings             → save its Detail/Summary grouping
  POST  /api/v1/ar-reconcile/preview              → the JV this configuration would build

Whether a bank reconciles at all is its email rule (`doc_type: ar_reconcile`, decision-log
#31), set through the Settings API; GET reports it read-only.

The payment-type mapping is not part of this API (decision-log #29): it lives in
`bu_accounting_mapping_entries`, via `/api/v1/config/accounting`. There is no `/suggest`
here: AI Auto-Map calls `POST /api/v1/credit-card/mapping/suggest-payment-types`, which
takes the payment types and Carmen's lists in the body.
"""

import logging

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import SessionInfo, get_current_session
from app.database import get_db
from app.exceptions import ValidationError
from app.models.schemas import (
    ARMappingItem,
    ARPreviewIn,
    ARPreviewOut,
    ARPreviewRow,
    ARSettingsIn,
    ARSettingsOut,
    ExtractedDetailRow,
)
from app.services.credit_card import ar_reconcile as svc
from app.services.credit_card.jv import build_jv_rows, group_key, is_balanced, render_description
from app.services.credit_card.jv import unmapped_payment_types as _unmapped

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/ar-reconcile", tags=["AR Reconcile"])

# Fallback for a tenant with no parked settlement report (`svc.latest_real_sample` is
# None): a real KB1P554V2 report (settlement 21/07/2026, sum THB AMT 25,091.00).
_SAMPLE_DOC_NO = "210726E00035291"
_SAMPLE_DOC_DATE = "21/07/2026"
_SAMPLE_ROWS = (
    ("VS INTER NON-PREM", "2,200.00"),
    ("VS INTER PREM", "3,251.00"),
    ("VS INTER UP PREM", "10,020.00"),
    ("MC INTER NON-PREM", "1,000.00"),
    ("MC INTER PREM", "5,945.00"),
    ("MC INTER UP PREM", "2,375.00"),
    ("JCB PREM", "300.00"),
)
# The same report's TOTAL BY MERCHANT ID row: THB AMT above = COMM AMT + VAT AMT + NET AMT.
_SAMPLE_TOTAL_ROW = {
    "transaction": "TOTAL BY MERCHANT ID",
    "pay_amt": "25,091.00",
    "commis_amt": "582.99",
    "tax_amt": "40.81",
    "total": "24,467.20",
}


@router.get("/settings", response_model=ARSettingsOut)
async def get_settings(
    bank_code: str = Query(..., description="Bank profile, e.g. KBANK"),
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    return await svc.get_settings(db, session.tenant_id, bank_code.upper())


@router.put("/settings")
async def save_settings(
    req: ARSettingsIn,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    req.bank_code = req.bank_code.upper()
    if await svc.get_settlement_grouping(db, req.bank_code) is None:
        # No grouping is read for a bank no settlement report arrives from.
        raise ValidationError(f"{req.bank_code} has no settlement-report layout configured yet")
    await svc.save_settings(db, session.tenant_id, req)
    return {"ok": True}


@router.post("/preview", response_model=ARPreviewOut)
async def preview(
    req: ARPreviewIn,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """The JV the current (unsaved) screen state would build, over a worked example.

    Takes the screen's unsaved state so the panel tracks edits live. `req.mappings` is the
    mapping page's whole live dict (commission/tax/net, every fee-invoice payment type,
    this bank's settlement rows) and `req.jv_description_template` the page's one
    Description field (decision-log #30), so no accounting-config read is needed.
    `render_description` renders it as posting does: tags filled, nothing appended
    (decision-log #32).

    The example is this tenant's most recently parked report for this bank
    (`svc.latest_real_sample`), so it shows the labels THIS bank prints. It falls back to
    the built-in KBANK sample when none is parked, and when the real one has no
    `total_row` (parked before decision-log #28): its debit legs would sit at zero and
    never balance.
    """
    real = await svc.latest_real_sample(db, session.tenant_id, req.bank_code)
    sample_rows, doc_no, doc_date, total_row_data = (
        real
        if real and real[3]
        else (_SAMPLE_ROWS, _SAMPLE_DOC_NO, _SAMPLE_DOC_DATE, _SAMPLE_TOTAL_ROW)
    )
    details = [ExtractedDetailRow(transaction=t, pay_amt=a) for t, a in sample_rows]
    total_row = ExtractedDetailRow(**total_row_data) if total_row_data else None
    mappings = svc.mappings_dict(req.mappings)

    def grouping(label: str) -> str:
        return group_key(label, req.post_type)

    rows = build_jv_rows(details, mappings, total_row=total_row, grouping=grouping)
    return ARPreviewOut(
        rows=[ARPreviewRow(**r) for r in rows],
        description=render_description(
            req.jv_description_template,
            doc_date=doc_date or None,
            doc_no=doc_no or None,
            bank_name=req.bank_code,
        ),
        doc_no=doc_no,
        doc_date=doc_date,
        total_debit=round(sum(r["debit"] for r in rows), 2),
        total_credit=round(sum(r["credit"] for r in rows), 2),
        balanced=is_balanced(rows),
        unmapped=_unmapped(details, mappings, grouping=grouping),
        post_type=req.post_type,
    )


@router.get("/sample-payment-types", response_model=list[ARMappingItem])
async def sample_payment_types(
    bank_code: str = Query(..., description="Bank profile, e.g. KBANK"),
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """The rows a BU starts from before it has mapped anything — its own, or none.

    Only this tenant's most recently parked report for this bank
    (`svc.latest_real_sample`). With none parked the list is empty and the table says so
    (`ar.mappingEmpty`): seeding `_SAMPLE_ROWS` would let a reviewer save a mapping keyed
    to a vocabulary none of their documents printed. The sample still serves `/preview`,
    marked as an example.
    """
    real = await svc.latest_real_sample(db, session.tenant_id, bank_code.upper())
    rows = real[0] if real else ()
    return [ARMappingItem(payment_type_code=code, payment_type_desc=None) for code, _ in rows]
