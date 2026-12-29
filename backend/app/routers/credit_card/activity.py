"""The credit-card activity table — everything that became (or failed to become) a JV.

Two sources in one list. `email_automation/review.py` answers "what is the automation
holding for me", a strictly smaller question; this endpoint also lists scans a person did
by hand. The page it feeds is the review inbox and, under `all`, the module's log: every
attachment the system took seriously (section 14), bar `HIDDEN_REASON`.

Separate from `email_automation/review.py`, whose contract is email documents; everything
a *reviewer* does (open, approve, reject) stays there.

Design: docs/email-automation/07-human-in-the-loop.md sections 6 (the screen), 9, 11
(column order, `attention`), 12, 13 (chips keyed on who can act, plus `today`), 14 (`all`;
Posted/Not posted narrowed to what a credit was spent on) and 24 (two chips, Review and
All). Where a row came from is not a column of its own: see `MANUAL_CHIPS`.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import SessionInfo, get_current_session
from app.database import get_db
from app.models.schemas.email_automation import ActivityPage, InputTaxOwedOut, LateInputTaxIn
from app.services.credit_card import activity as activity_service
from app.services.credit_card.input_tax import (
    file_input_tax_for_card,
    input_tax_preview,
    mark_input_tax_keyed,
)

router = APIRouter(prefix="/api/v1/credit-card", tags=["Credit Card Activity"])

# A NUL byte cannot be a Postgres text parameter, and `q` and `bank` reach a query as bound
# text: refused as a 422 before any query runs. The other text parameters are only compared
# in Python, where a NUL is just an unknown word.
_NO_NUL = r"^[^\x00]*$"

# Keeps `limit + offset`, the window each source is asked for, far inside int64.
MAX_OFFSET = 1_000_000


@router.get("/activity", response_model=ActivityPage)
async def list_activity(
    filter: str = Query("all", description="all | today | review | success | unposted"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=MAX_OFFSET),
    q: str = Query(
        "", max_length=100, pattern=_NO_NUL, description="search doc no / filename / bank"
    ),
    source: str = Query("", max_length=40, description="comma list of email,manual,pms"),
    bank: str = Query(
        "", max_length=20, pattern=_NO_NUL, description="bank code; excludes PMS days"
    ),
    range: str = Query("", max_length=8, description="today | 7d | 30d"),
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """This BU's credit-card documents from both sources, newest first.

    `all` is the API default and is the module's **log**: no status predicate, so it shows
    every attachment that arrived, noise included (section 14), bar `HIDDEN_REASON`.
    `counts["all"]` tells a BU that never had a document from one that has. The page opens
    on `review`, falling through to `all` when nothing is waiting (`useReviewQueue`); every
    chip's count travels with this response so that costs no extra round trip.

    `today`, `success` and `unposted` are filters, not chips (section 24): Posted / Not
    posted are the Status choice and Today a Date choice.

    `today` is every row since midnight ICT whatever became of it, so it overlaps the
    others; `counts["all"]` is summed **before** it is added. The five ledger buckets never
    overlap: `_chip_expr` gives each row exactly one.

    `q`, `source`, `bank` and `range` narrow *which* documents. A bank cannot be combined
    with `source=pms` (400): PMS days carry no bank.

    An unknown filter falls back to `all` rather than 400ing, so a stale bookmark such as
    `?filter=skipped` lands somewhere useful.
    """
    narrow = activity_service.parse_narrow(q, source, bank, range)
    return await activity_service.list_activity(
        db, uuid.UUID(str(session.tenant_id)), filter, limit, offset, narrow
    )


@router.get("/activity/{card_id}/input-tax", response_model=InputTaxOwedOut)
async def read_input_tax_owed(
    card_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """Whether a posted card still owes its input-tax record, and what the late-filing dialog
    shows. The wizard asks too, before restoring a draft: one whose record was filed from the
    queue, or whose card was deleted, must not be filed again. 404 for another BU's or a
    deleted card.
    """
    preview = await input_tax_preview(db, uuid.UUID(str(session.tenant_id)), card_id)
    return InputTaxOwedOut(**preview)


@router.post("/activity/{card_id}/input-tax", status_code=204)
async def record_input_tax(
    card_id: uuid.UUID,
    body: LateInputTaxIn | None = None,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """File the input tax a posted JV still owes — the row's `input_tax_owed`, manual or email.

    The wizard files it on step 4 and email right after the JV; this covers a step 4 that
    died or was skipped, an unticked box, or a refused filing. Same record, built
    server-side from what was stamped on the card, corrected by `body` where the dialog
    allows, posted with the caller's own Carmen token.

    404 for another BU's card, 409 when there is nothing left to file, 400 with the reason
    when the record cannot be built, the period is outside the claim window, or Carmen
    refuses it.
    """
    await file_input_tax_for_card(
        db,
        uuid.UUID(str(session.tenant_id)),
        card_id,
        session.carmen_token,
        user_id=session.carmen_user_id,
        overrides=body,
    )


@router.post("/activity/{card_id}/input-tax/keyed", status_code=204)
async def record_input_tax_keyed(
    card_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    session: SessionInfo = Depends(get_current_session),
):
    """Mark the input tax as keyed into Carmen by hand, so the row stops asking.

    Calls nothing in Carmen (no search on its register to check against) and stays
    available after the claim window closes.
    404 / 409 as for filing it.
    """
    await mark_input_tax_keyed(
        db, uuid.UUID(str(session.tenant_id)), card_id, session.carmen_user_id
    )
