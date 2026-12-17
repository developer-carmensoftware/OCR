"""Application-wide constants, so a typo fails at import instead of at runtime."""


class Module:
    """Module IDs: must match the `modules.id` primary keys."""

    CREDIT_CARD_OCR = "credit_card_ocr"
    AP_INVOICE = "ap_invoice"
    CC_AR_RECONCILE = "cc_ar_reconcile"
    PMS_INTERFACE = "pms_interface"


class DocType:
    """What kind of credit-card document this is: `credit_cards.doc_type`.

    KBANK prints one tax invoice number across a commission tax invoice and a merchant
    settlement report. Both post their own JV, and the duplicate guard keys on
    (tenant, doc_no, doc_date), so without this column the second is refused as a copy.
    """

    FEE_INVOICE = "fee_invoice"
    AR_RECONCILE = "ar_reconcile"  # KBANK KB1P554V2 merchant settlement report
    ALL = (FEE_INVOICE, AR_RECONCILE)


# The one bank whose email rule is a reconciliation toggle rather than filename patterns:
# off reads its commission tax invoice, on its settlement report for one merchant
# (`imap.kbank_file`). ponytail: one bank, by name; a second settlement layout needs its
# file names here and `banks.settlement_grouping` read instead.
SETTLEMENT_BANK = "KBANK"


class PostType:
    """How finely a settlement-report JV splits its credit side.

    DETAIL credits one line per printed payment type ("VS INTER UP PREM"); SUMMARY folds
    them onto the payment type's first token ("VS"); see `group_key` in
    `services/credit_card/jv.py`. The modes produce different key strings, so their GL
    mappings coexist as ordinary rows in `bu_accounting_mapping_entries` (decision-log #29).
    """

    DETAIL = "Detail"
    SUMMARY = "Summary"
    ALL = (DETAIL, SUMMARY)


class GLFields:
    """Fixed GL field names used in credit-card mapping suggestions."""

    FIXED_TYPES = ["Credit card commission", "Input Tax", "Bank Account"]


class ExpenseAccounts:
    """Filters for selecting expense-type accounts from Carmen."""

    VALID_TYPES = {"e", "expense", "exp", "expenditure"}
    CODE_PREFIXES = ("5", "6", "7")


class BlockedHosts:
    """Hostnames that are never allowed as Carmen URIs (SSRF protection)."""

    LOOPBACK = {"localhost", "ip6-localhost", "ip6-loopback", "broadcasthost"}
