"""Credit-card JV builder — server-side twin of frontend/src/features/credit-card/lib/ccJv.ts.

The wizard builds its JV in the browser because a human is reviewing it there.
Email automation has no browser, so the same two steps live here: detail rows +
accounting config → JV rows → the Carmen `gljv` body.

Kept in step with ccJv.ts + useOcrSubmission.ts: test_cc_jv.py pins the arithmetic, and
`contracts/cc-jv.contract.json` pins this body, each side asserted against that one file.
Change both implementations, never the contract to match one of them.

Also the settlement-report builder for Detailed Credit Card AR Reconciliation. A settlement
JV's debit side is a fee invoice's (decision-log #28: both read the BU's commission/tax/net
mapping), so the builders differ in two places only: where the debit figures come from
(`total_row`, the single anchor row a settlement report prints, vs summed across `details`)
and how the credit side groups (`group_key`'s Detail/Summary split — a user option). These
are `build_jv_rows`'s `total_row=` and `grouping=` arguments; their defaults reproduce the
fee-invoice behaviour that `test_contract_fixture` pins.

ccJv.ts covers only the default branch: a settlement report has no wizard path, email
ingest being its only poster.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.constants import PostType
from app.models.schemas import ExtractedDetailRow

# Bank code → Carmen GL source. Mirrors BANK_SOURCE_MAP in frontend/src/shared/constants/banks.ts.
BANK_SOURCE_MAP: dict[str, str] = {
    "BBL": "AICCBBL",
    "KBANK": "AICCKBANK",
    "SCB": "AICCSCB",
    "BAY": "AICCBAY",
    "KTC": "AICCKTC",
    "GHL": "AICCGHL",
    "PAYPAL": "AICCPAYPAL",
    "SIAMPAY": "AICCSPAY",
}

# The accounting-config service's three fixed field types; everything else in `mappings` is a
# payment type (splitMappings in useAccountingConfig.ts), including a settlement report's own
# credit-side keys (bu_accounting_mapping_entries; its `source` column is never read here).
_FIXED_TYPES = ("commission", "tax", "net")

# Rounding floor for `is_balanced`. NFR §9.4 says tolerance 0.00; with floats, at or under
# half a satang is representation and anything above is a real imbalance.
BALANCE_EPSILON = 0.005


def _fold(text: str) -> str:
    """Drop the differences the extractor invents, keep the ones that carry meaning.

    Thai vowel and tone marks are separate combining code points, so a model that misses one
    produces a near-identical string that compares unequal ('ค่าบริการ' vs 'คาบริการ'). Those
    marks, spacing and case are folded away; letters and DIGITS are not: a real BU has both
    '04-4100-03 SiamPay …' and '04-4100-04 SiamPay …', which must never merge.
    """
    text = unicodedata.normalize("NFC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text).strip().casefold()


def canonical_payment_type(pay_type: str, mappings: dict[str, Any]) -> str:
    """The saved mapping key `pay_type` refers to, or `pay_type` unchanged.

    An exact hit wins; otherwise retry on the folded form. If the folded form matches more
    than one saved key the original is returned and the document parks: the safe direction
    on a money path.
    """
    if pay_type in mappings:
        return pay_type
    folded = _fold(pay_type)
    hits = [k for k in mappings if k not in _FIXED_TYPES and _fold(k) == folded]
    return hits[0] if len(hits) == 1 else pay_type


def num(value: str | None) -> float:
    """'10,342.12' → 10342.12. Anything unparseable is 0, as parseNum does."""
    if not value:
        return 0.0
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return 0.0


def r2(x: float) -> float:
    return round(x + 0.0, 2)


def group_key(payment_type: str, post_type: str) -> str:
    """The mapping key a printed settlement-report payment type resolves to.

    Detail keeps the label as printed. Summary takes its first token, which is how KBANK
    writes the scheme: `VS INTER UP PREM` → `VS`, `JCB PREM` → `JCB`. An unseen scheme
    (`AMEX PREM` → `AMEX`) becomes its own unmapped key and parks the document.

    One algorithm for every settlement layout today: `banks.settlement_grouping` marks
    whether a bank has one, not which rule.
    """
    label = (payment_type or "").strip()
    if post_type != PostType.SUMMARY:
        return label
    return label.split(" ", 1)[0] if label else label


def build_jv_rows(
    details: list[ExtractedDetailRow],
    mappings: dict[str, Any],
    *,
    total_row: ExtractedDetailRow | None = None,
    grouping: Callable[[str], str] | None = None,
) -> list[dict]:
    """Three fixed debit legs (commission / input tax / bank account) + one credit leg
    per payment type or group.

    Two independent branches, selected by whether a `grouping` function is given:

    **Fee invoice (`grouping=None`):** one credit leg per detail row, matched to a saved
    mapping key via `canonical_payment_type` (fold-tolerant); the three debit legs sum
    `commis_amt` / `tax_amt` / `total` across every row. Σdebit == Σcredit as long as every
    line satisfies pay = commission + tax + net, which the extractor guarantees.

    **Settlement report (`grouping` given, e.g. `lambda label: group_key(label,
    post_type)`):** one credit leg per grouped scheme (see `group_key`), looked up by plain
    dict key with no fold-matching (a small, BU-curated vocabulary). The three debit legs
    read `total_row`'s COMM AMT / VAT AMT / NET AMT instead of summing `details`: the
    per-payment-type rows print those columns as dashes (`_normalize_ar_settlement` in
    `credit_card/postprocess.py` reads the anchor into `extracted.total_row`).
    `total_row=None` posts zero on all three and never guesses a figure that was not
    printed; `_normalize_ar_settlement` already warned, so the document parks first. A
    group whose total is negative (a refund or chargeback, FRD §8 case 5) swaps sides and
    posts its absolute value instead of a negative credit Carmen would reject. A credit
    leg's description is the payment type or group alone.

    Every leg carries a `key`, the group it posts under (empty on the three debit legs). The
    review screen joins printed lines back to legs on it rather than re-deriving the grouping
    from `desc` (`JvEditor.tsx`).
    """
    fixed = {k: mappings.get(k, {}) for k in _FIXED_TYPES}

    def leg(cfg: dict | None, desc: str, debit: float, credit: float, key: str = "") -> dict:
        return {
            "dept": (cfg or {}).get("dept", "") or "",
            "acc": (cfg or {}).get("acc", "") or "",
            "desc": desc,
            "debit": debit,
            "credit": credit,
            "key": key,
        }

    if grouping is None:
        payment = {k: v for k, v in mappings.items() if k not in _FIXED_TYPES}
        rows: list[dict] = []
        for d in details:
            amt = num(d.pay_amt)
            if not amt:
                continue
            # The canonical key is the description: the BU's curated wording, so a misread
            # does not reach their books.
            pay_type = canonical_payment_type(d.transaction or "UNKNOWN", payment)
            rows.append(leg(payment.get(pay_type, {}), pay_type, 0.0, amt))
        if not rows:
            return rows  # degenerate document — nothing to post

        total = lambda field: r2(sum(num(getattr(d, field)) for d in details))  # noqa: E731
        rows.append(leg(fixed["commission"], "Credit card commission", total("commis_amt"), 0.0))
        rows.append(leg(fixed["tax"], "Input Tax", total("tax_amt"), 0.0))
        rows.append(leg(fixed["net"], "Bank Account", total("total"), 0.0))
        return rows

    grouped: dict[str, float] = {}
    for d in details:
        amt = num(d.pay_amt)
        if not amt:
            continue
        key = grouping(d.transaction or "UNKNOWN")
        grouped[key] = grouped.get(key, 0.0) + amt
    if not grouped:
        return []

    def anchor_amt(field: str) -> float:
        # ponytail: posted straight into "debit" with no sign flip for a negative figure,
        # as the fee-invoice branch does; a negative COMM/VAT/NET needs the fix in both
        # branches at once.
        return r2(num(getattr(total_row, field, None))) if total_row is not None else 0.0

    rows = []
    for key, raw in grouped.items():
        cfg = mappings.get(key) or {}
        amt = r2(raw)
        rows.append(
            leg(
                cfg,
                key,
                abs(amt) if amt < 0 else 0.0,
                amt if amt >= 0 else 0.0,
                key,
            )
        )
    rows += [
        leg(fixed["commission"], "Credit card commission", anchor_amt("commis_amt"), 0.0),
        leg(fixed["tax"], "Input Tax", anchor_amt("tax_amt"), 0.0),
        leg(fixed["net"], "Bank Account", anchor_amt("total"), 0.0),
    ]
    return rows


def unmapped_payment_types(
    details: list[ExtractedDetailRow],
    mappings: dict[str, Any],
    *,
    grouping: Callable[[str], str] | None = None,
) -> list[str]:
    """Payment types or groups on the document that the BU has never mapped to a GL
    account, plus the three fixed buckets, checked unconditionally.

    An LLM-guessed mapping must never post by itself (CARMEN_INTEGRATION.md §4), so a
    non-empty result parks the document.

    `grouping=None` (fee invoice) resolves through `canonical_payment_type`'s fold-tolerant
    match; a `grouping` function (settlement report) through plain dict lookup — see
    `build_jv_rows`. The three fixed keys are required of every JV, so both branches check
    them.
    """
    missing: list[str] = []
    for d in details:
        if not num(d.pay_amt):
            continue
        label = d.transaction or "UNKNOWN"
        pay_type = grouping(label) if grouping else canonical_payment_type(label, mappings)
        cfg = mappings.get(pay_type) or {}
        if not (cfg.get("dept") and cfg.get("acc")) and pay_type not in missing:
            missing.append(pay_type)
    for key in _FIXED_TYPES:
        cfg = mappings.get(key) or {}
        if not (cfg.get("dept") and cfg.get("acc")):
            missing.append(key)
    return missing


def is_balanced(rows: list[dict]) -> bool:
    """Σ debit vs Σ credit.

    For a settlement report this is a real check (decision-log #28): the debit side comes
    from `total_row`, the report's anchor row, the credit side from grouping its
    per-payment-type rows — two independent readings of one page that can disagree.
    `_review_flags`' `ar_unbalanced` and `approve_document`'s gate both read this.
    """
    debit = sum(r["debit"] for r in rows)
    credit = sum(r["credit"] for r in rows)
    return abs(debit - credit) <= BALANCE_EPSILON


_TEMPLATE_TAGS = ("{Settlement_Date}", "{Tax_Invoice_No}", "{Bank_Name}")


def render_jv_description(
    template: str,
    *,
    settlement_date: str | None,
    tax_invoice_no: str | None,
    bank_name: str | None,
) -> str:
    """Fill a JV description template's three tags. An unset tag renders empty, not as
    itself. `render_description` renames the arguments to the document's field names."""
    out = template or ""
    for tag, value in zip(_TEMPLATE_TAGS, (settlement_date, tax_invoice_no, bank_name)):
        out = out.replace(tag, value or "")
    return " ".join(out.split())


def render_description(
    base: str | None,
    *,
    doc_date: str | None,
    doc_no: str | None,
    bank_name: str | None,
) -> str:
    """The one rendering every JV and input-tax description shares — fee invoice,
    settlement, wizard and email alike.

    The saved value is the whole sentence: its tags are filled and nothing is added, so the
    date appears only where the BU put `{Settlement_Date}` (decision-log #32).
    """
    return render_jv_description(
        base or "", settlement_date=doc_date, tax_invoice_no=doc_no, bank_name=bank_name
    )


def resolve_jv_description(
    config: Any,
    bank_code: str | None,
    *,
    doc_date: str | None,
    doc_no: str | None,
) -> str:
    """`render_description` starting from this bank's own saved wording (`description_for`)
    rather than a caller-supplied string; `build_gljv_payload` falls back to it."""
    from app.services.credit_card.accounting_config import description_for

    return render_description(
        description_for(config, bank_code), doc_date=doc_date, doc_no=doc_no, bank_name=bank_code
    )


def build_gljv_payload(
    rows: list[dict],
    *,
    doc_date: str | None,
    bank_code: str | None,
    config: Any,
    doc_no: str | None = None,
    description: str | None = None,
) -> dict:
    """JV rows + accounting config → the exact body useOcrSubmission.ts posts.

    `description` overrides the config-derived wording for a caller that already rendered
    its own (`credit_card.ar_reconcile.jv_for_document`, which the review screen displays and
    must match). Every other caller leaves it `None`.
    """
    if description is None:
        description = resolve_jv_description(config, bank_code, doc_date=doc_date, doc_no=doc_no)

    return {
        "JvhSeq": -1,
        "JvhDate": _jvh_date(doc_date),
        "Prefix": config.file_prefix or "",
        "JvhNo": "Auto",
        # Source follows the scanned bank; config is the fallback.
        "JvhSource": (BANK_SOURCE_MAP.get(bank_code or "") or config.file_source or ""),
        "Status": "Draft",
        "Description": description,
        "Detail": [
            {
                "JvhSeq": -1,
                "JvdSeq": -1,
                "DeptCode": r["dept"],
                "AccCode": r["acc"],
                "Description": r["desc"],
                "CurCode": "THB",
                "CurRate": 1,
                "CrAmount": r2(r["credit"]),
                "CrBase": r2(r["credit"]),
                "DrAmount": r2(r["debit"]),
                "DrBase": r2(r["debit"]),
                "DimList": {},
            }
            # Display-only zero legs (a gateway invoice's net=0) never reach Carmen.
            for r in rows
            if r["debit"] or r["credit"]
        ],
        "DimHList": {"Dim": []},
        # ponytail: marks the JV as machine-posted so accounting can tell it from a
        # wizard submit (CARMEN_INTEGRATION.md §4 point 3). Carmen may want a
        # different field — one string to change if so.
        "UserModified": "OCR-EMAIL",
    }


def _jvh_date(doc_date: str | None) -> str:
    """'DD/MM/YYYY' (CE or BE) → ISO-8601. Falls back to now, as the wizard does."""
    if doc_date:
        try:
            day, month, year = doc_date.split("/")
            y = int(year)
            if y > 2400:  # Buddhist era
                y -= 543
            return datetime(y, int(month), int(day), tzinfo=UTC).isoformat()
        except (ValueError, TypeError):
            pass
    return datetime.now(UTC).isoformat()
