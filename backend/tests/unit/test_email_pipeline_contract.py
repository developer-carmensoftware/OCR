"""What one email document's run does to everything outside it.

`test_email_ingest_pipeline.py` and `test_ar_ingest_pipeline.py` pin which way a document
goes. These pin what goes with it: whose config and queue are read, which pool a failed read
is given back to, what the ledger row says about a document that stopped, and the exact body
and token Carmen is sent. A wrong tenant, token or document number in any of those changes no
outcome, so a test that checks the outcome alone cannot see it.
"""

import inspect
from unittest.mock import AsyncMock, patch

import pytest

from app.constants import DocType, PostType
from app.exceptions import InsufficientCredits, ModuleDisabled
from app.models.billing import UserNotification
from app.models.orm import OCRTask
from app.models.schemas.ocr import ExtractedDetailRow
from app.services.credit_card.accounting_config import get_accounting_config
from app.services.credit_card.extraction import finalize_extraction, mark_task_failed
from app.services.credit_card.ocr import extract_stateless
from app.services.email_automation import credential, ingest, ingest_settings, ledger, pipeline
from app.services.shared.carmen import CarmenAPIError
from app.services.shared.task import create_task
from tests.unit.test_ar_ingest_pipeline import (
    AR_FILE,
    AR_MAPS,
    AR_RULE,
    AR_TAX_SUMMARY,
    _ar_extracted,
    _ar_mappings_dict,
    _csv,
    _kbank_fee_invoice,
    _run_ar,
    _run_kbank_fee,
)
from tests.unit.test_email_ingest_pipeline import (
    TENANT_ID,
    _config,
    _extracted,
    _FakeDB,
    _run,
)

POSTED = {"Code": 0, "InternalMessage": "JV-1"}


def _asked(mock: AsyncMock, func) -> dict:
    """What a collaborator was called with, by parameter name, however it was passed."""
    call = mock.await_args
    bound = inspect.signature(func).bind(*call.args, **call.kwargs)
    bound.apply_defaults()
    return dict(bound.arguments)


async def _run_fee(db, **kw):
    kw.setdefault("extracted", _extracted())
    kw.setdefault("config", _config())
    kw.setdefault("carmen_result", POSTED)
    return await _run(db, **kw)


def _mastercard(**over) -> ExtractedDetailRow:
    line = dict(transaction="Mastercard", pay_amt="500.00", commis_amt="15.00", tax_amt="1.05")
    return ExtractedDetailRow(**{**line, "total": "483.95", **over})


# Before the charge


@pytest.mark.parametrize(
    ("people", "named"),
    [
        ("Stranger <who@elsewhere.com>, ap@hotel.com", "who@elsewhere.com, ap@hotel.com"),
        (", ".join(f"p{i}@x.com" for i in range(7)), ", ".join(f"p{i}@x.com" for i in range(5))),
        ("", "no readable address"),
    ],
    ids=["all of them", "the first five", "none to name"],
)
async def test_a_refused_sender_is_told_which_addresses_the_mail_carried(people, named):
    """A typo in a registered address is only visible beside the address that did arrive. The
    file matches no rule either: the sender is the coarser question and is answered first."""
    db = _FakeDB()
    outcome, _ = await _run_fee(
        db, filename="logo.png", owner_emails=["accounts@hotel.com"], people=people
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "sender_not_allowed"
    assert db.added[0].error_message.endswith(f"this mail carries {named}")


async def test_a_registered_address_anywhere_on_the_mail_lets_it_in():
    outcome, _ = await _run_fee(
        _FakeDB(),
        owner_emails=["accounts@hotel.com"],
        people="bank@ktc.co.th, Accounts <Accounts@Hotel.com>",
    )
    assert outcome == "posted"


async def test_a_settlement_rule_stored_without_a_bank_stops_before_the_charge():
    """`PUT /carmen/settings` refuses such a rule. One stored some other way reaches this gate
    through any file that is not one of KBANK's own two."""
    db = _FakeDB()
    outcome, p = await _run_fee(
        db, rules=[{"doc_type": DocType.AR_RECONCILE, "filename_patterns": [".jpg"]}]
    )
    assert outcome == "skipped"
    assert db.added[0].reason_code == "ar_reconcile_disabled"
    assert db.added[0].bank_code is None
    p.consume_document.assert_not_awaited()


@pytest.mark.parametrize(
    ("rule_banks", "expected"), [(["BBL"], "BBL"), (["BBL", "SCB"], None)], ids=["one", "two"]
)
@pytest.mark.parametrize(
    "stop",
    [
        {"open_side_effect": pipeline._Skip("wrong_pdf_password", "locked")},
        {"extract_side_effect": RuntimeError("openrouter unreachable")},
    ],
    ids=["never opened", "never read"],
)
async def test_an_unread_document_names_the_bank_only_when_one_rule_claims_it(
    stop, rule_banks, expected
):
    """Several BUs failing on one bank at once is the early warning that the bank changed its
    form, and it cannot be counted from rows that forgot the bank."""
    db = _FakeDB()
    rules = [{"bank_code": b, "filename_patterns": [".jpg"]} for b in rule_banks]
    await _run_fee(db, rules=rules, **stop)
    assert db.added[0].bank_code == expected


@pytest.mark.parametrize(
    ("blob", "outcome", "charges"),
    [(b"a text file", "skipped", 0), (b"\xff\xd8\xff" + bytes(20), "posted", 1)],
    ids=["not the image it claims", "a real jpeg"],
)
async def test_only_a_file_that_opens_is_charged_for(blob, outcome, charges):
    db = _FakeDB()
    got, p = await _run_fee(db, blob=blob, open_side_effect=pipeline._open_or_fail)
    assert got == outcome
    assert p.consume_document.await_count == charges


async def test_a_file_no_password_opens_rings_the_bell():
    """Only the customer can fix it, and it parks nothing: silent, it reads as a poll that
    never ran."""
    db = _FakeDB()
    locked = pipeline._Skip("wrong_pdf_password", "None of the saved passwords opened it")
    outcome, _ = await _run_fee(db, open_side_effect=locked)
    assert outcome == "skipped"
    assert [o.type for o in db.added if isinstance(o, UserNotification)] == ["document_blocked"]


@pytest.mark.parametrize("run", [_run_fee, _run_ar], ids=["fee invoice", "settlement report"])
async def test_switching_the_card_module_off_hands_both_documents_back_uncharged(run):
    """One switch for both: a settlement report is part of the credit-card module
    (decision-log #29), whatever id its cost is reported under."""

    async def gate(module_id):
        if module_id == "credit_card_ocr":
            raise ModuleDisabled(module_id)

    db, consume, release = _FakeDB(), AsyncMock(), AsyncMock()
    with patch.object(ingest, "_release", release), pytest.raises(ModuleDisabled):
        await run(db, assert_module_enabled=AsyncMock(side_effect=gate), consume_document=consume)
    consume.assert_not_awaited()
    release.assert_awaited_once_with(db.added[0].id)
    assert db.added[0].status == "received"  # no verdict on a document nothing is wrong with


async def test_running_out_of_documents_hands_the_mail_back_unread():
    db, start_task, release = _FakeDB(), AsyncMock(), AsyncMock()
    broke = AsyncMock(side_effect=InsufficientCredits(TENANT_ID))
    with patch.object(ingest, "_release", release), pytest.raises(InsufficientCredits):
        await _run_fee(db, consume_document=broke, create_task=start_task)
    start_task.assert_not_awaited()
    release.assert_awaited_once_with(db.added[0].id)
    assert db.added[0].status == "received"


# The settlement report's rule


async def _run_settlement(db, post_type_for, **kw):
    """The settlement path with the grouping lookup real, down to the service that reads it."""
    kw = {
        "extracted": _ar_extracted(),
        "config": _config(mappings=_ar_mappings_dict()),
        "carmen_result": POSTED,
        "tax_summary": AR_TAX_SUMMARY,
        "rules": [{**AR_RULE[0], "bank_code": "kbank"}],  # case is not a different bank
        **kw,
    }
    with patch.object(pipeline.ar_svc, "post_type_for", post_type_for):
        return await _run(db, filename=AR_FILE, **kw)


async def test_a_settlement_report_groups_the_way_this_bu_saved_for_this_bank():
    async def saved(_db, tenant_id, bank_code):
        ours = (tenant_id, bank_code) == (TENANT_ID, "KBANK")
        return PostType.SUMMARY if ours else PostType.DETAIL

    db = _FakeDB()
    outcome, p = await _run_settlement(db, saved)
    assert outcome == "posted"  # only the summary keys are mapped
    assert db.added[0].bank_code == "KBANK"
    assert _asked(p.extract, extract_stateless)["bank_code"] == "KBANK"


async def test_a_failed_grouping_lookup_costs_nothing():
    db = _FakeDB()
    outcome, p = await _run_settlement(db, AsyncMock(side_effect=RuntimeError("db blip")))
    assert outcome == "failed"
    assert db.added[0].bank_code == "KBANK"
    p.consume_document.assert_not_awaited()


# The charge, the task and the refund


@pytest.mark.parametrize(
    ("run", "charged", "module_id", "charged_docs"),
    [
        (_run_fee, "credit", "credit_card_ocr", 1),
        (_run_ar, "subscription", "cc_ar_reconcile", 1),
        (_run_fee, None, "credit_card_ocr", 0),
    ],
    ids=["fee invoice", "settlement report", "charge failed open"],
)
async def test_the_task_says_whose_document_it_was_and_what_it_cost(
    run, charged, module_id, charged_docs
):
    """`ocr_tasks` is the only record of what a scan cost: a subscription writes no ledger row."""
    db = _FakeDB()
    await run(
        db,
        create_task=AsyncMock(side_effect=create_task),
        consume_document=AsyncMock(return_value=charged),
    )
    (task,) = [o for o in db.added if isinstance(o, OCRTask)]
    assert (task.tenant_id, task.module_id, task.charged_docs) == (
        TENANT_ID,
        module_id,
        charged_docs,
    )
    assert task.original_filename == db.added[0].attachment
    assert db.added[0].task_id == task.id


@pytest.mark.parametrize("pool", ["credit", "subscription"])
@pytest.mark.parametrize(
    ("step", "has_task", "bank"),
    [
        ("create_task", False, "BBL"),
        ("extract", True, "BBL"),
        # The page had been read by then, so the row names the page's own bank, not the rule's.
        ("finalize_extraction", True, "KTC"),
    ],
)
async def test_a_document_that_could_not_be_read_is_given_back(step, has_task, bank, pool):
    """Wherever the read dies: one refund, to the pool it came from, and nothing to review."""
    db, boom = _FakeDB(), RuntimeError("boom")
    outcome, p = await _run_fee(
        db,
        rules=[{"bank_code": "BBL", "filename_patterns": [".jpg"]}],
        consume_document=AsyncMock(return_value=pool),
        **{step: AsyncMock(side_effect=boom)},
    )
    row = db.added[0]
    assert outcome == row.status == "failed"
    p.refund_document.assert_awaited_once_with(pool)
    assert (row.reason_code, row.error_message) == ("unreadable_document", "RuntimeError: boom")
    assert (row.bank_code, row.doc_no, row.review_payload) == (bank, None, None)
    assert bool(row.task_id) is has_task
    if has_task:
        assert _asked(p.mark_task_failed, mark_task_failed) == {
            "task_id": str(row.task_id),
            "exc": boom,
        }
    else:
        p.mark_task_failed.assert_not_awaited()


async def test_a_charge_that_failed_open_gives_nothing_back():
    _, p = await _run_fee(
        _FakeDB(),
        consume_document=AsyncMock(return_value=None),
        extract_side_effect=RuntimeError("openrouter unreachable"),
    )
    assert [c.args for c in p.refund_document.await_args_list if c.args != (None,)] == []


@pytest.mark.parametrize(
    ("auto_post", "outcome"), [(True, "skipped"), (False, "pending_review")], ids=["refused", "ok"]
)
async def test_an_uncharged_read_parks_only_at_the_ordinary_fork(auto_post, outcome):
    """`skipped` is the ledger's word for free. A document whose charge failed open cost
    nothing, so a refusal files it there and drops the reading."""
    db = _FakeDB()
    got, _ = await _run_fee(
        db,
        auto_post=auto_post,
        consume_document=AsyncMock(return_value=None),
        carmen_result={"Code": 1, "UserMessage": "Period closed"},
    )
    assert got == db.added[0].status == outcome
    assert (db.added[0].review_payload is None) is (outcome == "skipped")


# What the reading is made from, and what it is checked against


@pytest.mark.parametrize(
    ("run", "bank", "asked_bank", "doc_type", "pages"),
    [
        (_run_fee, "KTC", None, DocType.FEE_INVOICE, None),
        (_run_ar, "KBANK", "KBANK", DocType.AR_RECONCILE, [-1]),
    ],
    ids=["fee invoice", "settlement report"],
)
async def test_the_model_reads_this_file_and_the_card_is_filed_for_this_bu(
    run, bank, asked_bank, doc_type, pages
):
    db = _FakeDB()
    _, p = await run(db, blob=b"the bytes", open_password="s3cret")
    row = db.added[0]
    read = _asked(p.extract, extract_stateless)
    assert read == {
        "file_bytes": b"the bytes",
        "original_filename": row.attachment,
        "bank_code": asked_bank,
        "hints": None,
        "task_id": str(row.task_id),
        "pdf_password": "s3cret",
        "doc_type": doc_type,
        "page_indexes": pages,
    }
    assert _asked(p.finalize_extraction, finalize_extraction) == {
        "extracted": p.extracted,
        "task_id": str(row.task_id),
        "tenant_id": TENANT_ID,
        "bank_code": bank,
        "carmen_user_id": None,
        "doc_type": doc_type,
        "original_filename": row.attachment,
    }


async def test_every_lookup_is_about_this_bu_and_this_document():
    """Ask any of these about another BU, bank or number and a duplicate posts twice or another
    BU's accounts are used, with nothing downstream able to notice."""
    db, pending = _FakeDB(), AsyncMock(return_value=False)
    with patch.object(pipeline, "_already_pending", pending):
        _, p = await _run_fee(db)
    assert _asked(pending, ledger._already_pending) == {
        "tenant_id": TENANT_ID,
        "bank_code": "KTC",
        "doc_no": "INV-001",
        "doc_type": DocType.FEE_INVOICE,
    }
    assert _asked(p.get_accounting_config, get_accounting_config) == {
        "db": db,
        "tenant_id": TENANT_ID,
        "bank_code": "KTC",
        "with_version": False,
    }
    assert _asked(p.foreign_tax_id, ingest_settings.foreign_tax_id) == {
        "db": db,
        "tax_ids": ["1234567890123"],
        "tenant_id": TENANT_ID,
    }
    assert _asked(p.possibly_posted, ledger._possibly_posted) == {
        "tenant_id": TENANT_ID,
        "doc_no": "INV-001",
        "doc_date": "15/01/2026",
    }


async def test_a_settlement_report_is_only_a_copy_of_another_settlement_report():
    """KBANK prints one number on both of its documents."""
    pending = AsyncMock(return_value=False)
    with patch.object(pipeline, "_already_pending", pending):
        await _run_ar(_FakeDB())
    assert _asked(pending, ledger._already_pending)["doc_type"] == DocType.AR_RECONCILE


async def test_a_queued_twin_is_named_on_the_row_before_any_ai_is_paid_for():
    db = _FakeDB()
    with patch.object(pipeline, "_already_pending", AsyncMock(return_value=True)):
        _, p = await _run_fee(db, config=_config(mappings={}))
    row = db.added[0]
    assert (row.bank_code, row.doc_no) == ("KTC", "INV-001")
    assert row.error_message == "A copy is already waiting for review"
    assert row.task_id
    p.suggest.assert_not_awaited()


# KBANK's tax summary CSV


def _warnings(db) -> list[tuple]:
    payload = db.added[0].review_payload
    return [(w["code"], w["params"]) for w in payload["extracted"]["warnings"]]


@pytest.mark.parametrize(
    ("run", "tax_summary"),
    [
        (_run_kbank_fee, _csv(tax_invoice_no="OTHER")),
        (_run_ar, {k: {**v, "tax_invoice_no": "OTHER"} for k, v in AR_TAX_SUMMARY.items()}),
    ],
    ids=["tax invoice", "settlement report"],
)
async def test_a_csv_naming_another_invoice_is_a_warning(run, tax_summary):
    db = _FakeDB()
    outcome, _ = await run(db, tax_summary=tax_summary)
    assert outcome == "pending_review"
    assert _warnings(db) == [
        ("csvTaxInvoiceMismatch", {"csv": "OTHER", "report": "210726E00035291"})
    ]


async def test_the_tax_invoices_fee_and_vat_are_summed_over_its_lines():
    """Fee and VAT, never the net: an invoice's total is fee + VAT, the CSV's is what was paid."""
    db = _FakeDB()
    lines = [*_extracted().details, _mastercard(transaction="Visa")]
    await _run_kbank_fee(
        db, extracted=_kbank_fee_invoice(details=lines), tax_summary=_csv(fee="9.99", vat="9.99")
    )
    assert _warnings(db) == [
        ("csvFeeMismatch", {"csv": "9.99", "report": "45.00"}),
        ("csvVatMismatch", {"csv": "9.99", "report": "3.15"}),
    ]


async def test_another_banks_invoice_is_never_checked_against_kbanks_csv():
    outcome, p = await _run_fee(
        _FakeDB(), extracted=_extracted(merchant_id="451005282039001"), tax_summary=_csv(fee="9.99")
    )
    assert outcome == "posted"
    assert _asked(p.foreign_tax_id, ingest_settings.foreign_tax_id)["tax_ids"] == ["1234567890123"]


async def test_the_merchant_on_the_page_outranks_the_one_in_the_filename():
    db = _FakeDB()
    page = {"999888777": {"tax_id": "0111111111111", "vat": "9.99"}}
    outcome, p = await _run_kbank_fee(
        db,
        extracted=_extracted(
            bank_name="KBANK", bank_company_name="KASIKORNBANK", merchant_id="'999-888-777 "
        ),
        tax_summary={**_csv(tax_invoice_no="INV-001"), **page},
    )
    assert outcome == "pending_review"
    assert _warnings(db) == [("csvVatMismatch", {"csv": "9.99", "report": "2.10"})]
    tax_ids = _asked(p.foreign_tax_id, ingest_settings.foreign_tax_id)["tax_ids"]
    assert tax_ids == ["1234567890123", "0111111111111"]


@pytest.mark.parametrize(
    ("run", "tax_summary", "flags"),
    [
        (_run_kbank_fee, _csv(tax_id="", vat="9.99"), ["warnings"]),
        (
            _run_ar,
            {"451005282039001": {"tax_id": "", "vat": "9.99"}},
            ["tin_unverified", "warnings"],
        ),
    ],
    ids=["tax invoice", "settlement report"],
)
async def test_a_csv_row_with_no_tax_id_still_checks_the_figures(run, tax_summary, flags):
    """Only the settlement report is `tin_unverified` for it: the tax invoice prints its own."""
    db = _FakeDB()
    await run(db, tax_summary=tax_summary)
    assert db.added[0].review_payload["flags"] == flags
    assert [code for code, _ in _warnings(db)] == ["csvVatMismatch"]


async def test_a_csv_without_this_merchant_costs_the_tax_invoice_nothing():
    outcome, _ = await _run_kbank_fee(
        _FakeDB(), tax_summary={"999999999999999": {"tax_id": "0835553001610", "vat": "9.99"}}
    )
    assert outcome == "posted"


# Mapping


async def test_the_ai_is_asked_only_for_what_this_bu_never_mapped():
    """And what it could not answer stays named as a gap beside what it could."""
    db = _FakeDB()
    lines = [*_extracted().details, _mastercard(), _mastercard(transaction="JCB")]
    guess = {"Mastercard": {"dept": "GEN", "acc": "1130M"}}
    _, p = await _run_fee(db, extracted=_extracted(details=lines), suggested=guess)
    assert _asked(p.suggest, pipeline._suggest_missing_mappings) == {
        "missing": ["Mastercard", "JCB"],
        "bank_code": "KTC",
        "carmen_token": "dev-tok",
    }
    payload = db.added[0].review_payload
    assert payload["flags"] == ["mapping_missing", "mapping_guessed"]
    assert payload["unmapped"] == ["JCB"]
    assert payload["suggested"] == guess


@pytest.mark.parametrize(
    ("run", "extracted"),
    [
        (_run_fee, _extracted(details=[ExtractedDetailRow(transaction="Visa", pay_amt="0.00")])),
        # Refunds only: every line posts to the debit side, so there is a JV and no credit.
        (_run_ar, _ar_extracted(details=[ExtractedDetailRow(transaction="VS", pay_amt="-50.00")])),
    ],
    ids=["nothing charged", "refunds only"],
)
async def test_a_document_with_nothing_to_post_waits_for_a_person(run, extracted):
    db = _FakeDB()
    outcome, p = await run(db, extracted=extracted)
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "unreadable_document"
    assert db.added[0].error_message == "Document has no postable amounts"
    p.post_gljv.assert_not_awaited()
    p.refund_document.assert_not_awaited()


# The parked row


async def test_a_refusal_leaves_everything_known_so_far_on_the_row():
    db = _FakeDB()
    guess = {"Mastercard": {"dept": "GEN", "acc": "1130M"}}
    lines = [_mastercard(), _mastercard(transaction="JCB")]
    await _run_fee(
        db, extracted=_extracted(details=lines), suggested=guess, conflict="0994000165676"
    )
    row = db.added[0]
    assert (row.status, row.bank_code, row.doc_no) == ("pending_review", "KTC", "INV-001")
    assert row.task_id
    assert row.reason_code == "tax_id_mismatch"
    assert row.error_message == "Tax ID 0994000165676 is not in this BU's register"
    assert row.review_payload["extracted"]["doc_no"] == "INV-001"
    assert {k: v for k, v in row.review_payload.items() if k != "extracted"} == {
        "flags": ["mapping_missing", "mapping_guessed"],
        "unmapped": ["JCB"],
        "guessed": ["Mastercard"],
        "suggested": guess,
        "doc_type": DocType.FEE_INVOICE,
    }


async def test_a_refused_settlement_report_keeps_its_own_flags():
    db = _FakeDB()
    await _run_ar(db, conflict="0994000165676", tax_summary={}, maps={"VS": AR_MAPS["VS"]})
    row = db.added[0]
    assert (row.reason_code, row.bank_code) == ("tax_id_mismatch", "KBANK")
    assert {k: v for k, v in row.review_payload.items() if k != "extracted"} == {
        "flags": ["mapping_missing", "tin_unverified"],
        "unmapped": ["MC", "JCB"],
        "guessed": [],
        "suggested": {},
        "doc_type": DocType.AR_RECONCILE,
    }


async def test_an_ordinary_park_keeps_its_task():
    """Approve finds the card to stamp by this id, and by nothing else."""
    db = _FakeDB()
    _, p = await _run_fee(db, auto_post=False)
    assert db.added[0].task_id == p.create_task.return_value.id


# Carmen


@pytest.mark.parametrize("rule_bank", [None, "KTC"], ids=["any bank's rule", "its own bank's rule"])
async def test_what_carmen_is_sent_for_a_fee_invoice(rule_bank):
    """The same JV whichever rule let the file in. Only a settlement report's lines are grouped,
    and grouping a fee invoice's would post it with no debit side."""
    config = _config(bank_descriptions={"KTC": "Fee {Tax_Invoice_No} on {Settlement_Date}"})
    rules = [{"bank_code": rule_bank, "filename_patterns": [".jpg"]}]
    _, p = await _run_fee(_FakeDB(), config=config, rules=rules)
    payload, token = p.post_gljv.await_args.args
    assert token == "dev-tok"
    assert payload["JvhDate"].startswith("2026-01-15")
    assert (payload["Prefix"], payload["JvhSource"]) == ("PRE", "AICCKTC")
    assert payload["Description"] == "Fee INV-001 on 15/01/2026"
    assert [
        (d["DeptCode"], d["AccCode"], d["Description"], d["DrAmount"], d["CrAmount"])
        for d in payload["Detail"]
    ] == [
        ("GEN", "1130V", "Visa", 0.0, 1000.0),
        ("GEN", "5100", "Credit card commission", 30.0, 0.0),
        ("GEN", "1150", "Input Tax", 2.1, 0.0),
        ("GEN", "1010", "Bank Account", 967.9, 0.0),
    ]


@pytest.mark.parametrize(
    ("run", "bank", "details"),
    [(_run_fee, "KTC", None), (_run_ar, "KBANK", [_ar_extracted().total_row])],
    ids=["fee invoice", "settlement report"],
)
async def test_a_posted_document_files_its_own_input_tax(run, bank, details):
    db, note = _FakeDB(), "Input tax not recorded: no active tax profile at 5.00%"
    _, p = await run(db, tax_note=note)
    row = db.added[0]
    assert _asked(p.post_input_tax, pipeline._post_input_tax) == {
        "extracted": p.extracted,
        "bank_code": bank,
        "config": p.config,
        "carmen_token": "dev-tok",
        "overrides": None,
        "details": details,
    }
    assert _asked(p.stamp_input_tax, ledger._stamp_input_tax) == {
        "tenant_id": TENANT_ID,
        "task_id": str(row.task_id),
        "extracted": p.extracted,
        "details": details,
        "filed": False,
        "by": None,
    }
    assert (row.status, row.error_message) == ("posted", note)


async def test_a_settlement_report_without_a_total_row_claims_no_input_tax():
    """`[]`, not None: None would sum the per-scheme lines, which print no VAT of their own. A
    sale and an equal refund are what balance without a total row, and so reach the post."""
    lines = [
        ExtractedDetailRow(transaction=scheme, pay_amt=amt)
        for scheme, amt in (("VS", "10.00"), ("MC", "-10.00"))
    ]
    outcome, p = await _run_ar(_FakeDB(), extracted=_ar_extracted(total_row=None, details=lines))
    assert outcome == "posted"
    assert _asked(p.post_input_tax, pipeline._post_input_tax)["details"] == []


async def test_a_crash_after_carmen_took_the_jv_never_offers_a_second_approve():
    """The JV is in the customer's books. Parking this row would hand a reviewer the button
    that posts it again."""
    db = _FakeDB()
    outcome, p = await _run_fee(
        db, post_input_tax=AsyncMock(side_effect=RuntimeError("connection reset"))
    )
    row = db.added[0]
    p.post_gljv.assert_awaited_once()
    assert outcome == row.status == "failed"
    assert row.review_payload is None
    assert (row.bank_code, row.doc_no) == ("KTC", "INV-001")
    assert row.error_message == "RuntimeError: connection reset"
    # Stamped before anything that can fail, so a second copy still reads as already posted.
    p.mark_submitted.assert_awaited_once_with(TENANT_ID, str(row.task_id))


@pytest.mark.parametrize(
    "answer", [None, {}, {"UserMessage": "?"}], ids=["none", "empty", "no code"]
)
async def test_an_answer_with_no_code_is_not_a_posting(answer):
    db = _FakeDB()
    outcome, p = await _run_fee(db, carmen_result=answer)
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_rejected"
    p.mark_submitted.assert_not_awaited()


@pytest.mark.parametrize(
    ("missing", "error"),
    [
        ({"carmen_token": ""}, "No Carmen posting credential for this BU"),
        ({"carmen_uri": ""}, "No Carmen host known for this BU"),
    ],
    ids=["no token", "no host"],
)
async def test_a_bu_carmen_cannot_be_reached_for_is_told_which_half_is_missing(missing, error):
    db = _FakeDB()
    outcome, p = await _run_fee(db, **missing)
    assert outcome == "pending_review"
    assert (db.added[0].reason_code, db.added[0].error_message) == ("carmen_unauthorized", error)
    p.post_gljv.assert_not_awaited()


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize(
    "refused_at",
    [
        {"carmen_side_effect": True},
        {"suggest_side_effect": True, "config": _config(mappings={})},
        {"suggest_side_effect": True, "config": _config(mappings={}), "conflict": "0994000165676"},
    ],
    ids=["posting", "reading the GL master", "on a document with its own verdict"],
)
async def test_the_credential_marked_dead_is_the_one_carmen_refused(refused_at, status):
    """Carmen's menu mints a fresh token on every open, so marking any other one would switch
    off a credential that works."""
    refusal = CarmenAPIError(status, f"HTTP {status}: denied")
    db = _FakeDB()
    _, p = await _run_fee(db, **{k: refusal if v is True else v for k, v in refused_at.items()})
    assert _asked(p.mark_token_unverified, credential.mark_token_unverified) == {
        "db": db,
        "tenant_id": TENANT_ID,
        "token": "dev-tok",
    }


async def test_failing_to_mark_the_credential_never_costs_the_row():
    db = _FakeDB()
    outcome, _ = await _run_fee(
        db,
        carmen_side_effect=CarmenAPIError(401, "HTTP 401: denied"),
        mark_token_unverified=AsyncMock(side_effect=RuntimeError("db blip")),
    )
    assert outcome == "pending_review"
    assert db.added[0].reason_code == "carmen_unauthorized"
