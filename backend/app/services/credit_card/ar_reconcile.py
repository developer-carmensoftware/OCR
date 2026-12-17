"""DB layer for a settlement report's per-(tenant, bank) posting profile.

The mapping table and the JV wording live in `bu_accounting_mapping_entries`' config
(decision-log #29 and #30; `jv.resolve_jv_description`). This module owns only `post_type`,
one row per (tenant, bank). Whether a bank reconciles at all is its active email rule
(`doc_type: ar_reconcile`, decision-log #31), and `ar_rule` is that read. `ar_reconcile_settings.enabled`,
`jv_description_template` and `debit_dept_code`/`debit_account_code` (decision-log #28)
stay in the schema, unread.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import DocType, PostType
from app.models.catalog import Bank
from app.models.email_automation import EmailDocument, EmailIngestSettings
from app.models.orm import ARReconcileSetting
from app.models.schemas import (
    ARPreviewOut,
    ARPreviewRow,
    ARSettingsIn,
    ARSettingsOut,
    ExtractedDetailRow,
)
from app.models.schemas.common import FieldMapping
from app.services.credit_card.accounting_config import get_accounting_config
from app.services.credit_card.jv import (
    build_jv_rows,
    group_key,
    is_balanced,
    resolve_jv_description,
)
from app.services.credit_card.jv import unmapped_payment_types as _unmapped

logger = logging.getLogger(__name__)


def mappings_dict(items: dict[str, FieldMapping]) -> dict[str, dict[str, str]]:
    """`{key: FieldMapping}` → the plain `{key: {dept, acc}}` shape `jv` expects.

    A key with neither dept nor acc is named missing by `jv.unmapped_payment_types`, as
    if absent.
    """
    return {k: {"dept": v.dept or "", "acc": v.acc or ""} for k, v in items.items()}


async def get_settlement_grouping(db: AsyncSession, bank_code: str) -> str | None:
    """This bank's settlement-report fold rule, or `None` if it has no settlement layout —
    what `PUT /settings` validates against and what decides whether the mapping page renders
    its Settlement card."""
    return (
        await db.execute(
            select(Bank.settlement_grouping).where(
                Bank.code == bank_code, Bank.deleted_at.is_(None)
            )
        )
    ).scalar_one_or_none()


async def ar_rule(db: AsyncSession, tenant_id: str, bank_code: str) -> dict | None:
    """This BU's active settlement-report rule for one bank, or None.

    An active rule with `doc_type: ar_reconcile` *is* the switch — there is no other one.
    Rules are one per bank (`ingest_settings.save_settings` refuses a duplicate), so the
    first match is the only one.
    """
    rules = (
        await db.execute(
            select(EmailIngestSettings.rules).where(EmailIngestSettings.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    return next(
        (
            r
            for r in rules or []
            if r.get("doc_type") == DocType.AR_RECONCILE
            and r.get("is_active", True)
            and (r.get("bank_code") or "").upper() == bank_code.upper()
        ),
        None,
    )


async def _get_setting(
    db: AsyncSession, tenant_id: str, bank_code: str
) -> ARReconcileSetting | None:
    res = await db.execute(
        select(ARReconcileSetting).where(
            ARReconcileSetting.tenant_id == tenant_id,
            ARReconcileSetting.bank_code == bank_code,
            ARReconcileSetting.deleted_at.is_(None),
        )
    )
    return res.scalars().first()


async def post_type_for(db: AsyncSession, tenant_id: str, bank_code: str) -> str:
    """How this bank's settlement JV groups, as the mapping page saved it. Never saved =
    Detail, the grouping that keeps every printed line."""
    row = await _get_setting(db, tenant_id, bank_code)
    return row.post_type if row else PostType.DETAIL


async def latest_real_sample(
    db: AsyncSession, tenant_id: str, bank_code: str
) -> tuple[list[tuple[str, str]], str, str, dict | None] | None:
    """This tenant's most recent still-parked settlement report for `bank_code`, as
    `(rows, doc_no, doc_date, total_row)` — or None if it has never had one. `total_row`
    is the raw dict `ExtractedCreditCardData.total_row` serialized to, or None.

    `review_payload` holds the real report while a document sits at `pending_review`
    (`_park_for_review` in email_automation/ledger.py), cleared on terminal (`_finish`).

    `total_row` may be None (parked before decision-log #28 added that anchor, or the anchor
    failed to read): the payment types are still real, which `/sample-payment-types` wants.
    `/preview` needs a balanceable example and falls back to its hardcoded sample itself.
    """
    row = (
        (
            await db.execute(
                select(EmailDocument)
                .where(
                    EmailDocument.tenant_id == tenant_id,
                    EmailDocument.bank_code == bank_code,
                    EmailDocument.review_payload.isnot(None),
                    EmailDocument.review_payload["doc_type"].as_string() == "ar_reconcile",
                )
                .order_by(EmailDocument.created_at.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if row is None:
        return None
    extracted = row.review_payload.get("extracted") or {}
    rows = [
        (d.get("transaction"), d.get("pay_amt"))
        for d in extracted.get("details") or []
        if d.get("transaction") and d.get("pay_amt")
    ]
    if not rows:
        return None
    return (
        rows,
        extracted.get("doc_no") or "",
        extracted.get("doc_date") or "",
        extracted.get("total_row"),
    )


async def get_settings(db: AsyncSession, tenant_id: str, bank_code: str) -> ARSettingsOut:
    """What the mapping page shows: the grouping it saved, whether Carmen has the bank's
    settlement rule switched on (read-only here), and whether the bank has a settlement
    layout at all."""
    return ARSettingsOut(
        bank_code=bank_code,
        post_type=await post_type_for(db, tenant_id, bank_code),
        enabled=await ar_rule(db, tenant_id, bank_code) is not None,
        has_settlement_layout=await get_settlement_grouping(db, bank_code) is not None,
    )


async def save_settings(db: AsyncSession, tenant_id: str, req: ARSettingsIn) -> None:
    """Upsert this bank's grouping. Nothing else lives here to save: the switch is the email
    rule (the Settings API), and the accounts go through `PUT /api/v1/config/accounting`."""
    row = await _get_setting(db, tenant_id, req.bank_code)
    if row:
        row.post_type = req.post_type
    else:
        db.add(
            ARReconcileSetting(
                tenant_id=tenant_id, bank_code=req.bank_code, post_type=req.post_type
            )
        )
    await db.commit()
    logger.info(
        "Saved AR post type tenant=%s bank=%s post_type=%s", tenant_id, req.bank_code, req.post_type
    )


async def jv_for_document(
    db: AsyncSession,
    tenant_id: str,
    bank_code: str | None,
    extracted: dict,
) -> ARPreviewOut | None:
    """The JV a parked settlement report would post, against the BU's *current* mapping.

    Computed on read, never stored: the reviewer may go and map a payment type, and a copy
    saved at park time would still show the gap. Server-side because `approve_document` posts
    what this returns, so the screen and the post cannot disagree.
    """
    if not bank_code:
        return None
    if await ar_rule(db, tenant_id, bank_code) is None:
        return None
    post_type = await post_type_for(db, tenant_id, bank_code)

    rows_in = [_detail_row(r) for r in (extracted.get("details") or [])]
    doc_no = extracted.get("doc_no") or ""
    doc_date = extracted.get("doc_date") or ""
    total_row_data = extracted.get("total_row")
    total_row = _detail_row(total_row_data) if total_row_data else None
    # Commission/tax/net, the settlement keys and the JV wording are one config, as the fee
    # invoice reads it, scoped to this bank (20260924000000_bank_scoped_mapping_entries).
    config = await get_accounting_config(db, tenant_id, bank_code)
    mappings = config.mappings or {}

    def grouping(label: str) -> str:
        return group_key(label, post_type)

    rows = build_jv_rows(rows_in, mappings, total_row=total_row, grouping=grouping)
    return ARPreviewOut(
        rows=[ARPreviewRow(**r) for r in rows],
        description=resolve_jv_description(
            config, bank_code, doc_date=doc_date or None, doc_no=doc_no or None
        ),
        doc_no=doc_no,
        doc_date=doc_date,
        total_debit=round(sum(r["debit"] for r in rows), 2),
        total_credit=round(sum(r["credit"] for r in rows), 2),
        balanced=is_balanced(rows),
        unmapped=_unmapped(rows_in, mappings, grouping=grouping),
        post_type=post_type,
    )


def _detail_row(data: dict) -> ExtractedDetailRow:
    return ExtractedDetailRow(
        transaction=data.get("transaction"),
        pay_amt=data.get("pay_amt"),
        commis_amt=data.get("commis_amt"),
        tax_amt=data.get("tax_amt"),
        total=data.get("total"),
    )
