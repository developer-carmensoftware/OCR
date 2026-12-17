"""
Unit tests for services/email_ingest_service.py's `_process_attachment` pipeline
and the `_claim` dedupe ledger.

Every collaborator (extraction, GL config, Carmen posting, credit consume/refund,
task creation) is monkeypatched at the name it is imported under in
the email_automation modules — the same style as test_carmen_proxy.py's `_patch_service`.
Only `_claim`/`_finish` (the ledger read/write) and the pure JV math in credit_card/jv.py
run for real, against a hand-built fake AsyncSession that stores/returns the
actual EmailDocument ORM instances in memory (no schema, no real DB).

`_open_or_fail` is mocked because the blobs are `b"fake"`, which the magic-byte
check correctly refuses; the gate itself is tested separately below.
"""

from contextlib import ExitStack, asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.dml import Update

from app.exceptions import (
    CarmenServiceError,
    ConflictError,
    InsufficientCredits,
    ModuleDisabled,
    NotFoundError,
    ValidationError,
)
from app.models.billing import UserNotification
from app.models.schemas import ExtractedCreditCardData
from app.models.schemas.config import AccountingConfigResponse
from app.models.schemas.ocr import ExtractedDetailRow
from app.services.email_automation import imap, ingest, ledger, pipeline, review
from app.services.shared.carmen import CarmenAPIError

TENANT_ID = str(uuid4())


# ── Fake AsyncSession ──────────────────────────────────────────────────────────


class _FakeDB:
    """In-memory stand-in for AsyncSession: real object identity through
    add()/get(), configurable commit() failure for the dedupe path."""

    def __init__(self, fail_commit_on_call: int | None = None, scalar=None, pending_payloads=None):
        self.added: list = []
        self._fail_commit_on_call = fail_commit_on_call
        self._commit_calls = 0
        self.rollback = AsyncMock()
        # Whatever `db.scalar()` answers. `None` is the only safe default: several callers
        # read it, and they read it differently — `_pending_count` treats it as a number
        # (`or 0`), `_already_pending` treats it as a row and asks `hit is not None`, and
        # `notify_collapsed` treats it as an existing notification row or its absence. A
        # list is consumed one call at a time (a poll doing several scalar reads per
        # tenant, in call order); a single value repeats for every call, unchanged from
        # before this had callers that needed more than one answer.
        self._scalar = scalar
        # `_already_pending`'s own query: the `review_payload` dicts of every row already
        # matching (tenant, status, bank_code, doc_no) — everything it then filters by
        # `doc_type` in Python. Default empty, matching the old `scalar=None` default it
        # replaced: "nothing else in the queue for this key".
        self._pending_payloads = pending_payloads or []

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, *_a, **_kw):
        if isinstance(self._scalar, list):
            return self._scalar.pop(0) if self._scalar else None
        return self._scalar

    async def execute(self, *_a, **_kw):
        result = MagicMock()
        result.scalars.return_value.all.return_value = self._pending_payloads
        # Same "None is the only safe default" rule as `_scalar` above, extended to the
        # other two access patterns this fake now has to support: a plain MagicMock's
        # `.scalars().first()`/`.scalar_one_or_none()` are themselves truthy Mocks, which
        # would tell an unrelated caller (e.g. `_ar_setting`, `_settlement_recently_posted`
        # on the ordinary fee-invoice path) that a row exists when none was ever queued.
        result.scalars.return_value.first.return_value = None
        result.scalar_one_or_none.return_value = None
        return result

    async def commit(self):
        self._commit_calls += 1
        if self._commit_calls == self._fail_commit_on_call:
            raise IntegrityError("dup", {}, Exception("unique violation"))

    async def get(self, model, ident):
        return next((o for o in self.added if getattr(o, "id", None) == ident), None)


def _session_factory(fake_db: _FakeDB):
    @asynccontextmanager
    async def _factory():
        yield fake_db

    return _factory


@contextmanager
def _patch_sessions(factory):
    """`async_session` the way the pre-split email_ingest_service had it: one binding.

    The same functions now live in four modules, each with its own
    `from app.database import async_session`, so patching only `ingest` would leave every
    ledger/pipeline/review function on the real database — which the DB guard in
    tests/conftest.py then fails loudly. Patching all four reproduces exactly the one
    session the tests were written against.
    """
    with ExitStack() as stack:
        for mod in (ingest, pipeline, ledger, review):
            stack.enter_context(patch.object(mod, "async_session", factory))
        yield


# ── Fixtures ────────────────────────────────────────────────────────────────────

MAPPINGS = {
    "commission": {"dept": "GEN", "acc": "5100"},
    "tax": {"dept": "GEN", "acc": "1150"},
    "net": {"dept": "GEN", "acc": "1010"},
    "Visa": {"dept": "GEN", "acc": "1130V"},
}


def _extracted(**overrides) -> ExtractedCreditCardData:
    defaults = dict(
        doc_no="INV-001",
        doc_date="15/01/2026",
        bank_company_name="Krungthai Card",
        bank_name="KTC",
        company_name="Test Hotel",
        doc_name="Fee invoice",
        raw_text="",
        tax_ids=["1234567890123"],
        is_duplicate=False,
        details=[
            ExtractedDetailRow(
                transaction="Visa",
                pay_amt="1000.00",
                commis_amt="30.00",
                tax_amt="2.10",
                total="967.90",
            )
        ],
    )
    defaults.update(overrides)
    return ExtractedCreditCardData(**defaults)


def _config(**overrides) -> AccountingConfigResponse:
    fields = {"mappings": MAPPINGS, "file_prefix": "PRE", "file_source": "SRC"}
    fields.update(overrides)
    return AccountingConfigResponse(**fields)


class _Patches:
    """Context manager bundling every collaborator patch _process_attachment needs."""

    def __init__(
        self,
        *,
        extracted: ExtractedCreditCardData,
        config: AccountingConfigResponse,
        carmen_result: dict | None,
        carmen_side_effect=None,
        suggested: dict | None = None,
        suggest_side_effect=None,
        conflict: str | None = None,
        tax_note: str | None = None,
        extract_side_effect=None,
        open_password: str | None = None,
        open_side_effect=None,
        possibly_posted: str | None = None,
    ):
        self.extracted = extracted
        self.config = config
        self.carmen_result = carmen_result
        self.carmen_side_effect = carmen_side_effect
        self.refund_document = AsyncMock()
        self.consume_document = AsyncMock(return_value="credit")
        self.mark_submitted = AsyncMock()
        self.suggest = AsyncMock(return_value=suggested or {}, side_effect=suggest_side_effect)
        self.extract = AsyncMock(return_value=extracted, side_effect=extract_side_effect)
        # The password that unlocked the file, or a _Skip for one nothing opened. Both
        # sit above `consume_document`, so neither costs the customer anything.
        self.open_or_fail = AsyncMock(return_value=open_password, side_effect=open_side_effect)
        self.foreign_tax_id = AsyncMock(return_value=conflict)
        self.possibly_posted = AsyncMock(return_value=possibly_posted)
        self.mark_token_unverified = AsyncMock()
        self.post_input_tax = AsyncMock(return_value=tax_note)
        self.stamp_input_tax = AsyncMock()
        # Exposed like every other collaborator so a test can assert the JV was *not*
        # posted. The patch is stopped by the time `_run` returns, so reaching for
        # `ingest.carmen.post_gljv` afterwards finds the real function again.
        self.post_gljv = AsyncMock(return_value=carmen_result, side_effect=carmen_side_effect)
        self._stack = []

    def __enter__(self):
        patches = [
            patch.object(pipeline, "assert_module_enabled", AsyncMock(return_value=None)),
            patch.object(pipeline, "consume_document", self.consume_document),
            patch.object(pipeline, "refund_document", self.refund_document),
            patch.object(pipeline, "create_task", AsyncMock(return_value=MagicMock(id=uuid4()))),
            patch.object(pipeline.ocr_service, "extract_stateless", self.extract),
            patch.object(pipeline, "_open_or_fail", self.open_or_fail),
            patch.object(ingest.es, "foreign_tax_id", self.foreign_tax_id),
            patch.object(pipeline, "_possibly_posted", self.possibly_posted),
            patch.object(ingest.credential, "mark_token_unverified", self.mark_token_unverified),
            patch.object(pipeline, "_post_input_tax", self.post_input_tax),
            patch.object(pipeline, "_stamp_input_tax", self.stamp_input_tax),
            patch.object(pipeline, "finalize_extraction", AsyncMock(return_value=self.extracted)),
            patch.object(pipeline, "mark_task_failed", AsyncMock()),
            patch.object(pipeline, "_mark_submitted", self.mark_submitted),
            patch.object(pipeline, "get_accounting_config", AsyncMock(return_value=self.config)),
            patch.object(pipeline, "_suggest_missing_mappings", self.suggest),
            patch.object(pipeline.carmen, "post_gljv", self.post_gljv),
        ]
        for p in patches:
            p.start()
            self._stack.append(p)
        return self

    def __exit__(self, *a):
        for p in reversed(self._stack):
            p.stop()


# One "Other" rule that claims any .jpg — the gate is exercised on its own below.
RULES = [{"bank_code": None, "filename_patterns": [".jpg"], "is_active": True}]


async def _run(
    fake_db,
    *,
    filename="statement.jpg",
    blob=b"fake",
    message_id="<msg-1@bank.co.th>",
    sender="no-reply@ktc.co.th",
    people=None,
    owner_emails=None,
    rules=None,
    carmen_token="dev-tok",
    carmen_uri="https://hotel.carmenwork.com",
    auto_post=True,
    passwords=None,
    tax_summary=None,
    **patch_kwargs,
):
    """Runs `_process_attachment` — the whole per-attachment pipeline for a tenant the
    envelope already identified: claim, gate, charge, extract, verify, post.

    Returns (outcome, patches) so callers can assert on refund_document /
    consume_document / extract calls, not just the outcome string.

    `auto_post` defaults True because that is the behaviour every test in this file
    predates the review queue and asserts: the document goes all the way to Carmen. The
    review-fork tests pass False explicitly, so the default can never make one of them
    pass for the wrong reason.
    """
    with (
        _patch_sessions(_session_factory(fake_db)),
        _Patches(**patch_kwargs) as p,
    ):
        outcome = await ingest._process_attachment(
            tenant_id=TENANT_ID,
            message_id=message_id,
            sender=sender,
            people=sender if people is None else people,
            owner_emails=owner_emails or [],
            filename=filename,
            blob=blob,
            rules=RULES if rules is None else rules,
            passwords=passwords or [],
            carmen_token=carmen_token,
            carmen_uri=carmen_uri,
            auto_post=auto_post,
            tax_summary=tax_summary,
        )
    return outcome, p


# ── Happy path ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_happy_path_posts_and_records_ledger():
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-999"},
    )
    assert outcome == "posted"
    ledger = db.added[0]
    assert ledger.status == "posted"
    assert ledger.doc_no == "INV-001"
    assert ledger.jv_no == "JV-999"
    assert ledger.reason_code is None
    p.refund_document.assert_not_called()

    notifications = [o for o in db.added if isinstance(o, UserNotification)]
    assert len(notifications) == 1
    assert str(notifications[0].tenant_id) == TENANT_ID
    assert notifications[0].type == "document_posted"
    assert notifications[0].payload["doc_no"] == "INV-001"
    assert notifications[0].payload["jv_no"] == "JV-999"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tax_note", "filed"),
    [(None, True), ("Input tax not recorded: no active tax profile at 5.00%", False)],
    ids=["filed", "refused"],
)
async def test_auto_post_stamps_what_a_late_filing_needs_after_the_row_is_finished(tax_note, filed):
    """CA-111: the sums (and whether the claim was filed) go on the card, or a refused claim
    is one nobody can file later — the extraction is gone once the row is finished. Stamped
    after `_finish`, so the card owes nothing until the row's note is already written."""
    db = _FakeDB()
    seen_status: list[str] = []
    with (
        _patch_sessions(_session_factory(db)),
        _Patches(
            extracted=_extracted(),
            config=_config(),
            carmen_result={"Code": 0, "InternalMessage": "JV-999"},
            tax_note=tax_note,
        ) as p,
    ):
        p.stamp_input_tax.side_effect = lambda *a, **k: seen_status.append(db.added[0].status)
        await ingest._process_attachment(
            tenant_id=TENANT_ID,
            message_id="<msg-1@bank.co.th>",
            sender="no-reply@ktc.co.th",
            people="no-reply@ktc.co.th",
            owner_emails=[],
            filename="statement.jpg",
            blob=b"fake",
            rules=RULES,
            passwords=[],
            carmen_token="dev-tok",
            carmen_uri="https://hotel.carmenwork.com",
            auto_post=True,
            tax_summary=None,
        )
    p.stamp_input_tax.assert_awaited_once()
    args, kwargs = p.stamp_input_tax.await_args
    assert args[0] == TENANT_ID
    assert args[3] is None  # a fee invoice sums its own detail lines
    assert kwargs["filed"] is filed
    assert seen_status == ["posted"]


@pytest.mark.asyncio
async def test_a_parked_failure_rings_no_bell_of_its_own():
    """A Carmen refusal used to write `document_failed` here, because the row was finished.
    It parks now, and the bell for it is raised once per BU per poll by `_notify_pending`
    instead — a dead credential fails EVERY document of the BU, which is exactly the
    twenty-row burial that batching rule exists to prevent."""
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 1, "UserMessage": "Insufficient balance"},
    )
    assert outcome == "pending_review"
    assert [o for o in db.added if isinstance(o, UserNotification)] == []


@pytest.mark.asyncio
async def test_an_ordinary_park_is_not_news():
    """The review fork itself still rings nothing. The queue's own count is the channel for
    "there is work", and a bell per forwarded statement would ring every morning."""
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        auto_post=False,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code is None
    assert [o for o in db.added if isinstance(o, UserNotification)] == []


@pytest.mark.asyncio
async def test_a_file_no_rule_wanted_does_not_notify():
    """The customer's own filename rules saying "not this file" is not news.

    Every bank zip carries a summary PDF and a CSV beside the document, so a bell row per
    skip would ring every morning — and a bell that rings every morning is one nobody
    reads on the morning it matters.
    """
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        filename="summary.pdf",  # RULES matches .jpg only
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "no_rule_match"
    assert [o for o in db.added if isinstance(o, UserNotification)] == []


@pytest.mark.asyncio
async def test_a_stranger_emailing_the_tag_rings_no_bell():
    """`sender_not_allowed` left `NOTIFIABLE_SKIPS` 2026-09-23: anyone who learns the +tag
    address could make it fire, for a document the customer never sent and cannot act on.
    The ledger row still exists (`#/admin/email`, the settings page) — only the bell is
    silent now."""
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        owner_emails=["accounting@hotelgroup.com"],
        people="From: stranger@elsewhere.com To: AIAGENT+a1b2c3d4@carmensoftware.com",
        rules=RULES,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "sender_not_allowed"
    assert [o for o in db.added if isinstance(o, UserNotification)] == []


@pytest.mark.asyncio
async def test_posting_stamps_submitted_at_so_the_duplicate_guard_sees_it():
    """The whole reason a re-forwarded document used to post twice.

    `is_duplicate` on the way in reads `submitted_at IS NOT NULL`; only the wizard
    ever wrote it, so this job was blind to its own postings (JV 966 + 967 for one
    SIAMPAY report, 2026-08-04).
    """
    db = _FakeDB()
    extracted = _extracted()
    extracted.id = "11111111-2222-3333-4444-555555555555"
    outcome, p = await _run(
        db,
        extracted=extracted,
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-999"},
    )
    assert outcome == "posted"
    # Stamped by this BU's own task, never by `extracted.id` (DEF-2: on the approve path
    # that id comes from the request body).
    tenant, task = p.mark_submitted.await_args.args
    assert tenant == TENANT_ID
    assert task and task != extracted.id


@pytest.mark.asyncio
async def test_rejected_jv_does_not_stamp_submitted_at():
    """Carmen declined, so nothing was posted — stamping would block the retry the reviewer
    is now able to make."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 1, "UserMessage": "Insufficient balance"},
    )
    assert outcome == "pending_review"
    p.mark_submitted.assert_not_awaited()


@pytest.mark.asyncio
async def test_already_submitted_document_never_reaches_carmen():
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(is_duplicate=True),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "duplicate_document"
    p.mark_submitted.assert_not_awaited()
    p.refund_document.assert_not_called()  # the model read it — the charge stands


# ── Gates ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_bu_with_no_mappings_gets_ai_ones_offered_and_the_document_reviewed():
    """A BU that never opened the mapping page: the AI fills the gap, a human confirms it.

    Auto-post posts what is ready to post, and a GL rule invented thirty seconds ago is the
    definition of a document that is not — so the JV waits for a person.

    **The guess is not written to the BU's config here.** It was, until 2026-09-04, and that
    is what made the check happen once per *document that arrived first* rather than once
    per payment type: the second copy of the statement found the rule already saved, carried
    no flag, and auto-posted on something nobody had read (KTC and SiamPay did exactly that,
    JV 1023 and 1026). The pairs ride on the ledger row instead — `suggested` — and the
    review screen writes them when a person presses Approve.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(mappings={}),  # nothing mapped at all
        carmen_result={"Code": 0, "InternalMessage": "JV-1000"},
        suggested=MAPPINGS,
    )
    assert outcome == "pending_review"
    row = db.added[0]
    assert row.reason_code is None  # not a failure — it is waiting on a person
    assert row.review_payload["flags"] == ["mapping_guessed"]
    # Which rules were invented, so the review screen marks those and not every field.
    assert row.review_payload["guessed"] == sorted(MAPPINGS)
    # And WHAT was invented, because the config no longer holds it: without this the
    # reviewer opens a document whose pickers are empty and the AI's work is gone.
    assert row.review_payload["suggested"] == MAPPINGS
    p.post_gljv.assert_not_awaited()
    p.refund_document.assert_not_called()


@pytest.mark.asyncio
async def test_mapping_incomplete_parks_and_keeps_the_charge_when_ai_cannot_fill_it():
    """No LLM answer, or Carmen's GL master was unreachable — with `auto_post` ON.

    This used to stop here, which threw away a reading the BU had paid for. It parks
    instead: the review screen maps in place, so the one thing that can clear this is a
    person, and the queue is where they are.

    It carries no `reason_code` any more. The `mapping_incomplete` raise was the auto-post
    half of a branch whose other half already fell through to the fork, and a gap in the GL
    mapping is now simply one of the flags that keeps a document out of auto-post — one
    path for both modes, which is what stops the two drifting on what the row says.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(mappings={}),
        carmen_result={"Code": 0},
        suggested={},  # AI produced nothing usable
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code is None
    assert "mapping_missing" in db.added[0].review_payload["flags"]
    # The point of parking: the reading survives, and it names every gap to fill — the
    # config was empty, so that is the payment type and all three fixed legs.
    assert set(db.added[0].review_payload["unmapped"]) == {"Visa", "commission", "tax", "net"}
    p.post_gljv.assert_not_awaited()
    p.refund_document.assert_not_called()  # extraction succeeded — the charge stands


@pytest.mark.asyncio
async def test_a_document_the_ai_cannot_map_parks_for_review_instead_of_failing():
    """The same dead end with review ON is not a dead end any more.

    Before 2026-08-31 this failed either way, and clearing it meant finding the mapping
    page with the document no longer in front of you. The review screen maps in place, so
    an unmappable payment type is now a question rather than an ending — and the row has
    to carry which types are unmapped, because the reviewer's screen cannot re-derive them
    from a config that keeps moving.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        auto_post=False,
        extracted=_extracted(),
        config=_config(mappings={}),
        carmen_result={"Code": 0},
        suggested={},  # AI produced nothing usable
    )

    assert outcome == "pending_review"
    row = db.added[0]
    assert row.status == "pending_review"
    assert row.reason_code is None  # not a failure — it is waiting on a person
    assert "mapping_missing" in row.review_payload["flags"]
    assert row.review_payload["unmapped"]  # names what the reviewer has to map
    p.post_gljv.assert_not_awaited()  # nothing reaches Carmen with a blank account
    p.refund_document.assert_not_called()


@pytest.mark.asyncio
async def test_a_fully_mapped_bu_never_calls_the_suggester():
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert outcome == "posted"
    p.suggest.assert_not_awaited()


@pytest.mark.asyncio
async def test_duplicate_document_parks_and_keeps_the_charge():
    """A duplicate is a decision about a document we read, not a failure to read it.

    The vision call has already been made and billed to us by the time `is_duplicate`
    is knowable, so the credit stays spent — the same answer the wizard has always
    given for the same document.

    And because it was paid for, it parks. `approve_document` re-checks `has_submitted_doc`
    and 409s, so a genuine duplicate cannot post twice; what parking recovers is the case
    where it was never a duplicate at all and the model misread a digit of the document
    number — which the reviewer can correct in the one field it lives in.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(is_duplicate=True),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "duplicate_document"
    assert db.added[0].review_payload is not None
    p.refund_document.assert_not_called()


@pytest.mark.asyncio
async def test_a_second_copy_of_something_already_in_the_queue_does_not_park():
    """The one post-extraction refusal that stays terminal even though it was charged.

    Its twin is already in the queue — editable, postable, and the same document. Parking
    this one would put two identical rows in front of the reviewer, which is the exact thing
    the `_already_pending` check was written to prevent.
    """
    db = _FakeDB()
    with patch.object(pipeline, "_already_pending", AsyncMock(return_value=True)):
        outcome, p = await _run(
            db,
            auto_post=False,  # `_already_pending` is only consulted with review on
            extracted=_extracted(),
            config=_config(),
            carmen_result={"Code": 0},
        )
    assert outcome == "failed"
    assert db.added[0].reason_code == "duplicate_document"
    assert db.added[0].review_payload is None
    p.refund_document.assert_not_called()
    # Nothing for the customer to do: the copy they can act on is already in the queue,
    # and the queue has its own bell. A `document_failed` here reads as a lost document
    # (CA-102 M-027).
    assert not [o for o in db.added if isinstance(o, UserNotification)]


@pytest.mark.asyncio
async def test_extraction_failure_is_the_one_case_that_still_refunds():
    """The refund boundary, guarded from both sides.

    Everything after a successful extraction keeps its charge, but a document the model
    never managed to read is work the customer did not receive — and OpenRouter did not
    bill us for a call that never completed. Move the refund out of the try block that
    wraps `create_task` + `extract_stateless` and this test goes red.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
        extract_side_effect=RuntimeError("openrouter unreachable"),
    )
    assert outcome == "failed"
    assert db.added[0].reason_code == "unreadable_document"
    p.refund_document.assert_awaited_once()  # exactly once — never double-refunded


# ── Carmen outcomes ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_carmen_declines_jv_parks_but_does_not_refund():
    """Carmen refuses JVs for reasons a human standing there can fix — a closed period, a
    dept code it does not know. The approve path has always left those `pending_review` for
    exactly that reason; the unattended path threw them away. Now they match."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        message_id="<msg-2@bank.co.th>",
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 1, "UserMessage": "Insufficient balance"},
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_rejected"
    # The verdict itself, not "Carmen rejected the JV" — the row is the support ticket, and
    # it is printed verbatim as the queue's Message cell rather than appended to a phrase.
    # Attribution plus what was said, once: the numeric Code is kept only for the case
    # below, where Carmen refused without a word and the code is all there is to go on.
    assert db.added[0].error_message == "Carmen: Insufficient balance"
    p.refund_document.assert_not_called()  # extraction was fine — Carmen just declined
    p.mark_token_unverified.assert_not_called()  # the credential is fine; the JV is not


@pytest.mark.asyncio
async def test_a_silent_carmen_refusal_still_names_its_code():
    """A refusal with no message is a different support conversation from one that says
    "Insufficient balance", and it is the only case where the numeric code is worth
    printing — with nothing else in the row, it is all anyone has to go on."""
    db = _FakeDB()
    _, _ = await _run(
        db,
        message_id="<msg-2b@bank.co.th>",
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 1},
    )
    assert db.added[0].error_message == "Carmen refused it, no reason given (Code 1)"


@pytest.mark.asyncio
async def test_carmen_401_is_a_credential_failure_not_a_rejection():
    """2026-08-28: three documents were filed as "Carmen rejected the JV" when the BU's
    posting token had died. Different reason, different fixer, different screen.

    It parks all the same. A dead credential fails every document of the BU, and every one
    of them was charged — parking makes them all postable the moment the token is replaced,
    instead of a day of scanning burnt.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        message_id="<msg-4@bank.co.th>",
        extracted=_extracted(),
        config=_config(),
        carmen_result=None,
        carmen_side_effect=CarmenAPIError(401, "HTTP 401: Authorization has been denied"),
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_unauthorized"
    assert "401" in db.added[0].error_message
    p.refund_document.assert_not_called()
    # Flagged where it gets fixed, not only in a ledger row nobody is watching.
    p.mark_token_unverified.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_dead_credential_found_reading_the_gl_master_says_so():
    """The 401 that arrives one Carmen call earlier than the one above.

    `_suggest_missing_mappings` reads Carmen's account and department masters, so a dead
    posting credential is discovered *there* first. It used to be caught and turned into an
    empty suggestion, which left the document parked as `mapping_missing` — sending the
    reader to the mapping page to fix a credential — while `mark_token_unverified` never
    ran and the bell said nothing. carmencloud sat like that on 2026-09-04: one row saying
    the wrong thing was the only symptom.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        message_id="<msg-5@bank.co.th>",
        extracted=_extracted(),
        config=_config(mappings={}),  # forces the suggester to run
        carmen_result={"Code": 0},
        suggest_side_effect=CarmenAPIError(401, "HTTP 401: Authorization has been denied"),
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_unauthorized"
    assert "mapping_missing" not in db.added[0].review_payload["flags"]
    p.post_gljv.assert_not_awaited()
    p.refund_document.assert_not_called()  # the model read it — the charge stands
    p.mark_token_unverified.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("conflict", "is_duplicate", "reason", "error"),
    [
        ("0994000165676", False, "tax_id_mismatch", "Tax ID 0994000165676"),
        (None, True, "duplicate_document", "Already posted to Carmen"),
    ],
)
async def test_the_documents_own_verdict_outranks_a_dead_credential(
    conflict, is_duplicate, reason, error
):
    """F-6 (2026-09-24 QA): a foreign-TIN document sent to a BU whose token had died was
    parked as `carmen_unauthorized` — the suggester's 401 pre-empted the tax-ID check, so
    the reviewer was sent to fix a credential and never told the document was not theirs.
    The document keeps its own reason; the credential is still flagged for the BU."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(is_duplicate=is_duplicate),
        config=_config(mappings={}),  # forces the suggester to run
        carmen_result={"Code": 0},
        conflict=conflict,
        suggest_side_effect=CarmenAPIError(401, "HTTP 401: Authorization has been denied"),
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == reason
    assert error in db.added[0].error_message
    p.post_gljv.assert_not_awaited()
    p.mark_token_unverified.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_the_suggester_hands_a_dead_credential_up_rather_than_swallowing_it(status):
    with patch.object(
        pipeline, "get_account_codes", AsyncMock(side_effect=CarmenAPIError(status, "no"))
    ):
        with pytest.raises(CarmenAPIError):
            await pipeline._suggest_missing_mappings(["Visa"], "KTC", "dead-token")


@pytest.mark.asyncio
async def test_the_suggester_still_swallows_an_outage():
    """The other half of that branch, and the reason it is a branch and not a re-raise.

    Carmen being down for a minute says nothing about the credential, so it must not
    unverify a token that is fine. The document parks with the gap named instead, and the
    next document of the same payment type can fill it.
    """
    with patch.object(
        pipeline, "get_account_codes", AsyncMock(side_effect=CarmenAPIError(503, "down"))
    ):
        assert await pipeline._suggest_missing_mappings(["Visa"], "KTC", "good-token") == {}


@pytest.mark.asyncio
async def test_missing_credential_is_carmen_unauthorized():
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        message_id="<msg-5@bank.co.th>",
        extracted=_extracted(),
        config=_config(),
        carmen_result=None,
        carmen_token="",
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_unauthorized"


@pytest.mark.asyncio
async def test_carmen_transport_failure_parks_with_the_double_post_caveat():
    """The one parked case that carries a risk, and it is the risk the approve path already
    takes: `_mark_submitted` never ran, so `has_submitted_doc` cannot catch a JV that landed
    just as the socket died. The caveat travels on the row, in the same words the 503 from
    `approve_document` uses, because the row is the only place the reviewer will read it."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        message_id="<msg-3@bank.co.th>",
        extracted=_extracted(),
        config=_config(),
        carmen_result=None,
        carmen_side_effect=CarmenAPIError(503, "upstream timeout"),
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_rejected"
    assert "check whether the JV posted" in db.added[0].error_message
    p.refund_document.assert_not_called()  # fate unknown — never auto-refund a maybe-posted JV


# ── Gate: the optional owner-address layer ────────────────────────────────────


@pytest.mark.asyncio
async def test_mail_from_no_registered_address_is_stopped_before_any_spend():
    """Second layer over the tag, and free. The tag still decided *whose* ledger this
    lands in — which is why the refusal is diagnosable at all rather than silent."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        owner_emails=["accounting@hotelgroup.com"],
        people="From: stranger@elsewhere.com To: AIAGENT+a1b2c3d4@carmensoftware.com",
        rules=RULES,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "sender_not_allowed"
    p.extract.assert_not_awaited()
    p.consume_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_empty_owner_list_refuses_nothing():
    """The default, and it must stay open: a gate nobody filled in that silently
    dropped real documents would be worse than no gate at all."""
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        owner_emails=[],
        people="From: stranger@elsewhere.com",
        rules=RULES,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "posted"


# ── Gate: an attachment no rule claims is never extracted ─────────────────────


@pytest.mark.asyncio
async def test_a_filename_no_rule_claims_is_never_sent_to_the_llm():
    """The whole point of the gate, and of tag-first ordering.

    Before, a non-match merely meant "no bank hint" and the attachment was extracted
    with the generic prompt — so every signature logo in a forwarded chain was its own
    LLM call. Now it stops, costs nothing, and is still diagnosable: the tag already
    named the tenant, so the miss lands in *that BU's* ledger instead of vanishing.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        filename="signature-logo.jpg",
        rules=[{"bank_code": "KTC", "filename_patterns": ["MDR"], "is_active": True}],
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "skipped"
    assert db.added[0].status == "skipped"
    assert db.added[0].reason_code == "no_rule_match"
    p.extract.assert_not_awaited()
    p.consume_document.assert_not_awaited()
    p.refund_document.assert_not_called()


@pytest.mark.asyncio
async def test_a_file_only_a_switched_off_rule_names_is_ingest_paused_not_noise():
    """Turning one bank's rule off is the per-bank form of turning the feature off: the
    BU keys those by hand, so the file is listed for them (`ingest_paused`, visible) rather
    than filed with signature logos (`no_rule_match`, hidden). Still free."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        filename="KTC-MDR-0901.jpg",
        rules=[{"bank_code": "KTC", "filename_patterns": ["MDR"], "is_active": False}],
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "ingest_paused"
    p.extract.assert_not_awaited()
    p.consume_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_sender_hit_does_not_buy_a_filename_miss_an_llm_call():
    """Mail from KTC's address carrying a file only the BBL rule names must stop."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        filename="statement.jpg",
        sender="no-reply@ktc.co.th",
        rules=[
            {
                "bank_code": "KTC",
                "bank_sender_email": "no-reply@ktc.co.th",
                "filename_patterns": ["MDR"],
                "is_active": True,
            },
            {"bank_code": "BBL", "filename_patterns": ["statement"], "is_active": True},
        ],
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "no_rule_match"
    p.extract.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_rule_never_picks_the_extraction_layout():
    """A filename substring cannot choose a bank prompt, however unambiguous the match.

    Reading a KTC invoice with the BBL layout mismaps its columns and makes it answer
    "ธนาคารกรุงเทพ", which then confirms the wrong bank to every later reader. (Not KBANK:
    its rule names its files by type, never by pattern — `imap.match_rules`.)
    """
    db = _FakeDB()
    _, p = await _run(
        db,
        filename="MDR-aug.jpg",
        rules=[{"bank_code": "BBL", "filename_patterns": ["MDR"], "is_active": True}],
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert p.extract.await_args.kwargs.get("bank_code") is None


@pytest.mark.asyncio
async def test_the_document_outranks_the_rule_that_matched_it():
    """The exact reported bug: one broad rule is the sole match for every bank's files,
    and used to label all of them itself. The issuer printed on the page wins, and the
    reviewer is told which rule over-reached.

    And now there IS a reviewer. The warning is a flag, so a document whose rule
    over-reached parks rather than auto-posting — which is what makes the sentence below
    worth writing: a mis-scoped pattern is caught before it has filed a JV against the
    wrong vendor, rather than explained afterwards to nobody.
    """
    db = _FakeDB()
    extracted = _extracted()  # bank_company_name="Krungthai Card" → KTC
    outcome, p = await _run(
        db,
        filename="anything.jpg",
        rules=[{"bank_code": "BBL", "filename_patterns": [".jpg"], "is_active": True}],
        extracted=extracted,
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert outcome == "pending_review"
    p.post_gljv.assert_not_awaited()
    assert db.added[0].bank_code == "KTC"
    # Both banks pinned: the sentence itself lives in `i18n/dict.ts` (in two languages)
    # since the pipeline stopped composing prose, but a warning naming the wrong rule —
    # or naming neither — is one the reviewer cannot act on, which is the same as no
    # warning at all.
    assert [w.code for w in extracted.warnings] == ["bankMismatch"]
    assert extracted.warnings[0].params == {"rule": "BBL", "detected": "KTC"}


@pytest.mark.asyncio
async def test_the_rule_still_names_a_bank_the_document_cannot():
    """Fallback, not dead weight: an issuer nothing can read keeps the rule's answer."""
    db = _FakeDB()
    await _run(
        db,
        filename="MDR-aug.jpg",
        rules=[{"bank_code": "KTC", "filename_patterns": ["MDR"], "is_active": True}],
        extracted=_extracted(bank_company_name=None, bank_name=None, doc_name=None),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert db.added[0].bank_code == "KTC"


@pytest.mark.asyncio
async def test_the_model_naming_its_issuer_beats_the_header_fields():
    """Tier 0 end to end: a document whose bank_name a wrong layout would dictate is
    still filed under the issuer the model says it matched."""
    db = _FakeDB()
    await _run(
        db,
        filename="report.jpg",
        rules=[
            {"bank_code": "KTC", "filename_patterns": ["report"], "is_active": True},
            {"bank_code": "GHL", "filename_patterns": ["report"], "is_active": True},
        ],
        extracted=_extracted(bank_code="GHL"),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert db.added[0].bank_code == "GHL"


@pytest.mark.asyncio
async def test_three_banks_in_one_poll_come_out_as_three_banks():
    """The reported bug, at the size it was reported: several rules, several banks, one
    mailbox run, and every document used to come back labelled with the one rule whose
    pattern was broad enough to catch them all."""
    db = _FakeDB()
    rules = [
        # The broad one. Sole match for anything the two below miss — which used to make
        # it the answer for every bank.
        {"bank_code": "SCB", "filename_patterns": [".pdf"], "is_active": True},
        {"bank_code": "KTC", "filename_patterns": ["MDR"], "is_active": True},
        {"bank_code": "BAY", "filename_patterns": ["krungsri"], "is_active": True},
    ]
    # The last column is the outcome, which the bank-labelling rule decides on its way past:
    # only a *single* matching rule is allowed to name a bank, so only a single rule can
    # disagree with the document and raise the over-reach warning — and that warning is a
    # flag, which keeps the document out of auto-post.
    mail = [
        ("scb-july.pdf", "ธนาคารไทยพาณิชย์ จำกัด (มหาชน)", "SCB", "posted"),
        # Two rules claim these, so neither is the answer and nothing is assumed.
        ("MDR-july.pdf", "บริษัท บัตรกรุงไทย จำกัด (มหาชน)", "KTC", "posted"),
        ("krungsri-july.pdf", "ธนาคารกรุงศรีอยุธยา จำกัด (มหาชน)", "BAY", "posted"),
        # Renamed by an employee before forwarding: only the .pdf rule claims it, and the
        # issuer is nobody that rule names. It is filed as PAYPAL and held for a human,
        # because a rule that over-reached is exactly how a JV lands on the wrong vendor.
        ("scan0012.pdf", "PayPal Thailand Limited", "PAYPAL", "pending_review"),
    ]
    for i, (filename, issuer, _, expected_outcome) in enumerate(mail):
        outcome, _ = await _run(
            db,
            filename=filename,
            message_id=f"<msg-{i}@bank.co.th>",
            rules=rules,
            extracted=_extracted(bank_company_name=issuer, bank_name=None, doc_no=f"INV-{i}"),
            config=_config(),
            carmen_result={"Code": 0, "InternalMessage": f"JV-{i}"},
        )
        assert outcome == expected_outcome, filename

    ledger = [r for r in db.added if hasattr(r, "attachment")]
    assert [(r.attachment, r.bank_code) for r in ledger] == [
        (filename, expected) for filename, _, expected, _ in mail
    ]


# ── The second factor: the tax ID verifies, it no longer routes ───────────────


@pytest.mark.asyncio
async def test_a_document_whose_tax_id_belongs_to_another_bu_is_parked():
    """The envelope said who owns the mail; the document says someone else.

    Two signals that disagree stop the post rather than picking a winner — money in the
    wrong company's ledger is the one outcome unattended posting cannot recover from.

    "Stop the post", not "destroy the reading": a machine cannot tell which signal is right,
    which is the definition of a question for a human. The name of this test was always
    `_is_parked`; it now is.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
        conflict="0994000165676",
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "tax_id_mismatch"
    p.post_gljv.assert_not_awaited()  # the point of the gate: nothing reached Carmen
    p.refund_document.assert_not_called()  # extraction succeeded — the charge stands


@pytest.mark.asyncio
async def test_a_tax_mismatched_document_still_carries_its_gl_suggestion():
    """The reading was paid for and the AI still ran the mapping step — parking on a
    tax mismatch must not throw away a suggestion the reviewer would otherwise get for
    free. Used to: `_Skip("tax_id_mismatch", ...)` raised before the mapping block ever
    ran, so `review_payload["suggested"]` came back `{}` and every picker on the review
    screen started blank."""
    db = _FakeDB()
    outcome, _ = await _run(
        db,
        extracted=_extracted(
            details=[
                ExtractedDetailRow(
                    transaction="Mastercard",
                    pay_amt="500.00",
                    commis_amt="15.00",
                    tax_amt="1.05",
                    total="483.95",
                )
            ]
        ),
        config=_config(),
        carmen_result={"Code": 0},
        conflict="0994000165676",
        suggested={"Mastercard": {"dept": "GEN", "acc": "1130M"}},
    )
    assert outcome == "pending_review"
    payload = db.added[0].review_payload
    assert payload["suggested"] == {"Mastercard": {"dept": "GEN", "acc": "1130M"}}
    assert payload["guessed"] == ["Mastercard"]


@pytest.mark.asyncio
async def test_a_resent_copy_of_a_tax_mismatched_document_does_not_queue_twice():
    """The dedupe guard is consulted before the tax-ID check, so it covers a document that
    parked *with a reason* too.

    It used to sit after it: a bank re-sending a statement whose tax ID had already parked
    one row raised `tax_id_mismatch` a second time and put two identical rows in front of
    the same reviewer — the exact thing `_already_pending` was written to prevent.
    """
    db = _FakeDB()
    with patch.object(pipeline, "_already_pending", AsyncMock(return_value=True)):
        outcome, p = await _run(
            db,
            extracted=_extracted(),
            config=_config(),
            carmen_result={"Code": 0},
            conflict="0994000165676",
        )
    assert outcome == "failed"
    assert db.added[0].reason_code == "duplicate_document"
    assert db.added[0].review_payload is None  # its twin already holds the reading
    p.post_gljv.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_near_duplicate_of_a_posted_document_parks_instead_of_posting():
    """F-7 (2026-09-25 QA): a KBank receipt was posted once as `041125E00023869767` — the
    printed `041125E00023869` plus a misread `767`. Both duplicate checks compare doc_no
    exactly, so a correct reading of the same receipt would have posted a second JV. It
    now parks — not refused: nothing proves they are the same statement — with the other
    number named, and it never auto-posts."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0},
        possibly_posted="041125E00023869767",
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "duplicate_document"
    assert "041125E00023869767" in db.added[0].error_message
    p.post_gljv.assert_not_awaited()
    p.refund_document.assert_not_called()  # the reading was made; the charge stands


@pytest.mark.parametrize(
    ("doc_no", "posted", "expected"),
    [
        # the F-7 misread, both ways round
        ("041125E00023869", ["041125E00023869767"], "041125E00023869767"),
        ("041125E00023869767", ["041125E00023869"], "041125E00023869"),
        # sequential numbers on one day are ordinary, not duplicates
        ("269110800001", ["269110800003", "269110800004"], None),
        # exact equality is the other guard's job
        ("269110800001", ["269110800001"], None),
        # too short for "contains" to mean anything
        ("1234", ["0412345678901"], None),
        ("0412345678901", ["1234"], None),
        ("041125E00023869", [], None),
    ],
)
def test_which_numbers_count_as_overlapping(doc_no, posted, expected):
    assert ledger._overlapping_doc_no(doc_no, posted) == expected


@pytest.mark.asyncio
async def test_a_document_printing_no_matching_tax_id_still_posts():
    """Positive evidence only. Some fee invoices never print the buyer's TIN, and
    parking those would break legitimate documents to catch nothing."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(tax_ids=[]),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert outcome == "posted"
    p.foreign_tax_id.assert_awaited_once()


# ── Dedupe: one atomic claim, before anything is opened or extracted ──────────


@pytest.mark.asyncio
async def test_an_attachment_already_handled_is_never_extracted_again():
    """A redelivered mail must not cost an LLM call.

    With the tenant known up front the claim can use `uq_email_documents_message`
    directly — the pre-extraction full-table scan it replaces existed only because the
    tenant was not.
    """
    db = _FakeDB(fail_commit_on_call=1)
    outcome, p = await _run(db, extracted=_extracted(), config=_config(), carmen_result={"Code": 0})
    assert outcome == "skipped"
    p.extract.assert_not_awaited()
    p.consume_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_claim_dedupes_on_integrity_error_second_attempt():
    db = _FakeDB(fail_commit_on_call=2)
    first = await ledger._claim(db, TENANT_ID, "<msg-4@bank.co.th>", "statement.jpg")
    assert first is not None
    second = await ledger._claim(db, TENANT_ID, "<msg-4@bank.co.th>", "statement.jpg")
    assert second is None
    db.rollback.assert_awaited_once()


# ── Routing: the envelope names the owner, before any money is spent ──────────

ADDRESS = "AIAGENT@carmensoftware.com"
TAGGED = "Delivered-To: AIAGENT+a1b2c3d4@carmensoftware.com"
TAG = "a1b2c3d4"


def _settings_row(**overrides):
    defaults = dict(
        tenant_id=uuid4(),
        rules=[],
        tax_ids=[],
        owner_emails=[],
        ingest_tag="a1b2c3d4",
        enabled=True,
        # Explicit: a MagicMock attribute is truthy by default, which would silently arm
        # the arrived-before-switch-on filter in every routing test.
        enabled_at=None,
        # Same trap, opposite direction: left as a MagicMock this is truthy, which happens
        # to be the auto-post path these tests predate and assert. Pinned so it stays true
        # on purpose rather than by accident.
        auto_post=True,
    )
    defaults.update(overrides)
    return MagicMock(**defaults)


async def _route(
    *,
    resolved,
    entitled=True,
    recipients=(TAGGED,),
    attachments=None,
    sender="no-reply@ktc.co.th",
    subject="statement",
    record=None,
    body="",
    confirmed=None,
    auto_confirm=True,
    exhausted=None,
    process=None,
    resolve=None,
    rejected=(),
    db=None,
    arrived_at=None,
    pending=0,
):
    """Runs `_process_message` — up to (and not into) the per-attachment half.

    `pending` is the BU's review backlog. Patched by default because the cap is consulted
    on every message now, under both settings — a `db.scalar` left to a mock returns
    something that cannot be compared to a number.
    """
    if db is None:
        db = AsyncMock()
        db.get = AsyncMock(return_value=MagicMock())  # tenant row exists
    process = process or AsyncMock(return_value="posted")
    resolve = resolve or AsyncMock(return_value=resolved)
    extract = AsyncMock(return_value=_extracted())
    follow = AsyncMock(return_value=auto_confirm)
    with (
        patch.object(ingest.settings, "email_ingest_address", ADDRESS),
        _patch_sessions(_session_factory(db)),
        patch.object(ingest.es, "resolve_by_tag", resolve),
        patch.object(ingest.es, "is_entitled", AsyncMock(return_value=entitled)),
        patch.object(ingest.credential, "rule_passwords", MagicMock(return_value=["pw"])),
        patch.object(
            ingest.credential, "posting_target", AsyncMock(return_value=("tok", "https://h"))
        ),
        patch.object(ingest.es, "record_gmail_code", record or AsyncMock()),
        patch.object(ingest.es, "record_gmail_confirmed", confirmed or AsyncMock()),
        patch.object(ingest, "auto_confirm_forwarding", follow),
        patch.object(pipeline.ocr_service, "extract_stateless", extract),
        patch.object(ingest, "_pending_count", AsyncMock(return_value=pending)),
        patch.object(ingest, "_process_attachment", process),
    ):
        outcomes = await ingest._process_message(
            {
                "message_id": "<msg-route@bank.co.th>",
                "subject": subject,
                "from": sender,
                "people": sender,
                "recipients": list(recipients),
                "arrived_at": arrived_at,
                "attachments": (
                    [("statement.jpg", b"fake")] if attachments is None else list(attachments)
                ),
                "rejected": list(rejected),
                "body": body,
            },
            exhausted,
        )
    return outcomes, extract, process


@pytest.mark.asyncio
async def test_the_tag_on_the_envelope_picks_the_bu():
    row = _settings_row()
    outcomes, _, process = await _route(resolved=row)
    assert outcomes == ["posted"]
    assert process.await_args.kwargs["tenant_id"] == str(row.tenant_id)
    # This BU's own passwords, not every customer's — the tag named the owner before
    # the file was opened, so there is nothing left to pool across tenants.
    assert process.await_args.kwargs["passwords"] == ["pw"]


@pytest.mark.asyncio
async def test_an_unknown_tag_costs_nothing():
    """The assertion the whole change exists for."""
    outcomes, extract, process = await _route(resolved=None)
    assert outcomes == ["unrouted"]
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_mail_to_the_bare_address_costs_nothing():
    """Refused outright. Nobody is ever shown an untagged address, so accepting it
    would only keep the pay-then-ask-who path permanently open."""
    outcomes, extract, process = await _route(
        resolved=_settings_row(), recipients=("Delivered-To: AIAGENT@carmensoftware.com",)
    )
    assert outcomes == ["unrouted"]
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_message_with_no_attachment_never_reaches_the_database():
    outcomes, extract, process = await _route(resolved=_settings_row(), attachments=[])
    assert outcomes == ["skipped"]
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_lapsed_package_stops_the_message_before_any_extraction():
    """Settings are not rewritten when a subscription ends, so `enabled` stays true.

    The gate has to be here as well as on the toggle, or a customer keeps ingesting
    after their package lapses. `retry_later`, not `skipped`: renewing is a thing they
    can do, and the mail that arrived meanwhile should still be there when they do.
    """
    exhausted: set[str] = set()
    outcomes, extract, process = await _route(
        resolved=_settings_row(), entitled=False, exhausted=exhausted
    )
    assert outcomes == ["retry_later"]
    assert exhausted == {TAG}
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_switched_off_bu_keeps_its_mail_instead_of_losing_it():
    """The toggle is a pause, not a verdict on the mail.

    `fetch_pending` flags the whole batch before anyone knows who it belongs to, so
    anything short of handing it back means a BU that switches the feature off for a
    week has that week's statements destroyed — with no ledger row, no notification and
    nothing to re-run.
    """
    exhausted: set[str] = set()
    outcomes, extract, process = await _route(
        resolved=_settings_row(enabled=False), exhausted=exhausted
    )
    assert outcomes == ["retry_later"]
    assert exhausted == {TAG}  # the rest of this BU's mail in the batch, without a SELECT
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unknown_tag_is_still_dropped_not_held():
    """Nobody to hold it for. Distinguishing this from a paused BU is the whole reason
    `resolve_by_tag` stopped filtering on `enabled`."""
    outcomes, _, _ = await _route(resolved=None)
    assert outcomes == ["unrouted"]


@pytest.mark.asyncio
async def test_mail_from_the_off_period_is_skipped_not_replayed_on_switch_on():
    """Held mail replaying is right for a lapsed package and wrong for the toggle.

    Switching the feature off means the customer is keying those statements into Carmen
    by hand — and a manual Carmen entry writes no `credit_cards` row, so `is_duplicate`
    cannot see it. Replaying the backlog therefore posted every one of them a second time.
    The row still gets written: they need the list of what they owe Carmen, or this would
    trade duplicate posts for silent loss.
    """
    db = _RoutingDB()
    switched_on = datetime.now(UTC)
    outcomes, extract, process = await _route(
        resolved=_settings_row(enabled_at=switched_on),
        arrived_at=(switched_on - timedelta(days=2)).timestamp(),
        db=db,
    )
    assert outcomes == ["skipped"]
    assert db.added[0].reason_code == "ingest_paused"
    assert db.added[0].status == "skipped"
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_mail_that_arrived_after_the_switch_on_still_posts():
    """The other half: the filter is a date comparison, not a second off switch."""
    switched_on = datetime.now(UTC)
    outcomes, _, process = await _route(
        resolved=_settings_row(enabled_at=switched_on),
        arrived_at=(switched_on + timedelta(minutes=5)).timestamp(),
    )
    assert outcomes == ["posted"]
    process.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_unreadable_internaldate_processes_the_mail_rather_than_dropping_it():
    """Fail open. A duplicate draft in Carmen is something a human deletes; a document
    dropped because one IMAP server answered in an unexpected shape is gone."""
    outcomes, _, process = await _route(
        resolved=_settings_row(enabled_at=datetime.now(UTC)), arrived_at=None
    )
    assert outcomes == ["posted"]
    process.assert_awaited_once()


@pytest.mark.asyncio
async def test_every_attachment_of_one_message_gets_its_own_outcome():
    outcomes, _, process = await _route(
        resolved=_settings_row(), attachments=[("a.jpg", b"x"), ("b.jpg", b"y")]
    )
    assert outcomes == ["posted", "posted"]
    assert process.await_count == 2


# ── An attachment we cannot read is not the same as no attachment ─────────────


class _RoutingDB(_FakeDB):
    """`_FakeDB` that also answers the tenant lookup `_process_message` makes."""

    async def get(self, model, ident):
        from app.models.identity import Tenant

        return MagicMock() if model is Tenant else await super().get(model, ident)


@pytest.mark.asyncio
async def test_an_unsupported_attachment_leaves_a_row_instead_of_vanishing():
    """The customer forwards an `.xlsx` and it is gone: mail marked `\\Seen`, dropped on
    the attachment check before the tag was even resolved, no ledger row, no
    notification, nothing for `#/admin/email` to show when they ask on Thursday where
    Tuesday's document went. This is the case the ledger table was created for."""
    db = _RoutingDB()
    outcomes, extract, process = await _route(
        resolved=_settings_row(), attachments=[], rejected=["commission.xlsx"], db=db
    )
    assert outcomes == ["skipped"]
    ledger = db.added[0]
    assert ledger.status == "skipped"
    assert ledger.reason_code == "unsupported_attachment"
    assert ledger.attachment == "commission.xlsx"
    # Free: this is far ahead of consume_document, so there is nothing to refund either.
    extract.assert_not_awaited()
    process.assert_not_awaited()
    # And they are told, because only they can fix it — `NOTIFIABLE_SKIPS`.
    notifications = [o for o in db.added if isinstance(o, UserNotification)]
    assert [n.type for n in notifications] == ["document_blocked"]
    assert notifications[0].payload["reason_code"] == "unsupported_attachment"
    # Collapsed shape: a running count and the key `notify_collapsed` folds future
    # `unsupported_attachment` rows into, not a per-document id — see
    # `test_notify_collapsed_*` in test_notifications.py for the folding itself.
    assert notifications[0].payload["count"] == 1
    assert notifications[0].payload["key"] == "unsupported_attachment"
    assert "document_id" not in notifications[0].payload


@pytest.mark.asyncio
async def test_a_message_naming_no_file_at_all_still_writes_nothing():
    """A bank's "your statement is ready" notice. A ledger row for every one of those
    buries the rows that mean something."""
    db = _RoutingDB()
    outcomes, _, _ = await _route(resolved=_settings_row(), attachments=[], db=db)
    assert outcomes == ["skipped"]
    assert db.added == []


@pytest.mark.asyncio
async def test_two_attachments_with_the_same_name_are_both_processed():
    """`_claim` dedupes on (tenant, message, attachment), so the second `report.pdf` used
    to violate the unique index and be filed "already handled" without being looked at.

    Not hypothetical: `_unzip` strips directories, so a bank's `2026/01/report.pdf` and
    `2026/02/report.pdf` arrive as two identical names in one message.
    """
    outcomes, _, process = await _route(
        resolved=_settings_row(), attachments=[("report.pdf", b"x"), ("report.pdf", b"y")]
    )
    assert outcomes == ["posted", "posted"]
    assert [c.kwargs["filename"] for c in process.await_args_list] == [
        "report.pdf",
        "report (2).pdf",
    ]
    # The blobs stay with their own names.
    assert [c.kwargs["blob"] for c in process.await_args_list] == [b"x", b"y"]


def test_the_disambiguating_suffix_goes_before_the_extension():
    """`validate_magic_bytes()` and `match_rules()` both read the extension, so a
    `report.pdf~2` form would fail the magic-byte gate on a perfectly good PDF."""
    assert ingest.unique_names(["a.pdf", "a.pdf", "a.pdf", "b.pdf"]) == [
        "a.pdf",
        "a (2).pdf",
        "a (3).pdf",
        "b.pdf",
    ]
    assert ingest.unique_names(["noext", "noext"]) == ["noext", "noext (2)"]


def test_disambiguation_never_lands_on_a_name_the_message_already_uses():
    """Otherwise the third file collides with the literal `a (2).pdf` and is dropped —
    exactly the failure this function exists to prevent."""
    assert ingest.unique_names(["a.pdf", "a (2).pdf", "a.pdf"]) == [
        "a.pdf",
        "a (2).pdf",
        "a (3).pdf",
    ]


# ── Gmail's forwarding confirmation ───────────────────────────────────────────

_CONFIRM = "forwarding-noreply@google.com"
_CONFIRM_SUBJECT = "(#123456789) Gmail Forwarding Confirmation - Receive Mail from x@y.com"


@pytest.mark.asyncio
async def test_the_gmail_confirmation_code_is_stored_against_the_tag():
    """The mail carries no attachment, so it has to be caught before that check —
    otherwise the code the customer is waiting for is dropped on the first line."""
    record = AsyncMock()
    outcomes, extract, process = await _route(
        resolved=_settings_row(),
        sender=_CONFIRM,
        subject=_CONFIRM_SUBJECT,
        attachments=[],
        record=record,
    )
    assert outcomes == ["skipped"]
    assert record.await_args.args[1:] == ("a1b2c3d4", "123456789")
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_confirmation_with_no_usable_tag_is_dropped_quietly():
    """Not `unrouted`: that counter alerts at five per poll and exists to catch real
    documents going nowhere. An unattributable code is noise, and drowning the alert
    is worse than losing the code."""
    record = AsyncMock()
    outcomes, _, _ = await _route(
        resolved=None,
        sender=_CONFIRM,
        subject=_CONFIRM_SUBJECT,
        recipients=("Delivered-To: AIAGENT@carmensoftware.com",),
        attachments=[],
        record=record,
    )
    assert outcomes == ["skipped"]
    record.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_bank_document_is_not_diverted_by_a_hash_number_in_its_subject():
    """`(#123456789)` is an unremarkable thing for a bank to write. Only the sender
    decides, or a real invoice would be filed as a confirmation code and never posted."""
    record = AsyncMock()
    outcomes, _, process = await _route(
        resolved=_settings_row(), subject="Invoice (#123456789)", record=record
    )
    assert outcomes == ["posted"]
    record.assert_not_awaited()
    process.assert_awaited_once()


# ── Following the confirmation link ───────────────────────────────────────────

# The real thing, captured from the dev mailbox on 2026-08-07 (Thai personal Gmail,
# tokens shortened). Fabricating this fixture would have hidden the two findings it
# carries: there is **no confirmation code anywhere in it**, and the cancel link sits
# right beside the confirm link differing by a single letter.
_REAL_THAI_CONFIRM_SUBJECT = "(การยืนยันการส่งต่อของ Gmail - รับอีเมลจาก mazato0987@gmail.com"
_REAL_THAI_CONFIRM_BODY = """\
mazato0987@gmail.com ได้ส่งคำขอส่งต่อข้อความไปยังอีเมลของคุณโดยอัตโนมัติ
AIAGENT+a1b2c3d4@carmensoftware.com

โปรดคลิกลิงก์ด้านล่างเพื่อยืนยันคำขอ

https://mail-settings.google.com/mail/vf-%5BANGjdJ92YC0FaZBtOi3lREO9aOQIU%5D-6jLNz8HY

หากคุณคลิกลิงก์โดยไม่ตั้งใจ ให้คลิกลิงก์นี้เพื่อยกเลิกการยืนยัน
https://mail-settings.google.com/mail/uf-%5BANGjdJ_S1ta2CcNxmFpjPTUjZiDr%5D-6jLNz8HY

ไปที่ http://support.google.com/mail/bin/answer.py?answer=184973
"""


def test_the_confirm_link_is_picked_and_the_cancel_link_is_not():
    """The one mistake in this feature that silently undoes the customer's setup.
    `vf-` confirms, `uf-` cancels, and they sit four lines apart in the same mail."""
    link = ingest.gmail_confirm_link(_REAL_THAI_CONFIRM_BODY)
    assert link is not None
    assert "/mail/vf-" in link
    assert "/mail/uf-" not in link


def test_a_real_confirmation_mail_carries_no_code_at_all():
    """Pins the finding the whole change rests on: the code-based flow has nothing to
    show a customer, so the link is not a convenience, it is the only mechanism."""
    assert ingest.gmail_confirm_code(_CONFIRM, _REAL_THAI_CONFIRM_SUBJECT) is None
    assert ingest.gmail_confirm_link(_REAL_THAI_CONFIRM_BODY) is not None


@pytest.mark.asyncio
async def test_a_link_off_google_is_never_followed():
    """The allowlist is checked before the request, not after: a body that reached us
    from anywhere must not turn the poll into a fetcher of arbitrary URLs."""
    assert await ingest.auto_confirm_forwarding("https://evil.example.com/mail/vf-abc") is False


@pytest.mark.asyncio
async def test_following_the_link_marks_the_bu_confirmed():
    confirmed = AsyncMock()
    outcomes, extract, process = await _route(
        resolved=_settings_row(),
        sender=_CONFIRM,
        subject=_REAL_THAI_CONFIRM_SUBJECT,
        body=_REAL_THAI_CONFIRM_BODY,
        attachments=[],
        confirmed=confirmed,
    )
    assert outcomes == ["skipped"]
    assert confirmed.await_args.args[1] == "a1b2c3d4"
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_confirmation_is_not_recorded_and_does_not_break_the_poll():
    """Google refusing the link leaves the BU unconfirmed — the screen has to keep
    saying so — but the poll carrying real invoices still finishes normally."""
    confirmed = AsyncMock()
    outcomes, _, _ = await _route(
        resolved=_settings_row(),
        sender=_CONFIRM,
        subject=_REAL_THAI_CONFIRM_SUBJECT,
        body=_REAL_THAI_CONFIRM_BODY,
        attachments=[],
        confirmed=confirmed,
        auto_confirm=False,
    )
    assert outcomes == ["skipped"]
    confirmed.assert_not_awaited()


# ── run_ingest ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_ingest_summarises_every_message_and_records_the_job_run():
    """`job_runs` is what puts this job on #/admin/jobs at all — until now it returned
    a dict to its caller and wrote nothing, so a job that spends money on every poll
    was absent from the one page that answers "is the machine running?"."""
    messages = [
        {"uid": "1", "message_id": "<a>", "subject": "s", "from": "f", "recipients": []},
        {"uid": "2", "message_id": "<b>", "subject": "s", "from": "f", "recipients": []},
    ]
    record = AsyncMock()
    process = AsyncMock(side_effect=[["posted"], ["unrouted"]])
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest, "fetch_pending", lambda limit: (messages, 0)),
        patch.object(ingest, "_process_message", process),
        patch.object(ingest, "mark_done", MagicMock()),
        patch.object(ingest, "_record_run", record),
    ):
        summary = await ingest.run_ingest(limit=5)

    assert summary == {
        "messages": 2,
        "posted": 1,
        "pending_review": 0,
        "failed": 0,
        "skipped": 0,
        "unrouted": 1,
        "retry_later": 0,
        "beyond_window": 0,
    }
    record.assert_awaited_once()
    assert record.await_args.args[1] == summary


@pytest.mark.asyncio
async def test_a_poll_full_of_unroutable_mail_raises_one_alert():
    """The counter CARMEN_INTEGRATION.md §2.5 promises we watch. Nobody owns unrouted
    mail, so there is no tenant to notify — the alert is ours."""
    alert = AsyncMock()
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest.anomaly_service, "open_alert_if_absent", alert),
    ):
        await ingest._record_run(
            datetime.now(UTC), {"posted": 0, "unrouted": ingest.UNROUTED_ALERT_THRESHOLD}
        )
    assert alert.await_args.kwargs["metric"] == "email_ingest_unrouted"
    assert alert.await_args.kwargs["tenant_id"] == "system"


@pytest.mark.asyncio
async def test_a_quiet_poll_raises_no_alert():
    alert = AsyncMock()
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest.anomaly_service, "open_alert_if_absent", alert),
    ):
        await ingest._record_run(datetime.now(UTC), {"posted": 3, "unrouted": 0})
    alert.assert_not_awaited()


# ── The LLM cost is attributed, not parked ────────────────────────────────────


@pytest.mark.asyncio
async def test_the_extraction_runs_with_a_tenant_and_a_task_already_set():
    """`llm_usage_logs.tenant_id` is NOT NULL.

    The tax-ID design extracted before it knew whose document it was, so the cost had
    to be parked in a ContextVar buffer and flushed later — and was lost on every one
    of the five exits that never reached the flush. Routing on the envelope removes the
    problem instead of working around it, so that buffer is gone.
    """
    from app.context import current_tenant_id

    seen = {}

    async def _extract(**kwargs):
        seen["tenant"] = current_tenant_id.get()
        seen["task_id"] = kwargs["task_id"]
        return _extracted()

    outcome, _ = await _run(
        _FakeDB(),
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
        extract_side_effect=_extract,
    )
    assert outcome == "posted"
    assert seen["tenant"] == TENANT_ID
    assert seen["task_id"]  # the usage row can carry a task, not just a tenant


@pytest.mark.asyncio
async def test_log_llm_usage_writes_the_row_with_the_tenant_in_context():
    from app.context import current_tenant_id
    from app.services.shared import llm_usage_logger as lu

    db = _FakeDB()
    tctx = current_tenant_id.set(TENANT_ID)
    try:
        with (
            patch.object(lu, "async_session", _session_factory(db)),
            # log_llm_usage also prices the call via pricing_cache_service.get_pricing,
            # which has its own un-mocked async_session — not what this test is about.
            patch.object(lu, "get_pricing", AsyncMock(return_value=None)),
        ):
            await lu.log_llm_usage("m", 10, 5, 15, module_id="credit_card_ocr")
    finally:
        current_tenant_id.reset(tctx)
    assert len(db.added) == 1
    assert str(db.added[0].tenant_id) == TENANT_ID


# ── Opening the file, before anything is charged ──────────────────────────────


@pytest.mark.asyncio
async def test_a_disguised_file_is_refused_before_the_llm_sees_it():
    """`ensure_pdf_openable` is a no-op for non-PDFs, so a .jpg that is really a text
    file used to reach the vision model and be paid for."""
    with pytest.raises(pipeline._Skip) as exc:
        await pipeline._open_or_fail(b"not an image at all", "statement.jpg", [])
    assert exc.value.reason_code == "unreadable_document"


@pytest.mark.asyncio
async def test_a_real_jpeg_passes_the_magic_byte_gate():
    assert await pipeline._open_or_fail(b"\xff\xd8\xff" + bytes(20), "statement.jpg", []) is None


# ── Attachments: a cap, and forward-as-attachment ─────────────────────────────


def _mime(parts):
    """A multipart/mixed message carrying (filename, payload) attachment parts."""
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart

    outer = MIMEMultipart()
    for filename, payload in parts:
        part = MIMEApplication(payload, _subtype="octet-stream")
        part.add_header("Content-Disposition", "attachment", filename=filename)
        outer.attach(part)
    return outer


def _accepted(msg) -> list[str]:
    """The filenames `_attachments` kept as documents. It returns
    `(accepted, rejected, sidecars)` — see the unsupported-attachment and sidecar tests
    below for the other two."""
    return [f for f, _ in imap._attachments(msg)[0]]


def test_attachments_are_capped_per_message():
    """`imap_batch_size` caps messages per poll, not attachments per message — and a
    forwarded chain's signature logos are each their own MIME part."""
    msg = _mime([(f"logo{i}.png", b"x") for i in range(imap.MAX_ATTACHMENTS_PER_MESSAGE + 5)])
    assert len(_accepted(msg)) == imap.MAX_ATTACHMENTS_PER_MESSAGE


def test_files_with_an_unsupported_extension_are_ignored():
    msg = _mime([("notes.txt", b"x"), ("report.pdf", b"%PDF-1.4")])
    assert _accepted(msg) == ["report.pdf"]


def test_a_forward_as_attachment_still_yields_the_inner_pdf():
    """Load-bearing for manual forwarding: many clients forward the original mail as a
    message/rfc822 part rather than re-attaching its files."""
    from email.mime.message import MIMEMessage

    inner = _mime([("MDR-aug.pdf", b"%PDF-1.4 inner")])
    inner["Subject"] = "Your commission report"
    outer = _mime([])
    outer.attach(MIMEMessage(inner))

    found, _, _ = imap._attachments(outer)
    assert [f for f, _ in found] == ["MDR-aug.pdf"]
    assert found[0][1] == b"%PDF-1.4 inner"


# ── Zip: the shape banks actually deliver ─────────────────────────────────────


def _zip(entries, **kwargs):
    """A zip archive in memory. `entries` is [(name, payload)]."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", **kwargs) as z:
        for name, payload in entries:
            z.writestr(name, payload)
    return buf.getvalue()


def test_a_bank_zip_is_expanded_into_the_documents_inside_it():
    """Measured against a real delivery: one `.zip` holding the e-tax invoice PDF, a
    summary PDF and a CSV. The inner document names are what the BU's `filename_patterns`
    see, so the customer decides which of them is worth a credit — same as a direct
    attachment. Before this, the whole mail counted as "no attachment" and vanished
    with no ledger row at all. The CSV is neither of the two documents — see the sidecar
    test below for where it actually goes."""
    blob = _zip(
        [
            ("E-TAX_INVOICE_CARD_451005282039001.PDF", b"%PDF-1.4 invoice"),
            ("TAX_SUMMARY_BY_TAX_ID_CSV_0835553001610.csv", b"\xef\xbb\xbfM,1"),
            ("KB1P554V2_SUM_451005282039001.pdf", b"%PDF-1.4 summary"),
        ]
    )
    found, _, _ = imap._attachments(_mime([("451005282039001_Card_20260721.zip", blob)]))
    assert [f for f, _ in found] == [
        "E-TAX_INVOICE_CARD_451005282039001.PDF",
        "KB1P554V2_SUM_451005282039001.pdf",
    ]
    assert found[0][1] == b"%PDF-1.4 invoice"


def test_a_csv_inside_the_zip_is_a_sidecar_not_a_document():
    """The CSV from the real delivery above: never a document, never ledgered, never
    counted against the attachment cap — `email_automation/ingest.py` is the only reader,
    via `kbank_tax_summary.parse`."""
    blob = _zip(
        [
            ("E-TAX_INVOICE_CARD_451005282039001.PDF", b"%PDF-1.4 invoice"),
            ("TAX_SUMMARY_BY_TAX_ID_CSV_0835553001610.csv", b"\xef\xbb\xbfM,1"),
            ("KB1P554V2_SUM_451005282039001.pdf", b"%PDF-1.4 summary"),
        ]
    )
    found, rejected, sidecars = imap._attachments(
        _mime([("451005282039001_Card_20260721.zip", blob)])
    )
    assert [f for f, _ in sidecars] == ["TAX_SUMMARY_BY_TAX_ID_CSV_0835553001610.csv"]
    assert sidecars[0][1] == b"\xef\xbb\xbfM,1"
    assert "TAX_SUMMARY_BY_TAX_ID_CSV_0835553001610.csv" not in [f for f, _ in found]
    assert rejected == []  # a sidecar is not an unsupported file either


def test_a_bare_csv_attachment_is_also_a_sidecar():
    found, rejected, sidecars = imap._attachments(_mime([("summary.csv", b"a,b\n1,2")]))
    assert found == [] and rejected == []
    assert [f for f, _ in sidecars] == ["summary.csv"]


def test_sidecars_never_count_against_the_document_cap():
    """A zip with more documents than room, plus a CSV — the CSV must still come
    through: it has its own room budget, entirely separate from `room`."""
    entries = [(f"doc{i}.pdf", b"%PDF-1.4") for i in range(imap.MAX_ATTACHMENTS_PER_MESSAGE + 5)]
    entries.append(("data.csv", b"a,b\n1,2"))
    blob = _zip(entries)
    found, _, sidecars = imap._attachments(_mime([("mail.zip", blob)]))
    assert len(found) == imap.MAX_ATTACHMENTS_PER_MESSAGE
    assert [f for f, _ in sidecars] == ["data.csv"]


def test_zip_entries_keep_only_their_filename():
    """The rules match a filename, not a path — and a zip entry carries the path it was
    archived under."""
    blob = _zip([("2026/07/statement.pdf", b"%PDF-1.4")])
    assert _accepted(_mime([("mail.zip", blob)])) == ["statement.pdf"]


def test_an_oversized_member_is_skipped_before_it_is_read():
    """The zip-bomb guard: the declared size is checked before `read()` inflates it, and
    against the same ceiling the mail itself is held to."""
    big = b"%PDF-1.4" + b"\0" * (ingest.settings.max_file_size_mb * 1024 * 1024 + 1)
    blob = _zip([("huge.pdf", big), ("small.pdf", b"%PDF-1.4 ok")])
    assert _accepted(_mime([("mail.zip", blob)])) == ["small.pdf"]


def test_zip_contents_count_against_the_attachment_cap():
    blob = _zip([(f"doc{i}.pdf", b"%PDF-1.4") for i in range(imap.MAX_ATTACHMENTS_PER_MESSAGE + 5)])
    assert len(_accepted(_mime([("mail.zip", blob)]))) == imap.MAX_ATTACHMENTS_PER_MESSAGE


def test_a_zip_we_cannot_open_is_logged_not_raised():
    """A poll carrying real invoices must not die on one corrupt archive — but it is
    reported under the archive's own name, or the customer who forwarded it gets no
    answer at all."""
    accepted, rejected, _ = imap._attachments(_mime([("broken.zip", b"PK\x03\x04 not really")]))
    assert accepted == []
    assert rejected == ["broken.zip"]


def test_an_unreadable_member_is_skipped_and_the_rest_still_arrive(monkeypatch):
    """`RuntimeError` is what `zipfile` raises for an encrypted member, and no tenant is
    resolved this early, so the BU's configured passwords are not available to try. One
    bad member must not cost the other documents in the same archive."""
    import zipfile

    blob = _zip([("locked.pdf", b"%PDF-1.4 a"), ("open.pdf", b"%PDF-1.4 b")])
    real_read = zipfile.ZipFile.read

    def refuse(self, member, pwd=None):
        name = member if isinstance(member, str) else member.filename
        if name == "locked.pdf":
            raise RuntimeError("File locked.pdf is encrypted, password required")
        return real_read(self, member, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "read", refuse)
    assert _accepted(_mime([("mail.zip", blob)])) == ["open.pdf"]


# ── Selecting the mailbox ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "configured,sent",
    [
        ("AR Agent", '"AR Agent"'),  # a Gmail label routed to by a filter
        ("INBOX", '"INBOX"'),
        ('"AR Agent"', '"AR Agent"'),  # already quoted in the dashboard
        ("  AR Agent  ", '"AR Agent"'),
    ],
)
def test_the_mailbox_name_is_quoted_before_select(configured, sent):
    """`imaplib` quotes nothing — it concatenates command arguments with spaces — so an
    unquoted `AR Agent` goes out as `SELECT AR Agent` and the server rejects the whole
    command. Every poll then fails with nothing read and no symptom but a FAILED row."""
    assert imap._quoted_folder(configured) == sent


def test_fetch_pending_selects_the_configured_folder_quoted(monkeypatch):
    """The wiring, not just the helper: a poll must reach SELECT with a usable name."""
    box = _searching_box(monkeypatch, b"")
    monkeypatch.setattr(ingest.settings, "imap_folder", "AR Agent")

    assert ingest.fetch_pending(10) == ([], 0)
    box.select.assert_called_once_with('"AR Agent"')


def _searching_box(monkeypatch, uids: bytes, *, unbounded: bytes | None = None, fetch=None):
    """A mailbox whose UID SEARCH answers `uids`, and whose UID FETCH yields nothing.

    The second search of a poll is the unbounded one (`beyond_window`); it answers
    `unbounded` when given, otherwise the same set as the first. `fetch` overrides the
    FETCH answer for the tests that care what comes back.
    """
    box = MagicMock()
    answers = [("OK", [uids]), ("OK", [unbounded if unbounded is not None else uids])]

    def _uid(command, *args):
        if command == "SEARCH":
            return answers.pop(0) if answers else ("OK", [b""])
        return fetch or ("OK", [None])  # FETCH: not a tuple → every uid is skipped

    box.uid.side_effect = _uid
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", lambda host, port, timeout=None: box)
    return box


def _uid_calls(box, command: str) -> list[tuple]:
    return [c.args[1:] for c in box.uid.call_args_list if c.args[0] == command]


_RAW = b"Subject: statement\r\nFrom: bank@ktc.co.th\r\n\r\nno attachment\r\n"
_WHEN = datetime(2026, 8, 18, 9, 30, tzinfo=timezone(timedelta(hours=7))).timestamp()


@pytest.mark.parametrize(
    "fetched",
    [
        # **The shape imap.gmail.com actually returns** (measured 2026-08-18): the RFC822
        # literal first, INTERNALDATE in the trailing chunk. Reading it out of the first
        # chunk — which the original hand-built fixture looked like — yielded None for
        # every real message, leaving the enabled_at filter inert against the one server
        # this product runs on while the test suite stayed green.
        [
            (b"51 (UID 52 RFC822 {%d}" % len(_RAW), _RAW),
            b' INTERNALDATE "18-Aug-2026 09:30:00 +0700" FLAGS (\\Seen))',
        ],
        # The other legal order — RFC 3501 fixes neither, so both have to work.
        [(b'1 (INTERNALDATE "18-Aug-2026 09:30:00 +0700" RFC822 {%d}' % len(_RAW), _RAW)],
    ],
    ids=["internaldate-last", "internaldate-first"],
)
def test_the_poll_records_when_each_message_arrived(monkeypatch, fetched):
    """`email_ingest_settings.enabled_at` is compared against this value, so it has to be
    arrival at *our* mailbox: INTERNALDATE, which the server stamps and nobody can compose.
    The `Date:` header is written by whoever sent the mail."""
    box = _searching_box(monkeypatch, b"1", fetch=("OK", fetched))

    messages, _ = ingest.fetch_pending(10)

    # PEEK, not a bare RFC822 fetch: reading the body must not set `\Seen` as a side
    # effect — the flag is the poll's verdict and is set after one exists.
    assert _uid_calls(box, "FETCH")[0][1] == "(INTERNALDATE BODY.PEEK[])"
    assert messages[0]["arrived_at"] == _WHEN


def test_an_internaldate_the_server_answers_oddly_leaves_the_arrival_unknown(monkeypatch):
    """Unknown, not "now" and not zero — the caller treats it as "do not filter", which
    processes the mail. Guessing a time in either direction would drop real documents."""
    box = _searching_box(monkeypatch, b"1", fetch=("OK", [(b"1 (RFC822 {26}", _RAW), b")"]))

    messages, _ = ingest.fetch_pending(10)

    assert messages[0]["arrived_at"] is None
    # The fetch flags nothing: a message it parsed is the poll's to decide about.
    assert not _uid_calls(box, "STORE")


def test_the_poll_addresses_mail_by_uid_not_sequence_number(monkeypatch):
    """The bug that made every hand-back a coin flip.

    `box.search`/`fetch`/`store` speak sequence numbers, which are per-session and shift
    down on any expunge — so a number captured here named a *different* message by the
    time `_set_seen` opened its own connection minutes later: the held mail stayed `\\Seen`
    (lost) while an unrelated one was silently marked unread. Invisible to any test that
    only checks the arguments, which is why this asserts on the method.
    """
    box = _searching_box(monkeypatch, b"1 2")
    ingest.fetch_pending(10)
    assert _uid_calls(box, "SEARCH")
    assert [c[0] for c in _uid_calls(box, "FETCH")] == ["1", "2"]
    box.search.assert_not_called()
    box.fetch.assert_not_called()
    box.store.assert_not_called()


def test_marking_done_addresses_mail_by_uid(monkeypatch):
    """The connection that made UIDs mandatory: `mark_done` opens its own, minutes after
    the one that read the mail. It sets the done flag — the only thing the queue reads —
    and `\\Seen` beside it for whoever looks at the label."""
    box = _searching_box(monkeypatch, b"")
    ingest.mark_done(["11", "12"])
    done = f"(\\Seen {imap.DONE_FLAG})"
    assert _uid_calls(box, "STORE") == [("11", "+FLAGS", done), ("12", "+FLAGS", done)]
    box.store.assert_not_called()


def test_a_message_that_cannot_be_parsed_is_flagged_and_left(monkeypatch):
    """The one flag the fetch still sets itself.

    There is no verdict to reach on a message we cannot even parse, and leaving it unread
    would put it at the head of every poll from now on — the crash loop the old
    flag-on-the-way-in behaviour was really protecting against.
    """
    box = _searching_box(monkeypatch, b"1", fetch=("OK", [(b"1 (UID 1 BODY[] {3}", b"raw")]))
    monkeypatch.setattr(imap, "_attachments", MagicMock(side_effect=ValueError("bad MIME")))

    messages, _ = ingest.fetch_pending(10)

    assert messages == []
    assert _uid_calls(box, "STORE") == [("1", "+FLAGS", f"(\\Seen {imap.DONE_FLAG})")]


def test_a_poll_takes_the_newest_mail_not_the_oldest(monkeypatch):
    """Held-back mail is by definition older than anything arriving now.

    SEARCH answers in ascending UID order, so slicing from the front would park a
    switched-off BU's backlog at the head of the queue for ever — `imap_batch_size` is 10,
    and one BU whose bank mails daily fills that within ten days, silently starving every
    other tenant. Taking the tail means a backlog can only use capacity nothing else wants.
    """
    box = _searching_box(monkeypatch, b"1 2 3 4 5")
    ingest.fetch_pending(2)
    assert [c[0] for c in _uid_calls(box, "FETCH")] == ["4", "5"]


def test_a_poll_looks_no_further_back_than_the_hold_window(monkeypatch):
    """The other half of handing mail back: without a floor, mail nobody will ever accept
    is re-fetched on every poll for the life of the deployment."""
    box = _searching_box(monkeypatch, b"")
    monkeypatch.setattr(ingest.settings, "imap_hold_days", 14)
    ingest.fetch_pending(10)

    args = _uid_calls(box, "SEARCH")[0]
    assert args[:3] == ("NOT", "KEYWORD", imap.DONE_FLAG)
    assert args[3] == "SINCE"
    # IMAP dates are ASCII English whatever the host's locale is set to.
    assert args[4] == imap.since_arg()
    assert (
        datetime.strptime(args[4], "%d-%b-%Y").date()
        == (datetime.now(UTC) - timedelta(days=14)).date()
    )


_GMAIL_LIST = [
    b'(\\HasNoChildren) "/" "INBOX"',
    b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"',
    b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Trash"',
]


def _purging_box(monkeypatch, uids: bytes, *, listing=_GMAIL_LIST, move=True):
    box = _searching_box(monkeypatch, uids)
    box.list.return_value = ("OK", listing)
    # What Gmail answers once logged in; `box.capabilities` (pre-login) lacks MOVE there.
    box.capabilities = ("IMAP4REV1",)
    box.capability.return_value = ("OK", [b"IMAP4rev1 UIDPLUS MOVE" if move else b"IMAP4rev1"])
    return box


def test_the_purge_takes_exactly_the_mail_no_poll_can_reach_any_more(monkeypatch):
    """`BEFORE` the very date the poll searches `SINCE` — the two never select the same
    message, so nothing a poll could still pick up is ever deleted (decision-log #50)."""
    box = _purging_box(monkeypatch, b"3 4")
    monkeypatch.setattr(ingest.settings, "imap_hold_days", 14)

    assert imap.purge_expired() == 2

    assert _uid_calls(box, "SEARCH") == [("BEFORE", imap.since_arg())]
    # To the Trash — on Gmail, \\Deleted + EXPUNGE in a label only archives.
    assert _uid_calls(box, "MOVE") == [("3,4", '"[Gmail]/Trash"')]
    assert not _uid_calls(box, "STORE")
    box.expunge.assert_not_called()


def test_a_dry_run_counts_and_moves_nothing(monkeypatch):
    box = _purging_box(monkeypatch, b"3 4 5")
    assert imap.purge_expired(dry_run=True) == 3
    assert not _uid_calls(box, "MOVE") and not _uid_calls(box, "STORE")
    box.expunge.assert_not_called()


def test_a_large_backlog_moves_in_chunks(monkeypatch):
    box = _purging_box(monkeypatch, " ".join(str(n) for n in range(1, 251)).encode())
    assert imap.purge_expired() == 250
    moved = [len(args[0].split(",")) for args in _uid_calls(box, "MOVE")]
    assert moved == [imap.PURGE_CHUNK, imap.PURGE_CHUNK, 50]


def test_without_move_it_copies_to_the_trash_then_expunges(monkeypatch):
    box = _purging_box(monkeypatch, b"3 4", move=False)
    imap.purge_expired()
    assert _uid_calls(box, "COPY") == [("3,4", '"[Gmail]/Trash"')]
    assert _uid_calls(box, "STORE") == [("3,4", "+FLAGS", "(\\Deleted)")]
    box.expunge.assert_called_once()


def test_a_server_with_no_trash_folder_deletes_in_place(monkeypatch):
    box = _purging_box(monkeypatch, b"3", listing=[b'(\\HasNoChildren) "/" "INBOX"'])
    imap.purge_expired()
    assert not _uid_calls(box, "MOVE") and not _uid_calls(box, "COPY")
    assert _uid_calls(box, "STORE") == [("3", "+FLAGS", "(\\Deleted)")]
    box.expunge.assert_called_once()


def test_the_trash_is_found_when_its_name_comes_as_a_literal(monkeypatch):
    box = _purging_box(
        monkeypatch, b"3", listing=[(b'(\\HasNoChildren \\Trash) "/" {13}', b"[Gmail]/Trash")]
    )
    imap.purge_expired()
    assert _uid_calls(box, "MOVE") == [("3", '"[Gmail]/Trash"')]


@pytest.mark.asyncio
async def test_the_purge_job_records_what_it_moved_and_what_failed(monkeypatch):
    monkeypatch.setattr(ingest.settings, "imap_host", "imap.example")
    record = AsyncMock()
    monkeypatch.setattr(ingest, "_record_run", record)

    monkeypatch.setattr(ingest, "purge_expired", MagicMock(return_value=0))
    assert (await ingest.purge_mailbox())["messages"] == 0
    record.assert_not_awaited()  # an empty day writes no row

    monkeypatch.setattr(ingest, "purge_expired", MagicMock(return_value=7))
    assert (await ingest.purge_mailbox(dry_run=True))["status"] == "dry_run"
    record.assert_not_awaited()  # neither does a dry run
    assert (await ingest.purge_mailbox())["messages"] == 7
    assert record.await_args.kwargs == {"job_name": ingest.PURGE_JOB, "rows": 7}

    monkeypatch.setattr(ingest, "purge_expired", MagicMock(side_effect=OSError("imap down")))
    with pytest.raises(OSError):
        await ingest.purge_mailbox()
    assert record.await_args.kwargs["error"] == "imap down"


@pytest.mark.asyncio
async def test_the_purge_does_nothing_where_imap_is_off(monkeypatch):
    monkeypatch.setattr(ingest.settings, "imap_host", "")
    purge = MagicMock()
    monkeypatch.setattr(ingest, "purge_expired", purge)
    assert (await ingest.purge_mailbox())["status"] == "disabled"
    purge.assert_not_called()


def test_the_queue_is_the_done_flag_never_unseen(monkeypatch):
    """F-1 (2026-09-24 QA): with `SEARCH UNSEEN` as the queue, anybody who read the mailbox —
    a person in Gmail, a mail client, another deployment — made mail drop out of every poll
    with no trace. Both searches must ask for "not done", and neither may mention UNSEEN."""
    box = _searching_box(monkeypatch, b"")
    ingest.fetch_pending(10)

    searches = _uid_calls(box, "SEARCH")
    assert len(searches) == 2
    for terms in searches:
        assert terms[:3] == ("NOT", "KEYWORD", imap.DONE_FLAG)
        assert "UNSEEN" not in terms


def test_the_confirmation_sweep_peeks_and_reads_the_same_queue(monkeypatch):
    """F-4: it fetched `(RFC822)`, which marks Gmail mail read, so a confirmation for a tag
    nobody was waiting on — deliberately left for the document poll — was consumed here."""
    box = _searching_box(monkeypatch, b"7", fetch=("OK", [(b"7 (UID 7 BODY[] {26}", _RAW), b")"]))
    imap.fetch_confirmations()

    terms = _uid_calls(box, "SEARCH")[0]
    assert terms[:3] == ("NOT", "KEYWORD", imap.DONE_FLAG)
    assert "FROM" in terms and "UNSEEN" not in terms
    assert _uid_calls(box, "FETCH") == [("7", "(BODY.PEEK[])")]
    assert not _uid_calls(box, "STORE")


def test_an_odd_fetch_response_is_left_pending_but_logged(monkeypatch, caplog):
    """This skip used to leave no trace anywhere. It still leaves the mail pending (the next
    poll tries again) but now says so."""
    box = _searching_box(monkeypatch, b"9")  # FETCH answers ("OK", [None])
    with caplog.at_level("WARNING", logger=imap.logger.name):
        messages, _ = ingest.fetch_pending(10)

    assert messages == []
    assert not _uid_calls(box, "STORE")
    assert any("UID 9" in r.getMessage() for r in caplog.records)


def test_mail_past_the_hold_window_is_counted_even_though_it_is_never_fetched(monkeypatch):
    """The window is right, but past it a message drops out of every poll silently — so a
    poller outage longer than IMAP_HOLD_DAYS loses real mail with no symptom at all. The
    second search costs one round trip on the connection already open and no FETCH."""
    box = _searching_box(monkeypatch, b"4 5", unbounded=b"1 2 3 4 5")
    messages, beyond = ingest.fetch_pending(10)

    assert messages == []
    assert beyond == 3
    bounded, unbounded = _uid_calls(box, "SEARCH")
    assert "SINCE" in bounded and "SINCE" not in unbounded
    # SMALLER stays, or an oversized *recent* message is miscounted as beyond-window.
    assert unbounded.count("SMALLER") == bounded.count("SMALLER") == 1
    assert len(_uid_calls(box, "FETCH")) == 2  # only the bounded set is pulled


def test_every_mailbox_connection_carries_a_socket_timeout(monkeypatch):
    """Without it a mailbox that accepts the connection and then goes quiet blocks the
    worker thread forever — and `asyncio.to_thread` cannot be cancelled. At the
    confirmation sweep's one-minute cadence those threads would accumulate."""
    box = MagicMock()
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", MagicMock(return_value=box))

    assert imap._connect() is box
    assert imap.imaplib.IMAP4_SSL.call_args.kwargs["timeout"] == imap.IMAP_TIMEOUT_SECONDS


# ── Gmail confirmation sweep (the 1-minute job) ───────────────────────────────

CONFIRM_LINK = "https://mail-settings.google.com/mail/vf-%5BABC-123%5D"
INGEST_ADDR = "aragent@carmensoftware.com"


def _confirmation(uid: str = "7", tag: str = "abc12345") -> dict:
    return {
        "uid": uid,
        "subject": "(Gmail Forwarding Confirmation",
        "from": "Gmail Team <forwarding-noreply@google.com>",
        "recipients": [f"aragent+{tag}@carmensoftware.com"],
        "body": f"Click here: {CONFIRM_LINK} to confirm",
    }


@asynccontextmanager
async def _null_session():
    yield _FakeDB()


@pytest.mark.asyncio
async def test_the_sweep_opens_no_mailbox_when_nobody_is_setting_up(monkeypatch):
    """The whole reason this can run every minute. `gmail_confirmed_at is null` is true
    forever for a BU that never sets up forwarding, so without the freshness window this
    would log into Gmail 1,440 times a day to find the same nothing."""
    box = MagicMock()
    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", box)
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        _patch_sessions(_null_session),
        patch.object(ingest.es, "tags_awaiting_confirmation", AsyncMock(return_value=set())),
    ):
        result = await ingest.sweep_confirmations()

    assert result == {"checked": 0, "confirmed": 0, "waiting": 0}
    box.assert_not_called()


@pytest.mark.asyncio
async def test_the_sweep_follows_the_link_and_records_the_confirmation():
    """The gap this job exists to close: the customer is watching Gmail's
    'Awaiting verification' screen and nobody is going to click this for them."""
    confirm, record, seen, run = AsyncMock(return_value=True), AsyncMock(), MagicMock(), AsyncMock()
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest.settings, "email_ingest_address", INGEST_ADDR),
        _patch_sessions(_null_session),
        patch.object(ingest.es, "tags_awaiting_confirmation", AsyncMock(return_value={"abc12345"})),
        patch.object(ingest, "fetch_confirmations", lambda: [_confirmation()]),
        patch.object(ingest, "auto_confirm_forwarding", confirm),
        patch.object(ingest.es, "record_gmail_confirmed", record),
        patch.object(ingest, "mark_done", seen),
        patch.object(ingest, "_record_run", run),
    ):
        result = await ingest.sweep_confirmations()

    assert result == {"checked": 1, "confirmed": 1, "waiting": 1}
    confirm.assert_awaited_once_with(CONFIRM_LINK)
    assert record.await_args.args[1] == "abc12345"
    seen.assert_called_once_with(["7"])
    assert run.await_args.kwargs["job_name"] == "email-confirm"


@pytest.mark.asyncio
async def test_a_confirmation_google_refuses_is_still_marked_seen_and_writes_no_job_run():
    """A link we cannot follow is almost always a dead one. Leaving it unseen would mean
    1,440 requests to Google a day for a forward the customer can re-trigger themselves
    with Gmail's own 'Resend email' button."""
    seen, run = MagicMock(), AsyncMock()
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest.settings, "email_ingest_address", INGEST_ADDR),
        _patch_sessions(_null_session),
        patch.object(ingest.es, "tags_awaiting_confirmation", AsyncMock(return_value={"abc12345"})),
        patch.object(ingest, "fetch_confirmations", lambda: [_confirmation()]),
        patch.object(ingest, "auto_confirm_forwarding", AsyncMock(return_value=False)),
        patch.object(ingest.es, "record_gmail_confirmed", AsyncMock()),
        patch.object(ingest, "mark_done", seen),
        patch.object(ingest, "_record_run", run),
    ):
        result = await ingest.sweep_confirmations()

    assert result["confirmed"] == 0
    seen.assert_called_once_with(["7"])
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_confirmation_for_a_tag_outside_the_window_is_left_for_the_document_poll():
    """Not ours to consume: a BU that saved settings last week is out of the sweep's
    window, and marking their confirmation seen here would destroy the only copy."""
    seen, confirm = MagicMock(), AsyncMock(return_value=True)
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest.settings, "email_ingest_address", INGEST_ADDR),
        _patch_sessions(_null_session),
        patch.object(ingest.es, "tags_awaiting_confirmation", AsyncMock(return_value={"someone"})),
        patch.object(ingest, "fetch_confirmations", lambda: [_confirmation()]),
        patch.object(ingest, "auto_confirm_forwarding", confirm),
        patch.object(ingest, "mark_done", seen),
        patch.object(ingest, "_record_run", AsyncMock()),
    ):
        result = await ingest.sweep_confirmations()

    assert result == {"checked": 1, "confirmed": 0, "waiting": 1}
    confirm.assert_not_awaited()
    seen.assert_called_once_with([])


@pytest.mark.asyncio
async def test_a_sweep_already_in_flight_is_skipped_not_queued():
    """One minute is shorter than a pathological IMAP call. The tick that finds the lock
    held would only be looking at the same mailbox."""
    async with ingest._sweep_lock:
        with patch.object(ingest.settings, "imap_host", "imap.example.com"):
            assert await ingest.sweep_confirmations() == {"status": "busy"}


# ── Running out of documents mid-backlog ──────────────────────────────────────


@pytest.mark.asyncio
async def test_running_out_of_documents_releases_the_claim():
    """The claim row IS the dedupe. Left behind, this (message, attachment) reads as
    'already handled' for ever — so a customer who runs out mid-backlog would lose every
    remaining statement, and this feature has no retry anywhere to save them."""
    release = AsyncMock()
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest, "_release", release),
        patch.object(ingest, "_run_document", AsyncMock(side_effect=InsufficientCredits("out"))),
        pytest.raises(InsufficientCredits),
    ):
        await ingest._process_attachment(
            tenant_id=TENANT_ID,
            message_id="<msg-broke@bank.co.th>",
            sender="no-reply@ktc.co.th",
            people="no-reply@ktc.co.th",
            filename="statement.pdf",
            blob=b"fake",
            owner_emails=[],
            rules=[],
            passwords=[],
            carmen_token="tok",
            carmen_uri="https://h",
            auto_post=True,
        )
    release.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_disabled_module_holds_the_mail_instead_of_failing_the_document():
    """`assert_module_enabled` is our switch, not a fault of the customer's PDF.

    Left to the generic handler it lands as `failed` / `unreadable_document` — a red row
    on the customer's screen and a `document_failed` in their bell for a module we
    switched off ourselves, pointing whoever debugs it at a file that is perfectly fine.
    """
    release = AsyncMock()
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest, "_release", release),
        patch.object(ingest, "_run_document", AsyncMock(side_effect=ModuleDisabled("off"))),
        pytest.raises(ModuleDisabled),
    ):
        await ingest._process_attachment(
            tenant_id=TENANT_ID,
            message_id="<msg-off@bank.co.th>",
            sender="no-reply@ktc.co.th",
            people="no-reply@ktc.co.th",
            filename="statement.pdf",
            blob=b"fake",
            owner_emails=[],
            rules=[],
            passwords=[],
            carmen_token="tok",
            carmen_uri="https://h",
            auto_post=True,
        )
    release.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_disabled_module_hands_the_whole_message_back():
    exhausted: set[str] = set()
    outcomes, _, _ = await _route(
        resolved=_settings_row(),
        attachments=[("a.pdf", b"x")],
        process=AsyncMock(side_effect=ModuleDisabled("off")),
        exhausted=exhausted,
    )
    assert outcomes == ["retry_later"]
    assert exhausted == {TAG}


@pytest.mark.asyncio
async def test_the_rest_of_the_message_is_handed_back_not_hammered():
    """Second attachment onwards would each fail the same way, one wasted
    `consume_document` at a time. What already posted keeps its ledger row."""
    exhausted: set[str] = set()
    process = AsyncMock(side_effect=["posted", InsufficientCredits("out")])
    outcomes, _, _ = await _route(
        resolved=_settings_row(),
        attachments=[("a.pdf", b"x"), ("b.pdf", b"y")],
        process=process,
        exhausted=exhausted,
    )
    assert outcomes == ["posted", "retry_later"]
    assert exhausted == {TAG}


@pytest.mark.asyncio
async def test_a_bu_that_ran_out_is_skipped_without_even_a_lookup():
    """Checked against the tag, which the envelope already gave us — so the rest of that
    BU's backlog costs not even the one SELECT that resolving it would. Another BU's mail
    in the same batch is untouched."""
    resolve = AsyncMock(return_value=_settings_row())
    outcomes, extract, process = await _route(resolved=None, resolve=resolve, exhausted={TAG})
    assert outcomes == ["retry_later"]
    resolve.assert_not_awaited()
    extract.assert_not_awaited()
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_poll_flags_only_the_mail_it_reached_a_verdict_on():
    """Out-of-credits is not a verdict on the mail, so that message is never flagged and
    the next poll gets another go at it."""
    mark = MagicMock()
    messages = [
        {"uid": "7", "message_id": "<a>", "subject": "s", "from": "f", "recipients": []},
        {"uid": "8", "message_id": "<b>", "subject": "s", "from": "f", "recipients": []},
    ]
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest, "fetch_pending", lambda limit: (messages, 0)),
        patch.object(
            ingest, "_process_message", AsyncMock(side_effect=[["posted"], ["retry_later"]])
        ),
        patch.object(ingest, "mark_done", mark),
        patch.object(ingest, "_record_run", AsyncMock()),
    ):
        summary = await ingest.run_ingest()

    assert summary["retry_later"] == 1
    mark.assert_called_once_with(["7"])


@pytest.mark.asyncio
async def test_a_crash_mid_poll_leaves_everything_it_never_looked_at_unread():
    """One DB blip on message 2 of 3 must not cost message 3: it never reached `_claim`,
    so nothing anywhere would record that it existed.

    The message that actually raised IS flagged, on purpose: leaving it unread would
    re-crash the next poll on it forever, and the FAILED `job_runs` row is its trail.
    """
    mark = MagicMock()
    messages = [
        {"uid": str(u), "message_id": f"<{u}>", "subject": "s", "from": "f", "recipients": []}
        for u in (7, 8, 9)
    ]
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest, "fetch_pending", lambda limit: (messages, 0)),
        patch.object(
            ingest,
            "_process_message",
            AsyncMock(side_effect=[["posted"], RuntimeError("connection reset"), ["posted"]]),
        ),
        patch.object(ingest, "mark_done", mark),
        patch.object(ingest, "_record_run", AsyncMock()),
        pytest.raises(RuntimeError),
    ):
        await ingest.run_ingest()

    mark.assert_called_once_with(["7", "8"])


@pytest.mark.asyncio
async def test_a_poll_that_dies_before_the_ledger_leaves_its_mail_unread():
    """The loss this inversion exists to prevent.

    A process killed between the fetch and the ledger write — a deploy, an OOM, a
    request the caller gave up on — used to leave the whole batch `\\Seen`: read,
    unclaimed, and recorded in no table at all. Nothing flagged means nothing lost.
    """
    mark = MagicMock()
    messages = [
        {"uid": "7", "message_id": "<a>", "subject": "s", "from": "f", "recipients": []},
    ]
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest, "fetch_pending", lambda limit: (messages, 0)),
        patch.object(ingest, "_process_message", AsyncMock(side_effect=BaseException("killed"))),
        patch.object(ingest, "mark_done", mark),
        patch.object(ingest, "_record_run", AsyncMock()),
        pytest.raises(BaseException, match="killed"),
    ):
        await ingest.run_ingest()

    mark.assert_not_called()


@pytest.mark.asyncio
async def test_mail_beyond_the_hold_window_reaches_the_summary_and_an_alert():
    """The only signal that a poller outage longer than IMAP_HOLD_DAYS ate real mail."""
    alert = AsyncMock()
    with (
        patch.object(ingest.settings, "imap_host", "imap.example.com"),
        patch.object(ingest, "fetch_pending", lambda limit: ([], 4)),
        patch.object(ingest, "mark_done", MagicMock()),
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest.anomaly_service, "open_alert_if_absent", alert),
    ):
        summary = await ingest.run_ingest()

    assert summary["beyond_window"] == 4
    assert alert.await_args.kwargs["metric"] == "email_ingest_beyond_window"
    assert alert.await_args.kwargs["tenant_id"] == "system"


@pytest.mark.asyncio
async def test_a_poll_with_nothing_past_the_window_raises_no_alert():
    alert = AsyncMock()
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest.anomaly_service, "open_alert_if_absent", alert),
    ):
        await ingest._record_run(datetime.now(UTC), {"posted": 1, "beyond_window": 0})
    alert.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_poll_already_running_is_skipped_not_stacked():
    """A slow batch outlasting its 10-minute interval must not put a second poll on top:
    the work would dedupe, but the DB connections would not — the pool is 15 for the
    whole application."""
    async with ingest._poll_lock:
        with patch.object(ingest.settings, "imap_host", "imap.example.com"):
            assert await ingest.run_ingest() == {"status": "busy"}


# ── job_runs is written only when there is something to say ───────────────────


@pytest.mark.asyncio
async def test_an_idle_poll_writes_no_job_run():
    """`job_runs` has no retention and #/admin/jobs shows the newest 100 with no
    job-name filter — a poll on a schedule would bury every other job within hours."""
    db = _FakeDB()
    with _patch_sessions(_session_factory(db)):
        await ingest._record_run(datetime.now(UTC), {"messages": 0, "posted": 0})
    assert db.added == []


@pytest.mark.asyncio
async def test_a_failed_poll_writes_a_job_run_even_with_no_mail():
    db = _FakeDB()
    with _patch_sessions(_session_factory(db)):
        await ingest._record_run(datetime.now(UTC), {"messages": 0}, error="IMAP login refused")
    assert len(db.added) == 1
    assert db.added[0].error_message == "IMAP login refused"


# ── The review fork: stop one step short of Carmen ────────────────────────────


@pytest.mark.asyncio
async def test_review_mode_parks_the_document_instead_of_posting():
    """`auto_post` off is the whole feature: extract, gate, map — then wait.

    The assertion that matters is the negative one. Everything above the fork must still
    run (the charge, the tax-ID check, the GL mapping) so that a document reaching a human
    has already survived every gate a machine can judge — but `post_gljv` must not fire,
    and `submitted_at` must not be stamped, or the "approval" would be approving something
    already in the customer's books.
    """
    db = _FakeDB()
    outcome, p = await _run(
        db,
        auto_post=False,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )

    assert outcome == "pending_review"
    p.post_gljv.assert_not_awaited()
    p.mark_submitted.assert_not_awaited()
    p.post_input_tax.assert_not_awaited()

    row = db.added[0]
    assert row.status == "pending_review"
    assert row.doc_no == "INV-001"
    assert row.review_payload["extracted"]["doc_no"] == "INV-001"
    assert len(row.review_payload["extracted"]["details"]) == 1

    # The credit is spent at extraction and stays spent. Decision-log #17: the charge
    # follows the vision call, not the outcome — so neither approving nor rejecting this
    # later may refund, and parking certainly may not.
    p.consume_document.assert_awaited_once()
    p.refund_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_parked_payload_drops_raw_text():
    """The bulkiest field on the extraction, read by nothing, and this row sits in the
    database until a human clicks. Storing line items at all is a narrowing of a
    documented rule; storing the whole OCR dump with them is not part of that deal."""
    db = _FakeDB()
    await _run(
        db,
        auto_post=False,
        extracted=_extracted(raw_text="page 1 of 4 ..."),
        config=_config(),
        carmen_result=None,
    )
    assert "raw_text" not in db.added[0].review_payload["extracted"]


@pytest.mark.asyncio
async def test_an_ai_guessed_mapping_is_flagged_for_the_reviewer():
    """CARMEN_INTEGRATION.md §4: an LLM-guessed GL mapping must never post by itself.

    With review on, "by itself" stops being true — but only if the reviewer is told which
    documents contain a guess. Nothing downstream can recompute this: whether the AI had to
    invent a rule on the way past is knowable only inside `_run_document`, and by the time
    the queue is read the config has moved on.
    """
    db = _FakeDB()
    await _run(
        db,
        auto_post=False,
        extracted=_extracted(
            details=[
                ExtractedDetailRow(
                    transaction="Mastercard",
                    pay_amt="1000.00",
                    commis_amt="30.00",
                    tax_amt="2.10",
                    total="967.90",
                )
            ]
        ),
        config=_config(),
        carmen_result=None,
        suggested={"Mastercard": {"dept": "GEN", "acc": "1130M"}},
    )
    assert "mapping_guessed" in db.added[0].review_payload["flags"]


@pytest.mark.asyncio
async def test_a_line_that_does_not_add_up_is_flagged():
    """Every layout satisfies gross = commission + tax + net per line, so a line that
    breaks it was misread and its JV would post unbalanced. Same arithmetic the browser
    does in AccountingReview.imbalancedLines — computed here because the queue must paint
    a reason line without loading every payload."""
    db = _FakeDB()
    await _run(
        db,
        auto_post=False,
        config=_config(),
        carmen_result=None,
        extracted=_extracted(
            details=[
                ExtractedDetailRow(
                    transaction="Visa",
                    pay_amt="1000.00",
                    commis_amt="30.00",
                    tax_amt="2.10",
                    total="900.00",
                )
            ]
        ),
    )
    assert "unbalanced" in db.added[0].review_payload["flags"]


@pytest.mark.asyncio
async def test_a_clean_document_is_flagged_as_nothing_to_see():
    """The reason line's whole value is that most rows say "nothing flagged". A flag set
    that is never empty is a flag set nobody reads."""
    db = _FakeDB()
    await _run(db, auto_post=False, extracted=_extracted(), config=_config(), carmen_result=None)
    assert db.added[0].review_payload["flags"] == []


# ── Auto-post posts what is ready to post ─────────────────────────────────────
#
# `auto_post` decides whether a *clean* document waits. It never decides whether a doubtful
# one does: `_review_flags` is the gate as well as the row's reason line, deliberately one
# predicate, so a document the reviewer would have been given a reason for can never post
# behind their back. Before this, a reading with warnings, lines that did not reconcile, or
# a GL rule the AI had just invented reached the customer's ledger exactly like a clean one.


@pytest.mark.asyncio
async def test_auto_post_posts_a_document_with_nothing_flagged():
    """The case the switch exists for, and the control for everything below it: a clean
    reading, mapped, balanced, numbered, still goes all the way to Carmen unattended."""
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert outcome == "posted"
    p.post_gljv.assert_awaited_once()
    p.mark_submitted.assert_awaited_once()


@pytest.mark.parametrize(
    "label,overrides,expected_flag",
    [
        # The extractor said something about the reading — an assumed VAT rate, a
        # reconciliation drift, a rule that over-reached. Ignored by auto-post until now,
        # which is the gap this closes (noted 2026-08-18, parked).
        ("warnings", {"warnings": ["Assumed a 7% VAT rate"]}, "warnings"),
        # A misread digit. The JV would post unbalanced.
        (
            "unbalanced",
            {
                "details": [
                    ExtractedDetailRow(
                        transaction="Visa",
                        pay_amt="1000.00",
                        commis_amt="30.00",
                        tax_amt="2.10",
                        total="900.00",
                    )
                ]
            },
            "unbalanced",
        ),
        # Both duplicate guards key on `doc_no` and answer False without one, so an
        # unnumbered statement forwarded twice would post twice with nothing able to
        # catch it. The one flag that is about what we cannot check rather than what we read.
        ("doc_no missing", {"doc_no": None}, "doc_no_missing"),
    ],
)
@pytest.mark.asyncio
async def test_auto_post_holds_a_document_that_has_something_to_say(
    label, overrides, expected_flag
):
    db = _FakeDB()
    outcome, p = await _run(
        db,
        extracted=_extracted(**overrides),
        config=_config(),
        carmen_result={"Code": 0, "InternalMessage": "JV-1"},
    )
    assert outcome == "pending_review", label
    assert expected_flag in db.added[0].review_payload["flags"]
    p.post_gljv.assert_not_awaited()
    p.mark_submitted.assert_not_awaited()
    # Held, not thrown away: the reading was charged for and the reviewer gets to use it.
    assert db.added[0].reason_code is None
    p.refund_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_post_holds_a_second_copy_of_a_queued_document():
    """`_already_pending` is unconditional now, and this is the case it was missing.

    It read `not auto_post` while auto-post could not park anything. Now it parks routinely,
    so without this the bank re-sending a statement puts two identical rows in front of the
    reviewer — which is the whole thing that check exists to prevent.
    """
    db = _FakeDB()
    with patch.object(pipeline, "_already_pending", AsyncMock(return_value=True)):
        outcome, p = await _run(
            db,
            extracted=_extracted(),
            config=_config(),
            carmen_result={"Code": 0, "InternalMessage": "JV-1"},
        )
    assert outcome == "failed"  # charged, and its reviewable twin is already in the queue
    assert db.added[0].reason_code == "duplicate_document"
    p.post_gljv.assert_not_awaited()


@pytest.mark.asyncio
async def test_finishing_a_document_clears_the_review_payload():
    """Every status `_finish` writes is terminal, so the payload has no reader left.

    This is what keeps "extracted line items are not persisted" true in the only sense
    that survives this feature: they exist while a human owes us a decision, and not one
    moment longer. A leak here would quietly turn the ledger into a permanent store of
    every merchant name and amount the BU has ever received.
    """
    db = _FakeDB()
    with _patch_sessions(_session_factory(db)):
        row = await ledger._claim(db, TENANT_ID, "<m@b>", "s.pdf")
        row.review_payload = {"extracted": {"doc_no": "INV-1"}, "flags": []}
        await ledger._finish(row.id, status="posted", jv_no="JV-9")
    assert row.status == "posted"
    assert row.review_payload is None


# ── Backpressure: a queue nobody reads stops costing money ────────────────────


@pytest.mark.asyncio
async def test_an_unread_backlog_holds_the_mail_instead_of_charging_for_it():
    """Review mode charges at extraction and then waits for a human, and nothing on that
    path refunds. A BU that stops reading its queue would otherwise keep paying for a pile
    nobody has looked at — so past the cap the mail goes back unread, exactly as it does
    when the credits run out: no ledger row, nothing charged, replays once someone clears
    the backlog."""
    exhausted: set[str] = set()
    outcomes, _, process = await _route(
        resolved=_settings_row(auto_post=False),
        exhausted=exhausted,
        pending=ledger.REVIEW_BACKLOG_CAP,
    )
    assert outcomes == ["retry_later"]
    process.assert_not_awaited()
    # The rest of this BU's mail in the same batch is skipped too, rather than each
    # attachment re-asking the same question.
    assert TAG in exhausted


@pytest.mark.asyncio
async def test_a_backlog_under_the_cap_keeps_ingesting():
    """The guard is a stop for a queue nobody is reading, not a work limit. A BU handling
    fifty statements a fortnight must never notice it."""
    outcomes, _, process = await _route(
        resolved=_settings_row(auto_post=False), pending=ledger.REVIEW_BACKLOG_CAP - 1
    )
    assert outcomes == ["posted"]
    process.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_post_is_held_by_the_backlog_too():
    """The cap is unconditional, and this is the case it was missing.

    It used to be skipped with `auto_post` on, on the reasoning that nothing parked there so
    the count was meaningless. Two changes made that false: decision #51 let a post-extraction
    refusal park under either setting, and auto-post then narrowed to documents with nothing
    flagged. A BU running auto-post now parks routinely — so without this a dead credential
    fills their queue while every one of those documents is still charged for.
    """
    outcomes, _, process = await _route(
        resolved=_settings_row(auto_post=True), pending=ledger.REVIEW_BACKLOG_CAP
    )
    # `retry_later` is reachable from nothing else here — the BU is enabled, entitled and
    # has a tag — so the outcome is the proof the count was consulted.
    assert outcomes == ["retry_later"]
    process.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_second_copy_of_a_parked_document_does_not_queue_twice():
    """`is_duplicate` reads `credit_cards.submitted_at`, which stays NULL for the whole
    time a document sits in the queue — so the bank re-sending, or someone forwarding
    twice, sails past it and parks a second identical row for the reviewer to spot by eye.

    Charged, not refunded: the vision call ran (decision-log #17), which is why this lands
    as `failed` rather than `skipped`.
    """
    db = _FakeDB()
    with patch.object(pipeline, "_already_pending", AsyncMock(return_value=True)):
        outcome, p = await _run(
            db, auto_post=False, extracted=_extracted(), config=_config(), carmen_result=None
        )
    assert outcome == "failed"
    assert db.added[0].reason_code == "duplicate_document"
    assert db.added[0].review_payload is None
    p.refund_document.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unnumbered_document_is_never_called_a_duplicate():
    """Two statements the model could not read a document number off are not evidence of
    anything. Matching them would park the second one for a reason its reviewer cannot
    check."""
    assert await ledger._already_pending(TENANT_ID, "KTC", None, "fee_invoice") is False


# ── Approve and reject: the human's two verbs ─────────────────────────────────


def _pending_row(**overrides):
    defaults = dict(
        id=uuid4(),
        tenant_id=uuid4(),
        status="pending_review",
        task_id=None,
        bank_code="KTC",
        doc_no="INV-001",
        review_payload={"extracted": {"doc_no": "INV-001"}, "flags": []},
        reviewed_by=None,
        reviewed_by_name=None,
        reviewed_at=None,
        jv_no=None,
        reason_code=None,
        error_message=None,
        attachment="statement.pdf",
        posting_started_at=None,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class _ReviewDB:
    """Enough AsyncSession for the approve/reject path.

    execute() plays the claim's compare-and-set (`_claim_for_review`) and its release
    (`_release_claim`) against the one row, honouring the same conditions the SQL does —
    this BU's row, still pending, not already claimed. scalar() answers the "why not"
    lookup, get() the tenant and the later _finish/_stamp_reviewer fetches."""

    def __init__(self, row, tenant=None):
        self.row = row
        self.tenant = tenant if tenant is not None else SimpleNamespace(id=row.tenant_id)
        self.committed = 0
        # _finish writes the bell notification through this session.
        self.added: list = []

    def add(self, obj):
        self.added.append(obj)

    def _tenant_ok(self, stmt) -> bool:
        if self.row is None:  # no row this BU can see
            return False
        params = stmt.compile().params
        tid = next((v for k, v in params.items() if k.startswith("tenant_id")), None)
        return tid is None or tid == self.row.tenant_id

    async def scalar(self, stmt, *_a, **_kw):
        return self.row.status if self._tenant_ok(stmt) else None

    async def execute(self, stmt, *_a, **_kw):
        result = MagicMock()
        result.scalars.return_value.first.return_value = None  # has_submitted_doc: no
        if isinstance(stmt, Update):
            new = stmt.compile().params.get("posting_started_at")
            pending = self.row is not None and self.row.status == "pending_review"
            if new is None:  # _release_claim
                if pending:
                    self.row.posting_started_at = None
            elif (
                self._tenant_ok(stmt)
                and pending
                and (
                    self.row.posting_started_at is None
                    or self.row.posting_started_at < new - review.POSTING_CLAIM_TTL
                )
            ):
                self.row.posting_started_at = new
                result.first.return_value = self.row
            else:
                result.first.return_value = None
        return result

    async def get(self, model, ident):
        if getattr(model, "__name__", "") == "Tenant":
            return self.tenant
        return self.row

    async def commit(self):
        self.committed += 1

    async def refresh(self, *_a, **_kw):
        return None


@contextmanager
def _approve_patches(db, *, carmen_result, carmen_side_effect=None, tax_note=None):
    post = AsyncMock(return_value=carmen_result, side_effect=carmen_side_effect)
    tax = AsyncMock(return_value=tax_note)
    mark = AsyncMock()
    # The status the ledger row had when the card was stamped — `_finish` must come first.
    stamped_after: list[str] = []
    stamp = AsyncMock(side_effect=lambda *a, **k: stamped_after.append(db.row.status))
    with (
        _patch_sessions(_session_factory(db)),
        patch.object(ingest.es, "get_settings", AsyncMock(return_value=MagicMock())),
        patch.object(
            ingest.credential, "posting_target", AsyncMock(return_value=("bu-tok", "https://bu"))
        ),
        patch.object(review, "get_accounting_config", AsyncMock(return_value=_config())),
        patch.object(review, "build_gljv_payload", MagicMock(return_value={"JvhSeq": -1})),
        patch.object(review.carmen, "post_gljv", post),
        patch.object(review, "_post_input_tax", tax),
        patch.object(review, "_mark_submitted", mark),
        patch.object(review, "_stamp_input_tax", stamp),
    ):
        yield SimpleNamespace(
            post=post, tax=tax, mark=mark, stamp=stamp, stamped_after=stamped_after
        )


@pytest.mark.asyncio
async def test_approve_posts_under_the_bus_credential_not_the_reviewers():
    """The JV belongs to the business unit, not to whoever happened to open the queue.

    This is why approve cannot go through routers/carmen.py:proxy_gljv, which reads
    session.carmen_token — an ingested document posted that way would be attributed to a
    colleague who merely clicked a button.
    """
    row = _pending_row()
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-77"}) as p:
        out = await review.approve_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="u-reviewer",
            reviewer_name="somchai",
            extracted=_extracted(id=str(uuid4())),
            rows=[{"dept": "GEN", "acc": "1010", "debit": 0, "credit": 1000.0}],
        )

    assert out["jv_no"] == "JV-77"
    assert p.post.await_args.args[1] == "bu-tok"
    assert row.status == "posted"
    assert row.jv_no == "JV-77"
    # Terminal, so the extracted line items go.
    assert row.review_payload is None
    assert row.reviewed_by == "u-reviewer"
    # The name is stored, not resolved later: tenant_lookup.username_map reads
    # ocr_sessions, which is scrubbed at 90 days, so the usual route would decay this
    # audit row into a raw UUID.
    assert row.reviewed_by_name == "somchai"
    p.mark.assert_awaited_once()
    # The card gets the sums and the filing, credited to the reviewer (CA-111).
    assert p.stamp.await_args.kwargs == {"filed": True, "by": "u-reviewer"}
    assert p.stamped_after == ["posted"]


@pytest.mark.asyncio
async def test_approving_your_own_review_rings_no_bell():
    """The reviewer is the one who just posted this — a `document_posted` notification
    for them would only restate what they watched happen on screen. `_run_document`'s own
    unattended success path still rings it (see `test_happy_path_posts_and_records_ledger`);
    only the human-driven path is silenced."""
    row = _pending_row()
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-77"}):
        await review.approve_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="u-reviewer",
            extracted=_extracted(id=str(uuid4())),
            rows=[{"dept": "GEN", "acc": "1010", "debit": 0, "credit": 1000.0}],
        )
    assert [o for o in db.added if isinstance(o, UserNotification)] == []


@pytest.mark.asyncio
async def test_approve_posts_the_rows_the_reviewer_saw():
    """Rebuilding rows server-side would risk posting something other than what was on
    screen when the button was pressed — the one thing an approval must never do."""
    row = _pending_row()
    db = _ReviewDB(row)
    edited = [{"dept": "OPS", "acc": "9999", "debit": 42.0, "credit": 0}]
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-1"}):
        with patch.object(review, "build_gljv_payload", MagicMock(return_value={})) as build:
            await review.approve_document(
                row.id,
                tenant_id=str(row.tenant_id),
                reviewer="u",
                extracted=_extracted(),
                rows=edited,
            )
    assert build.call_args.args[0] == edited


@pytest.mark.asyncio
async def test_approve_refuses_a_line_with_money_and_no_account():
    """The screen blocks this; the API must too. Carmen would refuse it only after the
    post, as `carmen_rejected`, with nothing saying which line lacked a code (2026-10-05
    end-to-end run, F-3). A display-only zero leg with no account is not a problem."""
    row = _pending_row()
    db = _ReviewDB(row)
    rows = [
        {"dept": "GEN", "acc": "", "desc": "บัตรเครดิต/เดบิต", "debit": 0, "credit": 25091.0},
        {"dept": "GEN", "acc": "", "desc": "Bank Account", "debit": 0, "credit": 0},
    ]
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-1"}) as p:
        with pytest.raises(ValidationError, match="บัตรเครดิต/เดบิต$"):
            await review.approve_document(
                row.id,
                tenant_id=str(row.tenant_id),
                reviewer="u",
                extracted=_extracted(),
                rows=rows,
            )
    p.post.assert_not_awaited()
    assert row.status == "pending_review"  # still the reviewer's to fix and approve


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("branch_no", "expected"),
    [("00012", "00012"), (None, "00000")],
)
async def test_input_tax_files_the_branch_off_the_document(branch_no, expected):
    """The branch printed on the statement, with the BU config only as fallback.

    The review screen shows this field and lets a reviewer correct it — the edit travels
    in `extracted`, so reading the config here instead made that input theatre.
    """
    build = MagicMock(return_value=(None, None))
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(pipeline, "build_input_tax_payload", build),
        patch.object(pipeline, "get_tax_profiles", AsyncMock(return_value={})),
    ):
        await pipeline._post_input_tax(
            _extracted(branch_no=branch_no),
            bank_code=None,
            config=_config(branch="00000"),
            carmen_token="tok",
        )
    assert build.call_args.kwargs["branch"] == expected


@pytest.mark.asyncio
async def test_a_second_approve_finds_nothing_to_approve():
    """Two reviewers in one BU with the queue open is the expected case — the bell
    notification has no user to address, so it goes to everyone. Whoever comes second
    must find a row that is no longer pending rather than post the same JV twice."""
    row = _pending_row(status="posted")
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0}) as p, pytest.raises(ConflictError):
        await review.approve_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="u",
            extracted=_extracted(),
            rows=[],
        )
    p.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_approving_someone_elses_document_is_a_not_found():
    """A 403 would confirm the row exists. For the one path that returns and posts
    extracted line items, "is this yours" must not leak whether it is anyone's."""
    db = _ReviewDB(None, tenant=SimpleNamespace(id=uuid4()))
    with _approve_patches(db, carmen_result={"Code": 0}), pytest.raises(NotFoundError):
        await review.approve_document(
            uuid4(),
            tenant_id=str(uuid4()),
            reviewer="u",
            extracted=_extracted(),
            rows=[],
        )


@pytest.mark.asyncio
async def test_a_rejected_jv_leaves_the_document_reviewable():
    """The only place in this feature where a failed post is not terminal. Carmen refuses
    JVs for reasons a human standing right there can fix — a closed period, a dept code it
    does not know — so the document must survive to be corrected and resubmitted."""
    row = _pending_row()
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": -1, "UserMessage": "Period is closed"}):
        with pytest.raises(ValidationError, match="Period is closed"):
            await review.approve_document(
                row.id,
                tenant_id=str(row.tenant_id),
                reviewer="u",
                extracted=_extracted(),
                rows=[],
            )
    assert row.status == "pending_review"
    assert row.review_payload is not None
    # ...and approvable again at once: the claim went back with it.
    assert row.posting_started_at is None


@pytest.mark.asyncio
async def test_a_live_claim_turns_a_second_approve_away():
    """DEF-1 (2026-09-24 QA). The claim is taken before Carmen is called and lives in the
    row, so a second reviewer arriving mid-post gets a 409 instead of a second JV."""
    row = _pending_row(posting_started_at=datetime.now(UTC))
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0}) as p:
        with pytest.raises(ConflictError, match="posting this document right now"):
            await review.approve_document(
                row.id, tenant_id=str(row.tenant_id), reviewer="u", extracted=_extracted(), rows=[]
            )
    p.post.assert_not_awaited()
    assert row.status == "pending_review"


@pytest.mark.asyncio
async def test_a_claim_older_than_its_ttl_can_be_retaken():
    """A process that died mid-post must not strand the document: its claim expires."""
    stale = datetime.now(UTC) - review.POSTING_CLAIM_TTL - timedelta(seconds=1)
    row = _pending_row(posting_started_at=stale)
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-1"}) as p:
        out = await review.approve_document(
            row.id, tenant_id=str(row.tenant_id), reviewer="u", extracted=_extracted(), rows=[]
        )
    assert out["jv_no"] == "JV-1"
    p.post.assert_awaited_once()
    assert row.status == "posted"
    assert row.posting_started_at is None


@pytest.mark.asyncio
async def test_an_unreachable_carmen_gives_the_claim_back():
    """Transport failure: the JV's fate is unknown and the reviewer is told to check, but
    the document must not stay locked for five minutes while they do."""
    row = _pending_row()
    db = _ReviewDB(row)
    boom = CarmenAPIError(504, "timeout")
    with _approve_patches(db, carmen_result=None, carmen_side_effect=boom):
        with pytest.raises(CarmenServiceError):
            await review.approve_document(
                row.id, tenant_id=str(row.tenant_id), reviewer="u", extracted=_extracted(), rows=[]
            )
    assert row.status == "pending_review"
    assert row.posting_started_at is None


@pytest.mark.asyncio
async def test_reject_cannot_land_while_an_approve_is_posting():
    """A reject racing an approve must not mark rejected a JV that is going into Carmen."""
    row = _pending_row(posting_started_at=datetime.now(UTC))
    db = _ReviewDB(row)
    with _patch_sessions(_session_factory(db)):
        with pytest.raises(ConflictError):
            await review.reject_document(row.id, tenant_id=str(row.tenant_id), reviewer="u")
    assert row.status == "pending_review"


@pytest.mark.asyncio
async def test_carmen_going_dark_tells_the_reviewer_to_check_before_retrying():
    """A transport failure leaves the JV's fate genuinely unknown, and `submitted_at` is
    stamped on success only — so nothing on our side can tell them. A reviewer told just
    "failed" presses the button again, and if the first call landed the statement posts
    twice."""
    row = _pending_row()
    db = _ReviewDB(row)
    with _approve_patches(
        db, carmen_result=None, carmen_side_effect=CarmenAPIError(502, "upstream timeout")
    ):
        with pytest.raises(CarmenServiceError, match="Check whether the JV posted"):
            await review.approve_document(
                row.id,
                tenant_id=str(row.tenant_id),
                reviewer="u",
                extracted=_extracted(),
                rows=[],
            )
    assert row.status == "pending_review"


@pytest.mark.asyncio
async def test_input_tax_can_be_declined_without_blocking_the_jv():
    """Unchecking the box means "not now". The machine path has no such choice and always
    attempts it. Since CA-111 the card still gets its sums, unfiled, so the queue row owes
    the record and offers to file it — or to mark it keyed by hand."""
    row = _pending_row()
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-2"}) as p:
        await review.approve_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="u",
            extracted=_extracted(),
            rows=[],
            post_input_tax_record=False,
        )
    p.tax.assert_not_awaited()
    assert row.status == "posted"
    assert p.stamp.await_args.kwargs["filed"] is False


@pytest.mark.asyncio
async def test_a_failed_input_tax_still_leaves_the_document_posted():
    """The JV is in Carmen's books and there is no rollback, so the VAT becomes a separate
    errand rather than a failure of this one. Inventing a `partially_posted` status would
    create a state with no valid next action."""
    row = _pending_row()
    db = _ReviewDB(row)
    note = "Input tax not recorded: profile missing"
    with _approve_patches(
        db, carmen_result={"Code": 0, "InternalMessage": "JV-3"}, tax_note=note
    ) as p:
        out = await review.approve_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="u",
            extracted=_extracted(),
            rows=[],
        )
    assert out["tax_note"] == note
    assert row.status == "posted"
    assert row.error_message == note
    # Owed, so the row can file it later once the reason is fixed (CA-111).
    assert p.stamp.await_args.kwargs["filed"] is False


@pytest.mark.asyncio
async def test_reject_is_terminal_and_never_refunds():
    """Decision-log #17: the charge follows the vision call, not the outcome. Refunding a
    reviewer's judgement would make the two pipelines disagree about cost again."""
    row = _pending_row()
    db = _ReviewDB(row)
    refund = AsyncMock()
    with (
        _patch_sessions(_session_factory(db)),
        patch.object(pipeline, "refund_document", refund),
    ):
        await review.reject_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="u-rev",
            reviewer_name="somchai",
            reason="  wrong company  ",
        )

    assert row.status == "rejected"
    assert row.reason_code == "rejected_by_reviewer"
    assert row.error_message == "wrong company"
    assert row.review_payload is None
    assert row.reviewed_by == "u-rev"
    assert row.reviewed_by_name == "somchai"
    refund.assert_not_awaited()


@pytest.mark.asyncio
async def test_reject_without_a_reason_stores_none_not_an_empty_string():
    """The reason is optional. An empty string in error_message would render as a blank
    quote on #/admin/email, which reads as a reason nobody can see."""
    row = _pending_row()
    db = _ReviewDB(row)
    with _patch_sessions(_session_factory(db)):
        await review.reject_document(
            row.id, tenant_id=str(row.tenant_id), reviewer="u", reason="   "
        )
    assert row.error_message is None


# ── One bell row per BU, kept current rather than duplicated ──────────────────


@pytest.mark.asyncio
async def test_a_batch_of_parked_documents_raises_one_notification():
    """A bank sending a twenty-attachment zip would otherwise bury every other
    notification the customer has. One row per BU, carrying the queue's true count."""
    db = _FakeDB(scalar=[20, 0, None])  # pending, blocked, no existing unread row
    tenant = str(uuid4())
    with _patch_sessions(_session_factory(db)):
        await ingest._notify_pending({tenant: 20})

    assert len(db.added) == 1
    row = db.added[0]
    assert row.type == "document_pending_review"
    assert row.payload == {"pending": 20, "key": "queue"}
    assert str(row.tenant_id) == tenant


@pytest.mark.asyncio
async def test_each_bu_in_one_poll_is_told_separately():
    """The mailbox is shared; the queues are not."""
    db = _FakeDB(scalar=[2, 0, None, 1, 0, None])
    a, b = str(uuid4()), str(uuid4())
    with _patch_sessions(_session_factory(db)):
        await ingest._notify_pending({a: 2, b: 1})
    assert sorted(r.payload["pending"] for r in db.added) == [1, 2]


@pytest.mark.asyncio
async def test_a_queue_holding_blocked_documents_says_so_in_the_same_row():
    """A parked failure must not go silent — but it no longer gets a row of its own. It
    rides in the same "waiting for review" row the count already carries, so a dead
    credential failing every document of the BU still shows as one line, not two."""
    db = _FakeDB(scalar=[20, 7, None])
    tenant = str(uuid4())
    with _patch_sessions(_session_factory(db)):
        await ingest._notify_pending({tenant: 20})

    assert [r.type for r in db.added] == ["document_pending_review"]
    assert db.added[0].payload == {"pending": 20, "blocked": 7, "key": "queue"}


@pytest.mark.asyncio
async def test_a_queue_of_ordinary_parked_documents_is_not_blocked():
    """`reason_code IS NOT NULL` is the whole distinction. Twenty statements waiting for an
    OK are not a problem, and calling them blocked would make the word worthless."""
    db = _FakeDB(scalar=[20, 0, None])
    with _patch_sessions(_session_factory(db)):
        await ingest._notify_pending({str(uuid4()): 20})
    assert "blocked" not in db.added[0].payload


@pytest.mark.asyncio
async def test_an_unread_row_is_updated_in_place_not_duplicated():
    """A customer who hasn't opened the bell across two polls sees one row with the
    current total, not two rows they have to add up themselves."""
    tenant = uuid4()
    existing = UserNotification(
        id=uuid4(),
        tenant_id=tenant,
        type="document_pending_review",
        payload={"pending": 5, "key": "queue"},
        read_at=None,
        created_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    db = _FakeDB(scalar=[8, 0, existing])
    with _patch_sessions(_session_factory(db)):
        await ingest._notify_pending({str(tenant): 3})

    assert db.added == []  # folded into `existing`, not a new row
    assert existing.payload == {"pending": 8, "key": "queue"}
    assert existing.created_at > datetime(2020, 1, 1, tzinfo=UTC)


@pytest.mark.asyncio
async def test_a_poll_that_parked_nothing_writes_no_notification():
    """Every ten minutes, for every BU on auto-post. A bell that cries "0 documents"
    is one the customer stops opening."""
    db = _FakeDB()
    with _patch_sessions(_session_factory(db)):
        await ingest._notify_pending({})
    assert db.added == []


@pytest.mark.asyncio
async def test_a_failed_notification_never_fails_the_poll():
    """The documents are parked either way. Raising here would turn a successful poll
    into a FAILED job_run and hand the mail back for a bell row."""
    broken = MagicMock(side_effect=RuntimeError("bell is down"))
    with (
        _patch_sessions(_session_factory(_FakeDB())),
        patch.object(ingest.notification_service, "notify", broken),
    ):
        await ingest._notify_pending({str(uuid4()): 1})  # must not raise


@pytest.mark.asyncio
async def test_the_reviewers_name_is_stored_not_looked_up_later():
    """Every other table here keeps only carmen_user_id and resolves the name through
    tenant_lookup.username_map, which reads ocr_sessions — scrubbed at 90 days, after
    which its own docstring says ids "fall back to the raw id".

    Fine for a usage chart. Not fine for the record of who approved a journal entry: ask
    in a year and it would answer with a UUID. The id stays the identity; the name is
    copied off the session at decision time so it cannot decay.
    """
    row = _pending_row()
    db = _ReviewDB(row)
    with _approve_patches(db, carmen_result={"Code": 0, "InternalMessage": "JV-5"}):
        await review.approve_document(
            row.id,
            tenant_id=str(row.tenant_id),
            reviewer="e6942437-7db5-4895-96e5-b300161dc2b2",
            reviewer_name="somchai",
            extracted=_extracted(),
            rows=[],
        )
    assert row.reviewed_by == "e6942437-7db5-4895-96e5-b300161dc2b2"
    assert row.reviewed_by_name == "somchai"


@pytest.mark.asyncio
async def test_a_session_with_no_display_name_still_records_the_id():
    """`username` is nullable on ocr_sessions, so it can be absent. Losing the audit row
    entirely because the name was missing would be the worse failure."""
    row = _pending_row()
    db = _ReviewDB(row)
    with _patch_sessions(_session_factory(db)):
        await review.reject_document(
            row.id, tenant_id=str(row.tenant_id), reviewer="u-1", reviewer_name=None
        )
    assert row.reviewed_by == "u-1"
    assert row.reviewed_by_name is None
    assert row.status == "rejected"


@pytest.mark.asyncio
async def test_release_retries_before_giving_up_on_the_claim():
    """One transient DB error must not leave the claim behind: a row that stays reads
    'already handled' for ever and the held document is lost."""
    row = object()
    db = AsyncMock()
    db.get = AsyncMock(side_effect=[RuntimeError("db down"), row])
    db.delete = AsyncMock()
    db.commit = AsyncMock()
    with _patch_sessions(_session_factory(db)):
        await ledger._release(uuid4())
    db.delete.assert_awaited_once_with(row)
    db.commit.assert_awaited_once()
