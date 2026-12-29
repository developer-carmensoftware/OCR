"""Email Automation: request payloads for the Settings API.

Called by our settings screen (`#/CreditCardOCR/email-settings`, decision-log #34) with the
user's Carmen token, and by Carmen itself for the posting credential.

Contract: docs/CARMEN_INTEGRATION.md sections 2.3 (settings) and 2.6 (posting credential).
"""

from datetime import datetime

from pydantic import BaseModel, Field, SecretStr

from app.models.schemas.common import Page

# The tenant is the pair (host, bu); `uri` is the value Carmen already passes to
# `/auth/exchange`. Only its hostname is used to look the tenant up
# (`routers/email_automation/settings_api._tenant_host`).
URI_DOC = "Carmen origin, e.g. https://hotelgroup.carmenwork.com — the value sent to /auth/exchange"


class RuleIn(BaseModel):
    bank_code: str | None = None
    bank_sender_email: str | None = None
    # Required, at least one non-empty entry: an attachment matching no pattern is never
    # extracted. A list because a bank may alternate between `MDR_...` and `Commission_...`
    # or an employee may rename the PDF; `.pdf` accepts every PDF.
    #
    # Not on the KBANK rule: its files are fixed by `doc_type` (`E-TAX_INVOICE_CARD_*` off,
    # `SUM_<merchant_id>` on, `imap.kbank_file`; decision-log #37). Ignored there.
    filename_patterns: list[str] = Field(default_factory=list)
    pdf_password: str | None = None  # write-only: omit = keep, "" = clear
    is_active: bool = True
    # Which of the two KBANK documents this rule's files are (constants.DocType); the rule
    # must say, since a settlement report and its commission invoice share the bank, date and
    # tax invoice number. Omit = keep the stored value (F-5); a rule with none is a fee invoice.
    #
    # `ar_reconcile` is also the switch itself (decision-log #31): an active rule of that
    # type means "reconcile this bank", and this payload is the one writer. How the JV
    # groups (Detail/Summary) is the mapping page's.
    doc_type: str | None = None
    # The merchant whose settlement report this rule reads — `SUM_<merchant_id>` in the
    # file's name. Required on a settlement rule, one per bank. Omit = keep, "" = clear.
    merchant_id: str | None = None


class SettingsIn(BaseModel):
    uri: str = Field(description=URI_DOC)
    bu: str
    enabled: bool = False
    # The customer's own addresses. Empty accepts any sender. A second layer over the
    # envelope tag, never a replacement (CARMEN_INTEGRATION.md section 2.5).
    owner_emails: list[str] = Field(default_factory=list)
    tax_ids: list[str] = Field(default_factory=list)
    rules: list[RuleIn] = Field(default_factory=list)
    # False = every document waits for a human before it reaches Carmen.
    #
    # **Omit = keep whatever is stored**, the one field on this full-replace payload that
    # merges (as `_merge_rule` does for `pdf_password_enc`). This route is the only writer,
    # so a caller unaware of the field would otherwise switch review back on with every
    # unrelated save.
    auto_post: bool | None = None
    # The `version` the caller's copy was read with; the save is a 409 `settings_changed`
    # when someone has saved since (decision-log #64). **Omit = no check**, for a caller that
    # does not track it. Null is a real value: a BU nobody has saved yet.
    version: str | None = None


class TokenIn(BaseModel):
    """The posting credential (section 2.6), kept out of SettingsIn so an ordinary settings
    change never re-transmits the secret. SecretStr keeps it out of validation errors and logs.
    """

    uri: str = Field(description=URI_DOC)
    bu: str
    token: SecretStr
    from_link: bool = Field(
        default=False,
        description=(
            "True when the token came in Carmen's menu link rather than being set on purpose: "
            "it then replaces the stored credential only if that one no longer works "
            "(decision-log #45). Omitted or false, it replaces it outright."
        ),
    )
    # `uri` is an identity input only: the origin we verify against and post to is derived
    # from tenants.host (`_safe_carmen_uri`), never this payload (a payload `carmen_uri`
    # would let us validate a token against one origin and post to another). Extra fields
    # are ignored, so a caller still sending `host` or `carmen_uri` keeps working.


class ReviewDocument(BaseModel):
    """One row of the queue, under whichever tab it belongs to.

    Which half is filled depends on status. A waiting document carries its payload (what it
    is worth, why it may need a look); a resolved one only what the ledger columns remember,
    since `_finish` clears `review_payload`: the JV number, or the reason it did not post.
    Reporting `total: 0.00` for a posted document would be wrong, not missing.
    """

    id: str
    created_at: datetime | None = None
    attachment: str
    status: str
    bank_code: str | None = None
    doc_no: str | None = None

    # Only while pending_review (read out of review_payload).
    doc_date: str | None = None
    # Sum of the gross column (the JV's credit side), from the stored details: JV rows do
    # not exist until the review screen builds them.
    total: float = 0.0
    line_count: int = 0
    flags: list[str] = Field(default_factory=list)
    # Payment types nothing could map, the AI included, while a document waits: one empty
    # picker per entry.
    unmapped: list[str] = Field(default_factory=list)
    # Which GL rules the AI invented; `mapping_guessed` says only THAT it did.
    guessed: list[str] = Field(default_factory=list)

    jv_no: str | None = None
    reason_code: str | None = None
    error_message: str | None = None
    reviewed_by_name: str | None = None
    reviewed_at: datetime | None = None


class ReviewDocumentDetail(ReviewDocument):
    """A single document, opened. Adds the payload the review screen edits.

    `extracted` is an `/extract` response verbatim, which `useOcrExtraction.applyExtractedData`
    consumes as the wizard does.
    """

    extracted: dict = Field(default_factory=dict)

    # What the AI proposed for each key in `guessed`, as `{key: {dept, acc}}`; detail only.
    # They reach the BU's config when a human approves, so this is where the screen reads them.
    suggested: dict[str, dict[str, str]] = Field(default_factory=dict)

    # `fee_invoice` or `ar_reconcile`: different JVs, rendered differently; only one is
    # editable in the browser.
    doc_type: str = "fee_invoice"

    # AR-reconciliation documents only: the JV it would post, built server-side against the
    # BU's current mapping; `approve` posts exactly these rows.
    ar_jv: dict | None = None


class ActivityRow(ReviewDocument):
    """One line of the activity table — an email document OR a manual scan.

    A subclass because every other field means the same for both sources and the browser
    renders one row component; `source` is what differs.

    A manual row's pending-only fields (`doc_date`, `total`, `line_count`, `flags`) stay at
    their defaults: a manual scan is posted or `scanned` (charged, never posted, not resumable).
    """

    source: str  # "email" | "manual" | "pms" (a PMS Data Bank day, CA-119)

    # Who ran the scan, for a manual row. Not `reviewed_by_name`: that is a stored ledger
    # column and nobody reviewed a manual scan. This is resolved at read time from
    # `ocr_sessions` via `username_map`, so it decays to None once the session is scrubbed.
    posted_by_name: str | None = None

    # A posted JV that owed VAT and whose input-tax record was never resolved (step 4 died
    # or was skipped, box unticked, filing refused); the row offers `POST
    # /activity/{card_id}/input-tax`. Email rows answer from their card too (CA-111); one
    # posted before that has no sums stamped, so only its `error_message` note shows.
    input_tax_owed: bool = False

    # The credit card behind the row, which the input-tax endpoints key on (a manual row's
    # `id` already is one). None for PMS days, unposted email rows, and duplicates.
    card_id: str | None = None


class ActivityPage(Page[ActivityRow]):
    """The activity window plus the counts behind the filter chips.

    Counts span every row, not the page, keyed by filter name; every key is present even at
    zero so the chip strip does not jump as documents resolve.
    """

    counts: dict[str, int] = Field(default_factory=dict)


class ReviewStatus(BaseModel):
    """What the automation page needs to choose which of its four states to render.

    `counts` is keyed by tab, not database status, because two tabs are unions (`TABS` in
    routers/email_automation/review.py); every tab is present even at zero.
    """

    enabled: bool = False
    auto_post: bool = False
    entitled: bool = False
    ingest_address: str | None = None
    blockers: list[str] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)


class InputTaxOwedOut(BaseModel):
    """Whether a posted card still owes its input-tax record (the row's `input_tax_owed`) and,
    if so, what the late-filing dialog shows; `owed` alone otherwise (the wizard's draft-restore
    check asks only that). `periods` are the months it may still be filed in, oldest first
    ("YYYY-MM"), the first the default; empty with `expired` once the 6-month window passes.
    """

    owed: bool
    doc_no: str | None = None
    doc_date: str | None = None  # DD/MM/YYYY, as everywhere else on the API
    bank_code: str | None = None
    branch_no: str | None = None
    commis_amt: float | None = None
    tax_amt: float | None = None
    # The bank's registered identity: what posts unless overridden; seeds the dialog's fields.
    vendor_name: str | None = None
    tax_id: str | None = None
    periods: list[str] = Field(default_factory=list)
    expired: bool = False


class InputTaxOverrides(BaseModel):
    """What the reviewer corrected on the input-tax panel.

    Only what the machine can get wrong and a human can see: a bank whose registered identity
    is missing or stale, and a profile resolved from a rate the document does not quite
    state. The rest is the JV's own detail lines or already editable above (the tax period
    follows the document date at approve); filing late is the one place it is chosen
    (`LateInputTaxIn`).

    Not the whole ACTX body: `build_input_tax_payload` assembles it, sums `details`, and
    reads a profile's rate and wording from Carmen's list; a browser says *which* profile,
    never defines one.
    """

    vendor_name: str | None = Field(None, max_length=200)
    tax_id: str | None = Field(None, max_length=20)
    profile_code: str | None = Field(None, max_length=20)


class LateInputTaxIn(InputTaxOverrides):
    """The late-filing dialog: the approve panel's corrections plus two after-the-fact fields.

    `branch_no`, since a posted card has no document left to correct it on. `period`, since a
    late claim may belong in a later month (the Revenue Code allows six); the server checks
    it is one of the offered `periods`. Absent = the document's own month.
    """

    branch_no: str | None = Field(None, max_length=50)
    period: str | None = Field(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


class ApproveIn(BaseModel):
    """What the reviewer approved, as it appeared on their screen.

    `rows` are the JV rows the screen displayed, not a request to rebuild them: the screen
    derives them against the live accounting config, so rebuilding would risk posting
    something other than what was on screen. Same trust model as the wizard, and narrower
    (`proxy_gljv` takes a fully client-built body; this one builds the envelope itself).
    """

    extracted: dict
    rows: list[dict] = Field(default_factory=list)
    # Unchecked: the JV posts alone and the queue row offers to file the VAT record later,
    # or to mark it keyed by hand (CA-111). Defaults on, as the machine path does.
    post_input_tax: bool = True
    # Absent from the auto-post path, which has nobody to correct anything.
    input_tax: InputTaxOverrides | None = None


class ApproveResult(BaseModel):
    jv_no: str = ""
    # Set when the JV posted but the input-tax record did not. The document stays `posted`:
    # the JV is in Carmen's books with no rollback, so the VAT is a separate errand.
    tax_note: str | None = None


class RejectIn(BaseModel):
    """Optional free text; it lands on `#/admin/email`."""

    reason: str | None = None
