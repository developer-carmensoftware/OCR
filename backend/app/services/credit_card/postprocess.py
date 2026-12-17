"""Credit Card OCR — the pure normalizers that repair the vision model's output.

No DB and no I/O: `extraction.finalize_extraction` runs exactly one of the layout
normalizers per document (fee invoice, BAY statement, or the plain-statement strip),
then `_clean_transaction_labels`, before anything is stored.
"""

import itertools
import logging
import re

from app.config import settings
from app.models.schemas import ExtractedCreditCardData
from app.models.schemas.ocr import ExtractedDetailRow, ExtractionWarning

logger = logging.getLogger(__name__)

# Processor fee invoices: per row, pay_amt (grand total incl VAT) = commis_amt
# (fee before VAT) + tax_amt (VAT), and total is always 0. The LLM frequently
# swaps or omits these fields (QA: KTC Amount↔Net, GHL Net↔Commission, SiamPay
# commission/tax missing), so we reassign deterministically from the arithmetic
# instead of trusting the prompt.

_NO_MERCHANT_ID_CODES = {"KTC", "GHL", "SIAMPAY"}  # PayPal maps Customer ID → merchant_id
_BANK_STATEMENT_CODES = {"BAY"}  # statement layout with a TOTAL row to consume/spread
# Plain statement layouts whose prompt MANDATES the printed TOTAL row, so that
# `_strip_noncard_rows` has something to check the rows against. A missing anchor is flagged
# only for these three: every other layout has its own footer handling (BAY, the fee
# invoices) or was never asked for a total (generic).
_STATEMENT_ANCHOR_CODES = {"BBL", "KBANK", "SCB"}

# Supported VAT rates (VAT_RATES env, see config.py). A complete document is
# trusted as printed regardless of rate; these only drive reconstruction when
# values are missing. First entry = primary rate assumed when nothing corroborates.
_VAT_RATES: tuple[float, ...] = tuple(settings.vat_rates_list)
_VAT_RATE = _VAT_RATES[0]

_AMT_FIELDS = ("pay_amt", "commis_amt", "tax_amt", "total")

# What the reviewer is asked to check: codes, not sentences, because this process cannot know
# which side of the EN/TH toggle the reader is on. `warningText` in
# `shared/lib/reviewReasons.ts` writes the sentence; the keys live in `i18n/dict/` under
# `warn.*`. The banner already says *Amounts need review*, so none repeats it.

# _solve_fee_row had to assume the primary VAT rate rather than read it off the totals.
_ASSUMED_RATE = ExtractionWarning(code="assumedVat", params={"rate": f"{_VAT_RATE:.0%}"})

# The fee line lost its amount and the footer had no Sub-Total / Grand-Total to recover it
# from — the fee column will be blank.
_MISSING_FEE = ExtractionWarning(code="feeUnreadable")

# Negative amounts (refund / chargeback / credit note). The spread/solve assume positive
# fees, so normalization is skipped and the amounts stand as extracted.
_NEGATIVE_UNSUPPORTED = ExtractionWarning(code="negativeAmounts")

# The footer VAT could not be attributed to specific fee lines (their per-line fee amounts
# were blank), so the split may be inaccurate.
_FEE_UNALLOCATED = ExtractionWarning(code="vatUnallocated")

# The LLM found no rows at all — fee line and footer both missed.
_NO_FEE_LINES = ExtractionWarning(code="noFeeLines")


# Σ fee + VAT disagrees with the document's own printed Grand Total — a line figure was
# likely misread. Both figures travel because only one is on screen: the printed grand total
# lives on the summary row, which `_normalize_fee_invoice` consumes, and the JV built from the
# lines balances by construction. The gap says whether to care: two satang is rounding, two
# thousand baht a misread digit.
def _recon_mismatch(lines_total: float, printed_total: float) -> ExtractionWarning:
    return ExtractionWarning(
        code="reconMismatch",
        params={
            "lines": _fmt_amt(lines_total),
            "printed": _fmt_amt(printed_total),
            "gap": _fmt_amt(abs(lines_total - printed_total)),
        },
    )


# The statement's own TOTAL row was not readable, so the rows could not be checked. That
# check is the only guard against a short reading, since the JV balances anyway (both sides
# sum the same rows — `jv.build_jv_rows`). Only raised for `_STATEMENT_ANCHOR_CODES`.
_TOTAL_MISSING = ExtractionWarning(code="totalMissing")

# The settlement report's "TOTAL BY MERCHANT ID" line was not readable; that check is the
# only guard against a per-terminal block read twice.
_SETTLEMENT_TOTAL_MISSING = ExtractionWarning(code="settlementTotalMissing")


# The merchant id in the filename and the one read off the page disagree. KBANK names
# these files `KB1P554V2_SUM_<merchant id>_<date>.pdf`, one merchant per file, so a
# disagreement means the model read a different block than the one this file is about.
def _merchant_mismatch(from_file: str, from_doc: str) -> ExtractionWarning:
    return ExtractionWarning(code="merchantMismatch", params={"file": from_file, "doc": from_doc})


# Tolerance (baht) for reconciling printed vs reconstructed figures.
_RECON_TOL = 0.02


def _has_negative_amount(rows: list) -> bool:
    return any((_parse_amt(getattr(r, f)) or 0.0) < 0 for r in rows for f in _AMT_FIELDS)


def _parse_amt(v: str | None) -> float | None:
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fmt_amt(x: float) -> str:
    return f"{x:,.2f}"


def _solve_fee_row(values: dict[str, float | None]) -> tuple[float, float, float, bool] | None:
    """Resolve (grand, fee, vat, rate_assumed) from whatever subset/assignment the LLM emitted.

    rate_assumed=True means the primary VAT rate was assumed rather than read off
    the document — callers should surface a user-facing warning in that case.
    """
    grand0, fee0, vat0 = values["pay_amt"], values["commis_amt"], values["tax_amt"]
    # A reconciling (grand, fee, vat) needs no rate assumption: any VAT rate passes through.
    if grand0 and fee0 and vat0 is not None and abs((fee0 + vat0) - grand0) <= 0.02:
        return grand0, fee0, vat0, False
    # Zero-VAT / exempt invoice: two corroborating fields beat a missing or stray tax value;
    # never fabricate VAT from a rate.
    if grand0 and fee0 and abs(grand0 - fee0) <= 0.02:
        return grand0, fee0, 0.0, False

    nonzero = sorted({round(v, 2) for v in values.values() if v}, reverse=True)
    if not nonzero:
        return None

    if len(nonzero) == 1:
        # A single number can't reveal the document's rate — assume the primary one.
        v = nonzero[0]
        field = next(f for f, x in values.items() if x and round(x, 2) == v)
        if field == "tax_amt":
            fee = round(v / _VAT_RATE, 2)
            return round(fee + v, 2), fee, v, True
        # Any other lone figure, wherever the LLM put it, is the fee before VAT; re-deriving
        # it as a grand total is the misplacement the combined prompt causes.
        vat = round(v * _VAT_RATE, 2)
        return round(v + vat, 2), v, vat, True

    if len(nonzero) == 2:
        big, small = nonzero
        # commis_amt is ~90%+ of the grand total at every supported VAT rate, so a
        # small value above this ratio can't be VAT — the pair must be (grand, fee).
        if small > big * 0.2:
            return big, small, round(big - small, 2), False
        # small is the VAT; is big the fee or the grand? Score both readings across every
        # supported rate and take the closest fit. An assumed rate drove it: rate_assumed=True.
        fee_err = min(abs(small - big * r) for r in _VAT_RATES)
        grand_err = min(abs(small - big * r / (1 + r)) for r in _VAT_RATES)
        if fee_err < grand_err:
            return round(big + small, 2), big, small, True
        return big, round(big - small, 2), small, True

    # 3+ distinct values (the LLM filled a field that should be blank, e.g. `total`): search
    # for a reconciling (grand, fee, vat) assignment rather than trusting position. Uses the
    # multiset, not the deduped `nonzero`, so a legitimately repeated figure can slot in.
    candidates = sorted((round(v, 2) for v in values.values() if v), reverse=True)[:4]
    for grand in candidates:
        rest = [v for v in candidates if v != grand]
        for fee, vat in itertools.permutations(rest, 2):
            if abs((fee + vat) - grand) <= 0.02:
                return grand, fee, vat, False
    # Nothing reconciles: trust the largest as grand and the smallest as vat (as the 2-value
    # branch does), recompute the fee.
    grand, vat = candidates[0], candidates[-1]
    logger.warning(
        "Fee-invoice amounts do not reconcile (%s) — trusting grand=%.2f & vat=%.2f, recomputing fee",
        {f: v for f, v in values.items() if v},
        grand,
        vat,
    )
    return grand, round(grand - vat, 2), vat, False


# Mirrors the LLM skip-list in llm/prompts/shared.py ROW_RULES rule 2 — the
# deterministic strip below is the safety net for when the model ignores it.
_SUMMARY_LABELS = (
    "TOTAL",
    "GRAND TOTAL",
    "NET AMOUNT",
    "รวม",
    "จำนวนเงินรวม",
    "จำนวนเงินค่าธรรมเนียม",
    "ทั้งสิ้น",  # GHL "จำนวนเงินทั้งสิ้น" / PayPal "รวมราคาทั้งสิ้น" grand-total labels
)


def _is_summary_row(label: str | None) -> bool:
    up = (label or "").strip().upper()
    if up.startswith("SUB"):  # "Subtotal" contains TOTAL but is not the summary line
        return False
    return any(k in up for k in _SUMMARY_LABELS)


# Split-footer lines a fee invoice can print below the fee items. The prompt asks for ONE
# consolidated TOTAL row, but the model sometimes emits each footer line as its own detail row
# (GHL: Bill Discount / After Discount / VAT / Grand Total); none is a real fee line. Bare
# "DISCOUNT" is NOT listed: it would match the real "Merchant Discount Rate (MDR)" fee line.
# Long/specific footer phrases — safe to match anywhere in the label.
_FEE_FOOTER_SUBSTR = ("BILL DISCOUNT", "AFTER DISCOUNT", "ภาษีมูลค่าเพิ่ม")
# Short footer words a real fee line can also *contain* ("VAT Advisory Fee",
# "ส่วนลดค่าบริการ") — so only a label that is ESSENTIALLY just the word ("VAT",
# "VAT 7%", "ส่วนลด") is treated as the footer line. See _is_bare_footer_label.
_FEE_FOOTER_BARE = ("VAT", "ส่วนลด")
# Subtotal-line prefixes, anchored so a real "Subscription Fee" / "Submerchant Fee" line is
# not swallowed as a footer.
_SUBTOTAL_PREFIXES = ("SUBTOTAL", "SUB TOTAL", "SUB-TOTAL")
_FEE_VAT_LABELS = ("ภาษีมูลค่าเพิ่ม", "VAT")
# The fee before VAT prints as the After-Discount / Sub-Total line (equal when the discount
# is 0); recovers the fee when the LLM drops it off the line row.
_FEE_SUBTOTAL_LABELS = ("AFTER DISCOUNT", "หักส่วนลด", "SUB TOTAL", "SUBTOTAL")
_FEE_GRAND_LABELS = ("GRAND TOTAL", "ทั้งสิ้น")

# Strips rate/percent/punctuation so a bare footer label ("VAT 7%") reduces to
# its keyword ("VAT") while a real fee line ("VAT Advisory Fee") does not.
_FOOTER_NOISE = re.compile(r"[\s\d%.,:\-]+")


def _is_bare_footer_label(up: str, keyword: str) -> bool:
    return _FOOTER_NOISE.sub("", up) == _FOOTER_NOISE.sub("", keyword.upper())


def _is_fee_summary_row(label: str | None) -> bool:
    """A bare Subtotal line, or any split-footer line, is a footer figure on a fee invoice,
    not a transaction row. Matching is anchored: stripping a real fee line is silent data
    loss, whereas a leaked footer row is visible and user-deletable."""
    up = (label or "").strip().upper()
    if up.startswith(_SUBTOTAL_PREFIXES) or _is_summary_row(label):
        return True
    if any(k in up for k in _FEE_FOOTER_SUBSTR):
        return True
    return any(_is_bare_footer_label(up, k) for k in _FEE_FOOTER_BARE)


def _labeled_footer_value(
    summaries: list, keywords: tuple[str, ...], prefer: tuple[str, ...] = ()
) -> float | None:
    """First numeric figure on a footer row whose label matches any keyword. `prefer` lists
    amount fields to read first so a stray figure in an earlier column doesn't win over the
    field the label names."""
    order = prefer + tuple(f for f in _AMT_FIELDS if f not in prefer)
    for s in summaries:
        up = (s.transaction or "").strip().upper()
        if any(k in up for k in keywords):
            v = next((_parse_amt(getattr(s, f)) for f in order if _parse_amt(getattr(s, f))), None)
            if v is not None:
                return v
    return None


def _rehome_lone_fee(row: ExtractedDetailRow) -> None:
    """On a fee-invoice LINE row, a lone figure is the fee before VAT whichever column the
    LLM put it in (the combined prompt's shared pay_amt rule can misplace it). Move it to
    commis_amt; a row already carrying commis_amt or tax_amt is untouched."""
    if _parse_amt(row.commis_amt) or _parse_amt(row.tax_amt):
        return
    src = [f for f in ("pay_amt", "total") if _parse_amt(getattr(row, f))]
    if len(src) == 1:
        row.commis_amt = getattr(row, src[0])
        setattr(row, src[0], None)


# Withholding-tax deduction rows — the bank's own tax line, never a card row.
# Mirrors llm/prompts/shared.py ROW_RULES rule 4.
_WHT_LABELS = ("WHT", "WITHHOLDING", "ภาษีเงินได้หัก", "หัก ณ ที่จ่าย", "ภาษีถูกหัก")


def _is_wht_row(label: str | None) -> bool:
    up = (label or "").strip().upper()
    return any(k in up for k in _WHT_LABELS)


def _is_total_anchor(row) -> bool:
    """The grand-total row the three statement layouts mandate, with a readable amount.

    Narrower than `_is_summary_row`: a real SCB statement prints TOTAL, then WITHHOLDING TAX,
    then NET AMOUNT; all three match that predicate and the last two carry no gross, so the
    last summary-shaped row would anchor on the wrong line. The SCB layout tells the model
    the same: "Do NOT use the separate NET AMOUNT or WITHHOLDING TAX lines for it."

    The amount must be readable: a blank or 0.00 gross is an unread total, so it falls
    through to `_TOTAL_MISSING` rather than accusing the lines of a statement-sized gap.
    """
    label = row.transaction
    if "NET AMOUNT" in (label or "").strip().upper() or _is_wht_row(label):
        return False
    return _is_summary_row(label) and bool(_parse_amt(row.pay_amt))


def _strip_noncard_rows(extracted: ExtractedCreditCardData, bank_code: str | None) -> None:
    """Keep only real card-transaction rows for plain statement banks, and check what is
    left against the total the document printed.

    BBL/KBANK/SCB have no other normalizer, so anything the LLM leaks stays in `details` and
    double-counts in the frontend's column sums. Mirrors the prompt's row-exclusion rules
    (llm/prompts/shared.py ROW_RULES) as a safety net:
      - summary lines (TOTAL / รวม / NET AMOUNT — rule 2),
      - withholding-tax lines (rule 4),
      - empty rows with a 0.00 / blank gross amount (rule 3) — a real SCB statement lists
        ~35 zero card-type rows plus TOTAL / WHT / NET AMOUNT.

    The summary row is consumed, not just dropped. `build_jv_rows` sums the same list into
    both sides, so a row the model never emitted is invisible to every later check, including
    the auto-post gate; the printed TOTAL is the only figure that knows how many rows there
    should have been. Nothing is repaired: a disagreement is a question for a human, and
    `warnings` parks the document for one.

    Gross only: a missing row moves all four columns together, and a misread cell on a
    present row is what `_review_flags`' per-row `unbalanced` catches."""
    rows = extracted.details
    # Read before the filter below drops it; scanned from the end (see `_is_total_anchor`).
    anchor = next((r for r in reversed(rows) if _is_total_anchor(r)), None)

    rows[:] = [
        r
        for r in rows
        if _parse_amt(r.pay_amt)  # non-zero gross — drops 0.00/blank rows
        and not _is_summary_row(r.transaction)
        and not _is_wht_row(r.transaction)
    ]

    if bank_code not in _STATEMENT_ANCHOR_CODES:
        # Generic, undetected, or a layout with its own footer handling: no prompt asked for
        # a total, so neither its absence nor a leaked summary row says anything about
        # completeness. Both branches are gated.
        return

    if anchor is None:
        extracted.warnings.append(_TOTAL_MISSING)
        return

    printed = _parse_amt(anchor.pay_amt) or 0.0  # truthy by construction, see the predicate
    lines_total = round(sum(_parse_amt(r.pay_amt) or 0.0 for r in rows), 2)
    if abs(lines_total - printed) > _RECON_TOL:
        extracted.warnings.append(_recon_mismatch(lines_total, printed))


# `KB1P554V2_SUM_451005282039001_20260721.pdf` → 451005282039001. KBANK writes one
# settlement report per merchant id and puts it in the name: an independent check that the
# model summarised the right block on a page that holds several.
_SETTLEMENT_FILE_MERCHANT = re.compile(r"_SUM_(\d{6,})_", re.IGNORECASE)


def _normalize_ar_settlement(
    extracted: ExtractedCreditCardData, original_filename: str | None
) -> None:
    """Consume the settlement report's printed TOTAL row and check the rows against it.

    The document is a stack of subtotals of the same money: a block per TERMINAL ID, then
    per-terminal summaries, a service summary, then the merchant summary. The prompt asks
    for the merchant summary alone plus its `TOTAL BY MERCHANT ID` line; Σ THB AMT over the
    emitted rows must equal the printed total, or the model summed blocks it was told to
    ignore and the JV would post the day's takings twice. A document without the row is
    flagged, not trusted. Nothing is repaired: a disagreement goes to a human.
    """
    rows = extracted.details
    # Scanned from the end (like `_strip_noncard_rows`): a TERMINAL or SERVICE block prints
    # its own "TOTAL"-shaped total above the real merchant summary.
    anchor = next((r for r in reversed(rows) if _is_total_anchor(r)), None)
    # The prompt asks for the label verbatim ("TOTAL BY MERCHANT ID"): reconciling against a
    # terminal/service block's total would make a wrong-block read look complete (Σ rows
    # equals that total by construction). Anything without "MERCHANT" is no anchor.
    if anchor is not None and "MERCHANT" not in (anchor.transaction or "").upper():
        anchor = None

    # `jv.build_jv_rows`'s grouping branch reads its three debit legs (commission / VAT /
    # net) from this row: per-payment-type rows print those columns as dashes. Kept on the
    # payload because `jv_for_document` rebuilds the JV from `review_payload` on approval.
    extracted.total_row = anchor

    rows[:] = [
        r
        for r in rows
        if _parse_amt(r.pay_amt)
        and not _is_summary_row(r.transaction)
        and not _is_wht_row(r.transaction)
    ]

    printed = _parse_amt(anchor.pay_amt) if anchor is not None else None
    if anchor is None or printed is None:
        extracted.warnings.append(_SETTLEMENT_TOTAL_MISSING)
    else:
        lines_total = round(sum(_parse_amt(r.pay_amt) or 0.0 for r in rows), 2)
        if abs(lines_total - printed) > _RECON_TOL:
            extracted.warnings.append(_recon_mismatch(lines_total, printed))
        else:
            # A real KBANK report prints COMM AMT / VAT AMT / NET AMT in full on the anchor
            # (detail rows dash them). When all three read, THB AMT = COMM + VAT + NET is a
            # second check on the row every other check trusts. Reached only once the row sum
            # confirms `printed`, so it catches a misread commis/tax/total cell.
            comm = _parse_amt(anchor.commis_amt)
            vat = _parse_amt(anchor.tax_amt)
            net = _parse_amt(anchor.total)
            if comm is not None and vat is not None and net is not None:
                anchor_sum = round(comm + vat + net, 2)
                if abs(anchor_sum - printed) > _RECON_TOL:
                    extracted.warnings.append(_recon_mismatch(anchor_sum, printed))

    from_file = _SETTLEMENT_FILE_MERCHANT.search(original_filename or "")
    from_doc = re.sub(r"\D", "", extracted.merchant_id or "")
    if from_file and from_doc and from_file.group(1) != from_doc:
        extracted.warnings.append(_merchant_mismatch(from_file.group(1), from_doc))


# A date printed inside a line description. Narrow (two or three groups separated by - / or
# .) because everything else numeric on these labels is identity (see
# `_clean_transaction_labels`).
_DATE_IN_LABEL = re.compile(r"\b\d{1,2}[-/.]\d{1,2}(?:[-/.]\d{2,4})?\b")


def _clean_transaction_labels(extracted: ExtractedCreditCardData) -> None:
    """The line description is a *key*, so it has to be the same next month.

    `canonical_payment_type` looks the saved GL mapping up by `transaction`,
    `unmapped_payment_types` decides from it whether the AI is asked, and `build_jv_rows`
    prints it as the JV line description. A label carrying the invoice's own date never
    matches twice; GHL reads as three lines run together

        TRANSACTION FEE 30-05-2026 / Gross Amount 1,277,748.00 Baht / DA00001562

    which made every monthly invoice a new payment type.

    Two conservative cuts: the first non-empty line, and any date token in it. Digits
    otherwise survive (`04-4100-03 SiamPay …` vs `04-4100-04 SiamPay …` are different
    accounts; same reason `_fold` in `credit_card/jv.py` keeps digits). A label that cleans
    to nothing keeps what it had.
    """
    for row in extracted.details:
        label = row.transaction or ""
        first = next((ln for ln in label.splitlines() if ln.strip()), label)
        cleaned = re.sub(r"\s+", " ", _DATE_IN_LABEL.sub(" ", first)).strip()
        if cleaned:
            row.transaction = cleaned


def _spread_footer_vat(line_rows: list, total_vat: float) -> str | None:
    """Split one footer VAT figure across fee line rows, proportional to each
    line's fee (commis_amt), the last row absorbing the rounding remainder. Sets
    pay_amt = fee + vat share and total = '0' per row. Rate-agnostic: the VAT is
    taken as printed on the document, never derived from an assumed rate.

    Returns a warning constant when the per-line fees couldn't drive the split
    (all blank → even split; some blank → those lines end at 0), else None."""
    fee_sum = sum(_parse_amt(r.commis_amt) or 0.0 for r in line_rows)
    if fee_sum <= 0:
        # No per-line fee to weight by: split VAT evenly and flag it.
        n = len(line_rows)
        allocated = 0.0
        for r in line_rows[:-1]:
            share = round(total_vat / n, 2)
            r.tax_amt = _fmt_amt(share)
            r.pay_amt = _fmt_amt(share)  # fee blank → pay == vat share
            r.total = "0"
            allocated += share
        last = line_rows[-1]
        last.tax_amt = _fmt_amt(round(total_vat - allocated, 2))
        last.pay_amt = last.tax_amt
        last.total = "0"
        return _FEE_UNALLOCATED

    allocated = 0.0
    for r in line_rows[:-1]:
        fee = _parse_amt(r.commis_amt) or 0.0
        vat = round(fee * total_vat / fee_sum, 2)
        r.tax_amt = _fmt_amt(vat)
        r.pay_amt = _fmt_amt(round(fee + vat, 2))
        r.total = "0"
        allocated += vat
    last = line_rows[-1]
    fee = _parse_amt(last.commis_amt) or 0.0
    vat = round(total_vat - allocated, 2)
    last.tax_amt = _fmt_amt(vat)
    last.pay_amt = _fmt_amt(round(fee + vat, 2))
    last.total = "0"
    # A blank line among priced lines got vat/pay = 0: warn rather than accept a 0.00 fee.
    if any((_parse_amt(r.commis_amt) or 0.0) <= 0 for r in line_rows):
        return _FEE_UNALLOCATED
    return None


def _normalize_fee_invoice(extracted: ExtractedCreditCardData, bank_code: str) -> None:
    """All processor fee invoices share one shape: N fee line items (VAT never printed per
    line) plus a footer carrying Subtotal / VAT / Grand Total, which the prompt emits as a
    final summary row.

    Primary path: consume the summary row(s) and spread the PRINTED VAT across the line
    items, for 1 or N lines and any VAT rate. Fallback (no usable summary): reconcile each
    row on its own, still consuming any summary-labeled row first (it would double-count in
    the frontend's column sums) unless that leaves no rows.
    """
    if bank_code in _NO_MERCHANT_ID_CODES:
        extracted.merchant_id = None
    rows = extracted.details
    if not rows:
        # The LLM found no rows at all: say so instead of showing a blank table.
        extracted.warnings.append(_NO_FEE_LINES)
        return

    if _has_negative_amount(rows):
        # Refund / chargeback / credit note: the spread and per-row solve assume positive
        # fees, so leave the rows as extracted and warn. (Guard, not support.)
        extracted.warnings.append(_NEGATIVE_UNSUPPORTED)
        return

    # A footer can print several summary lines (KTC: รวม subtotal and จำนวนเงินรวม grand
    # total); collect all by identity so none leaks through as a detail row.
    summaries = [r for r in rows if _is_fee_summary_row(r.transaction)]
    line_rows = [r for r in rows if not any(r is s for s in summaries)]

    for row in line_rows:
        _rehome_lone_fee(row)

    summary = None
    footer_vat = footer_fee = footer_grand = None
    if summaries:
        # A split footer prints each figure on its own line; read them by label. VAT drives
        # the spread; fee/grand recover the line fee when the model dropped it.
        footer_vat = _labeled_footer_value(summaries, _FEE_VAT_LABELS, prefer=("tax_amt",))
        footer_fee = _labeled_footer_value(summaries, _FEE_SUBTOTAL_LABELS, prefer=("commis_amt",))
        footer_grand = _labeled_footer_value(summaries, _FEE_GRAND_LABELS, prefer=("pay_amt",))
        # Prefer whichever summary row carries the most usable figures.
        summary = max(
            summaries,
            key=lambda r: sum(
                _parse_amt(getattr(r, f)) is not None for f in ("pay_amt", "commis_amt", "tax_amt")
            ),
        )
    elif len(rows) > 1:
        # No summary-looking label: a row whose fee equals the sum of the others is the
        # footer. Require a non-zero candidate fee, or all-blank commis_amt (0 = sum of 0s)
        # would misfire.
        for cand in rows:
            cand_fee = _parse_amt(cand.commis_amt) or 0.0
            others = [_parse_amt(r.commis_amt) or 0.0 for r in rows if r is not cand]
            # A real footer sums >=2 lines, so its fee strictly exceeds any single line; this
            # rejects two equal-fee lines each looking like "the sum of the others".
            if (
                cand_fee
                and others
                and abs(cand_fee - sum(others)) <= _RECON_TOL
                and cand_fee > max(others) + _RECON_TOL
            ):
                summary = cand
                line_rows = [r for r in rows if r is not cand]
                break

    if summary is not None:
        grand, sub, vat = (
            _parse_amt(summary.pay_amt),
            _parse_amt(summary.commis_amt),
            _parse_amt(summary.tax_amt),
        )
        if footer_vat is not None:
            vat = footer_vat  # split footer: VAT read off its own line
        elif vat is None and grand is not None and sub is not None:
            vat = round(grand - sub, 2)  # footer VAT = Grand − Subtotal
        if vat is not None and vat >= 0 and line_rows:
            # A blank commis_amt (the model put VAT there instead) would make the spread emit
            # pay = tax = VAT. Recover the single line's fee from the footer: After-Discount /
            # Sub-Total, else Grand − VAT.
            if sum(_parse_amt(r.commis_amt) or 0.0 for r in line_rows) == 0 and len(line_rows) == 1:
                fee = footer_fee
                if fee is None and footer_grand is not None and footer_grand > vat + 0.02:
                    fee = round(footer_grand - vat, 2)
                if fee:
                    line_rows[0].commis_amt = _fmt_amt(fee)
                else:
                    extracted.warnings.append(_MISSING_FEE)
            # Cross-check Σ fee + VAT against the printed totals: drift means a line fee was
            # misread, which the spread (it balances VAT exactly) cannot surface. Anchor
            # priority: a labeled Grand-Total line, the summary row's own pay_amt, then
            # Subtotal + VAT.
            fee_sum = sum(_parse_amt(r.commis_amt) or 0.0 for r in line_rows)
            anchor = footer_grand
            if anchor is None:
                anchor = grand
            if anchor is None and footer_fee is not None:
                anchor = round(footer_fee + vat, 2)
            if anchor is None and sub is not None:
                anchor = round(sub + vat, 2)
            # The anchor is the first non-zero column on a labeled row
            # (`_labeled_footer_value`), so on GHL, whose Net and Commission arrive swapped,
            # the "Grand Total" figure is the fee BEFORE VAT and disagrees with Σ fee + VAT by
            # exactly the VAT on every document (39,653.73 vs 37,059.56). It corroborates the
            # lines if it equals EITHER the grand total or the sub-total the fee sum already
            # is; only a figure that is neither means a line fee was misread.
            reconciles = anchor is not None and (
                abs(fee_sum + vat - anchor) <= _RECON_TOL or abs(fee_sum - anchor) <= _RECON_TOL
            )
            if anchor is not None and not reconciles:
                extracted.warnings.append(
                    _recon_mismatch(round(fee_sum + vat, 2), round(anchor, 2))
                )
            spread_warning = _spread_footer_vat(line_rows, vat)
            if spread_warning:
                extracted.warnings.append(spread_warning)
            rows[:] = line_rows
            return
        logger.warning(
            "Fee invoice %s: summary row found but VAT unusable (grand=%s sub=%s vat=%s) — "
            "falling back to per-row solve",
            bank_code,
            summary.pay_amt,
            summary.commis_amt,
            summary.tax_amt,
        )

    # Fallback: reconcile each row on its own. Strip summary-labeled rows first, unless that
    # empties the list (a lone TOTAL row IS the invoice).
    if summaries and line_rows:
        rows[:] = line_rows
    assumed_rate = False
    for row in rows:
        solved = _solve_fee_row({f: _parse_amt(getattr(row, f)) for f in _AMT_FIELDS})
        if solved:
            grand, fee, vat, rate_assumed = solved
            row.pay_amt = _fmt_amt(grand)
            row.commis_amt = _fmt_amt(fee)
            row.tax_amt = _fmt_amt(vat)
            assumed_rate = assumed_rate or rate_assumed
        row.total = "0"
    if assumed_rate:
        extracted.warnings.append(_ASSUMED_RATE)


def _normalize_bay_statement(extracted: ExtractedCreditCardData) -> None:
    """BAY statements print VAT and NET only on the TOTAL line: per-row values are blank and
    the LLM sometimes returns the TOTAL line as a detail row (or grabs the WHT column as
    tax). Deterministic repair:

    1. Find the summary row (by label, or gross ≈ Σ other rows' gross) and remove it from
       details.
    2. Check the summary's gross against Σ gross of the remaining rows: the JV balances
       whatever survives, so consuming the summary for the VAT spread is not verifying the
       rows. Missing or unreadable is `_TOTAL_MISSING`; readable but disagreeing is
       `reconMismatch` (`_recon_mismatch`), as in `_strip_noncard_rows`.
    3. Total VAT = summary gross − commission − net (immune to wrong-column
       reads); fallback to the summary row's own tax value.
    4. Spread the VAT across detail rows proportional to commission (VAT is
       levied on the fee), last row absorbing the rounding remainder.
    5. Fill per-row net = gross − commission − tax.

    OCR values already present per row are kept (compute-when-blank only).
    """
    rows = extracted.details
    if not rows:
        return

    if _has_negative_amount(rows):
        # Refund / credit-note line: the VAT spread and net arithmetic assume
        # positive amounts, so show the rows as extracted and warn. (Guard only.)
        extracted.warnings.append(_NEGATIVE_UNSUPPORTED)
        return

    summary = next((r for r in rows if _is_summary_row(r.transaction)), None)
    if summary is None and len(rows) > 1:
        # Label garbled? A row whose gross equals the sum of all the others is the total line.
        for cand in rows:
            others = [_parse_amt(r.pay_amt) or 0.0 for r in rows if r is not cand]
            if others and abs((_parse_amt(cand.pay_amt) or 0.0) - sum(others)) <= 0.02:
                summary = cand
                break

    s_gross: float | None = None
    total_vat: float | None = None
    if summary is not None:
        s_gross, s_commis, s_net = (
            _parse_amt(summary.pay_amt),
            _parse_amt(summary.commis_amt),
            _parse_amt(summary.total),
        )
        if s_gross is not None and s_commis is not None and s_net is not None:
            total_vat = round(s_gross - s_commis - s_net, 2)
        else:
            total_vat = _parse_amt(summary.tax_amt)
        rows[:] = [r for r in rows if r is not summary]  # identity, not value equality

    # Gross only, as in `_strip_noncard_rows`. `not s_gross` also catches a 0.00 or blank
    # summary read: an unread total, not a document that totals nothing.
    if not s_gross:
        extracted.warnings.append(_TOTAL_MISSING)
    else:
        lines_total = round(sum(_parse_amt(r.pay_amt) or 0.0 for r in rows), 2)
        if abs(lines_total - s_gross) > _RECON_TOL:
            extracted.warnings.append(_recon_mismatch(lines_total, s_gross))

    blank_tax_rows = [r for r in rows if not _parse_amt(r.tax_amt)]
    # total_vat covers ALL detail rows: subtract tax already filled by OCR before spreading
    # the remainder, or the two together overshoot the true VAT.
    prefilled_vat = sum(_parse_amt(r.tax_amt) or 0.0 for r in rows)
    remaining_vat = round(total_vat - prefilled_vat, 2) if total_vat is not None else None
    if remaining_vat is not None and remaining_vat < -0.02:
        logger.warning(
            "BAY statement: pre-filled per-row VAT (%.2f) exceeds summary-derived "
            "total VAT (%.2f) — skipping VAT spread, falling back to per-row arithmetic",
            prefilled_vat,
            total_vat,
        )
    if remaining_vat and remaining_vat > 0 and blank_tax_rows:
        commis_sum = sum(_parse_amt(r.commis_amt) or 0.0 for r in blank_tax_rows)
        if commis_sum > 0:
            allocated = 0.0
            for r in blank_tax_rows[:-1]:
                share = round((_parse_amt(r.commis_amt) or 0.0) * remaining_vat / commis_sum, 2)
                r.tax_amt = _fmt_amt(share)
                allocated += share
            blank_tax_rows[-1].tax_amt = _fmt_amt(round(remaining_vat - allocated, 2))
        else:
            # VAT exists but no per-row commission to weight by: leave tax blank (net-fill
            # below treats it as 0) and flag it.
            extracted.warnings.append(_FEE_UNALLOCATED)
    else:
        # No usable summary row: per-row fallback, tax = gross − commis − net.
        for r in blank_tax_rows:
            gross, commis, net = (
                _parse_amt(r.pay_amt),
                _parse_amt(r.commis_amt),
                _parse_amt(r.total),
            )
            if gross is None or commis is None or net is None:
                continue
            computed = round(gross - commis - net, 2)
            if computed >= 0:
                r.tax_amt = _fmt_amt(computed)

    for r in rows:
        if _parse_amt(r.total):  # blank or 0 → compute (a 0 net on a statement row is never real)
            continue
        gross, commis = _parse_amt(r.pay_amt), _parse_amt(r.commis_amt)
        tax = _parse_amt(r.tax_amt) or 0.0  # no VAT derived → net = gross − commis
        if gross is None or commis is None:
            continue
        net = round(gross - commis - tax, 2)
        if net >= 0:
            r.total = _fmt_amt(net)
