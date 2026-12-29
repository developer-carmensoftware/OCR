"""KBank's per-merchant tax summary CSV — the settlement report's second factor.

`TAX_SUMMARY_BY_TAX_ID_CSV_<tax id>_<date>.csv` rides in the same zip as the settlement
report (`services/email_automation/imap.py`'s sidecar bucket: never a document, never
charged, never ledgered). One row per merchant ID registered under that tax ID, plus a
`TOTAL` row this module skips. `email_automation/pipeline.py` looks up the report's own
merchant ID in the result to feed the `foreign_tax_id` check; the report's page has no tax
ID of its own (decision-log #28).
"""

from __future__ import annotations

import csv
import io
import re

from app.models.schemas.ocr import ExtractedDetailRow, ExtractionWarning

# The bank's own export marks every text cell with a leading `'` (an Excel
# force-as-text marker) and pads several columns with trailing spaces.
_DIGITS = re.compile(r"\D")

# Tolerance (baht), same as `credit_card/postprocess.py`'s checks of the report against itself.
_TOL = 0.02


def _clean(value: str | None) -> str:
    return (value or "").strip().lstrip("'").strip()


def digits_only(value: str | None) -> str:
    """`"'451005282039001  "` → `"451005282039001"`. Public: `email_automation/pipeline.py`
    uses this to normalise `extracted.merchant_id` the same way before looking it up in
    `parse()`'s result, so the two sides of the lookup are cleaned identically."""
    return _DIGITS.sub("", value or "")


def parse(blob: bytes) -> dict[str, dict[str, str]]:
    """`{merchant_id: {tax_id, tax_invoice_no, fee, vat, net, wht}}`, digits-only keys.

    Skips the `TOTAL` row (its `MERCHANT ID` cell has no digits, so no key). Malformed bytes
    return an empty map: the report still posts without this second factor, which
    `_review_flags` (`email_automation/ledger.py`) reports as `tin_unverified`.
    """
    text = None
    for encoding in ("utf-8-sig", "cp874"):
        try:
            text = blob.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return {}

    out: dict[str, dict[str, str]] = {}
    try:
        reader = csv.DictReader(io.StringIO(text))
        for row in reader:
            merchant = digits_only(row.get("MERCHANT ID"))
            if not merchant:
                continue
            out[merchant] = {
                "tax_id": digits_only(row.get("TAX ID")),
                "tax_invoice_no": _clean(row.get("TAX INVOICE NO")),
                "fee": _clean(row.get("TOTAL FEE/COMMISSION AMOUNT")),
                "vat": _clean(row.get("VAT 7%")),
                "net": _clean(row.get("NET CREDIT AMT")),
                "wht": _clean(row.get("W.H. TAX")),
            }
    except csv.Error:
        return {}
    return out


def _amt(v: str | None) -> float | None:
    if v is None:
        return None
    s = v.replace(",", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def cross_check(
    csv_row: dict[str, str], doc_no: str | None, total_row: ExtractedDetailRow | None
) -> list[ExtractionWarning]:
    """Compare the CSV sidecar's own figures against what the settlement report printed.

    The two describe one settlement independently (KBank's tax system vs the report's
    `TOTAL BY MERCHANT ID` line), unlike `postprocess._normalize_ar_settlement`'s checks of
    the report against itself. A mismatch is a warning, never a skip or repair: a human
    resolves it. A field is compared only when both sides parse.
    """
    warnings: list[ExtractionWarning] = []

    csv_doc_no = _clean(csv_row.get("tax_invoice_no"))
    if csv_doc_no and doc_no and csv_doc_no != doc_no.strip():
        warnings.append(
            ExtractionWarning(
                code="csvTaxInvoiceMismatch", params={"csv": csv_doc_no, "report": doc_no}
            )
        )

    if total_row is not None:
        for report_field, csv_key, code in (
            ("commis_amt", "fee", "csvFeeMismatch"),
            ("tax_amt", "vat", "csvVatMismatch"),
            ("total", "net", "csvNetMismatch"),
        ):
            csv_amt = _amt(csv_row.get(csv_key))
            report_amt = _amt(getattr(total_row, report_field))
            if csv_amt is not None and report_amt is not None and abs(csv_amt - report_amt) > _TOL:
                warnings.append(
                    ExtractionWarning(
                        code=code,
                        params={"csv": f"{csv_amt:,.2f}", "report": f"{report_amt:,.2f}"},
                    )
                )

    return warnings
