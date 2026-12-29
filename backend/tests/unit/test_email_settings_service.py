"""
Unit tests for services/email_automation/ingest_settings.py — the store behind
PUT/GET /api/v1/carmen/settings (CARMEN_INTEGRATION.md §2.2/§2.3).

Mocks db.execute per-call via side_effect (matching test_credit_service.py's
style), since save_settings issues a small, fixed sequence of queries depending
on the scenario: the BU's own row → bank TINs (only when tax_ids are sent) → active bank
codes (only when rules are sent) → cross-tenant conflict check. Tag allocation uses
db.scalar, so it is mocked separately.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.exceptions import ConflictError, FieldValidationError
from app.models.schemas.email_automation import RuleIn, SettingsIn
from app.services.email_automation import credential
from app.services.email_automation import ingest_settings as es


def _valid_tax_id(prefix: str = "010553600012") -> str:
    """Compute a checksum-valid 13-digit Thai tax ID from a 12-digit prefix."""
    digits = [int(c) for c in prefix]
    checksum = sum(d * (13 - i) for i, d in enumerate(digits))
    check = (11 - checksum % 11) % 10
    return prefix + str(check)


def _exec(scalars=None, scalar_one_or_none=None):
    r = MagicMock()
    r.scalars.return_value = iter(scalars if scalars is not None else [])
    r.scalar_one_or_none.return_value = scalar_one_or_none
    return r


@pytest.fixture(autouse=True)
def _entitled_by_default(monkeypatch):
    """Most tests here are about validation, not billing.

    Without this every `enabled=True` case would fail on the subscription gate for
    reasons that have nothing to do with what it is testing. The entitlement tests
    override it — their own monkeypatch is applied after this one.
    """
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=True))


def _tenant():
    return SimpleNamespace(id=uuid4())


def _tenant_with_host(host="hotel.carmenwork.com", bu="hq"):
    return SimpleNamespace(id=uuid4(), host=host, bu_code=bu)


@pytest.mark.parametrize(
    "value,expected",
    [
        (_valid_tax_id(), True),
        ("1234567890123", False),  # wrong check digit
        ("010553600012", False),  # 12 digits, too short
        ("01055360001234", False),  # 14 digits, too long
        ("01055360001A3", False),  # non-digit
        ("๐๑๐๕๕๓๖๐๐๐๑๒๗", False),  # Thai numerals: str.isdigit() says yes, no document matches
        ("", False),
    ],
)
def test_is_valid_thai_tax_id(value, expected):
    assert es.is_valid_thai_tax_id(value) is expected


@pytest.mark.asyncio
async def test_enabled_without_tax_ids_raises_field_validation_error():
    payload = SettingsIn(uri="h", bu="b", enabled=True, tax_ids=[], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec()])  # the BU's own row
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.errors[0]["field"] == "tax_ids"
    assert exc.value.errors[0]["code"] == "required"


@pytest.mark.parametrize(
    "value,ok",
    [
        ("accounting@hotelgroup.com", True),
        ("a.b+tag@sub.example.co.th", True),
        ("accounting", False),
        ("accounting@localhost", False),  # no dot in the domain
        ("accounting@hotelgroup.", False),
        ("two words@x.com", False),
        # Accepted once, and then matched no header: every mail the BU sent was refused.
        ("a@x.com;b@y.com", False),
        ("<acct@hotel.com>", False),
        ("a@b@c.com", False),
        ("a@.com", False),
    ],
)
@pytest.mark.asyncio
async def test_owner_email_is_checked_for_typos_only(value, ok):
    """Loose on purpose — a rejected address is one the customer cannot register, which
    costs more than a wrong one, whose only effect is refusing their own mail visibly."""
    payload = SettingsIn(uri="h", bu="b", enabled=False, owner_emails=[value], tax_ids=[], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec()])  # the BU's own row
    errors: list[dict] = []
    try:
        await es.save_settings(db, _tenant(), payload)
    except FieldValidationError as exc:
        errors = exc.errors
    except Exception:
        # The mock DB runs dry past the validation block — getting that far is a pass.
        pass
    assert [e["code"] for e in errors if e["field"] == "owner_emails[0]"] == (
        [] if ok else ["invalid_email"]
    )


@pytest.mark.asyncio
async def test_invalid_tax_id_checksum_raises_field_validation_error():
    payload = SettingsIn(uri="h", bu="b", enabled=False, tax_ids=["1234567890123"], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(), _exec(scalars=[])])  # own row, banks.tax_id
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.errors[0]["field"] == "tax_ids[0]"
    assert exc.value.errors[0]["code"] == "invalid_checksum"


@pytest.mark.asyncio
async def test_unsupported_bank_code_raises_field_validation_error():
    payload = SettingsIn(
        uri="h",
        bu="b",
        enabled=False,
        tax_ids=[],
        rules=[RuleIn(bank_code="FAKEBANK", filename_patterns=["MDR"])],
    )
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(), _exec(scalars=["BBL", "KTC"])])  # own row, banks
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.errors[0]["field"] == "rules[0].bank_code"
    assert exc.value.errors[0]["code"] == "unsupported_bank"


@pytest.mark.asyncio
async def test_duplicate_bank_code_in_rules_raises_field_validation_error():
    payload = SettingsIn(
        uri="h",
        bu="b",
        enabled=False,
        tax_ids=[],
        rules=[
            RuleIn(bank_code="KTC", filename_patterns=["MDR"]),
            RuleIn(bank_code="KTC", filename_patterns=["MDR"]),
        ],
    )
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(), _exec(scalars=["BBL", "KTC"])])  # own row, banks
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.errors[0]["field"] == "rules[1].bank_code"
    assert exc.value.errors[0]["code"] == "duplicate_bank"


@pytest.mark.asyncio
async def test_duplicate_other_rule_raises_field_validation_error():
    """bank_code: null ("Other") can only appear once too."""
    payload = SettingsIn(
        uri="h",
        bu="b",
        enabled=False,
        tax_ids=[],
        rules=[
            RuleIn(bank_code=None, filename_patterns=[".pdf"]),
            RuleIn(bank_code=None, filename_patterns=["MDR"]),
        ],
    )
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(), _exec(scalars=[])])  # own row, banks
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.errors[0]["code"] == "duplicate_bank"
    assert "Other" in exc.value.errors[0]["message"]


@pytest.mark.asyncio
async def test_list_bank_codes_returns_active_banks_ordered():
    db = AsyncMock()
    result = MagicMock()
    result.all.return_value = [("BBL", "Bangkok Bank"), ("KTC", "Krungthai Card")]
    db.execute = AsyncMock(return_value=result)
    assert await es.list_bank_codes(db) == [
        {"code": "BBL", "name": "Bangkok Bank"},
        {"code": "KTC", "name": "Krungthai Card"},
    ]


@pytest.mark.asyncio
async def test_cross_tenant_tax_id_conflict_raises_conflict_error():
    tid = _valid_tax_id()
    other = SimpleNamespace(tax_ids=[tid])
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[
            _exec(),  # the BU's own row
            _exec(scalars=[]),  # bank TINs — none reserved
            _exec(scalars=[other]),  # conflict check
        ]
    )

    payload = SettingsIn(uri="h", bu="b", enabled=True, tax_ids=[tid], rules=[])
    with pytest.raises(ConflictError):
        await es.save_settings(db, _tenant(), payload)
    db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_new_row_created_with_encrypted_password():
    tid = _valid_tax_id()
    tenant = _tenant()
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[
            _exec(scalar_one_or_none=None),  # no existing row
            _exec(scalars=[]),  # bank TINs — none reserved
            _exec(scalars=["KTC"]),  # active bank codes
            _exec(scalars=[]),  # conflict check — no clash
        ]
    )
    db.scalar = AsyncMock(return_value=None)  # the candidate tag is free
    db.add = MagicMock()

    payload = SettingsIn(
        uri="h",
        bu="b",
        enabled=True,
        tax_ids=[tid],
        rules=[
            RuleIn(bank_code="KTC", filename_patterns=["MDR"], pdf_password="1234", is_active=True)
        ],
    )
    row = await es.save_settings(db, tenant, payload)

    db.add.assert_called_once()
    added = db.add.call_args[0][0]
    assert added is row
    assert row.tenant_id == tenant.id
    assert row.enabled is True
    assert row.tax_ids == [tid]
    assert row.rules[0]["bank_code"] == "KTC"
    assert row.rules[0]["filename_patterns"] == ["MDR"]
    assert row.rules[0]["pdf_password_enc"]  # encrypted, non-empty
    assert len(row.ingest_tag) == 8  # allocated on this first successful enable
    assert row.settings_saved_at is not None  # a person's save opens the confirmation window
    db.commit.assert_awaited_once()
    db.refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_confirmation_window_follows_a_save_not_any_write():
    """Decision-log #46: the daily credential check writes every enabled row, so a gate on
    `updated_at` never closed and the per-minute sweep logged into IMAP all day."""
    from sqlalchemy.dialects import postgresql

    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(scalars=MagicMock(return_value=["a1b2c3d4"])))

    assert await es.tags_awaiting_confirmation(db, 24) == {"a1b2c3d4"}

    sql = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert "settings_saved_at >" in sql
    assert "updated_at" not in sql


@pytest.mark.asyncio
async def test_existing_row_rules_replace_wholesale_password_kept_or_cleared():
    tenant = _tenant()
    from app.auth.session import encrypt_carmen_token
    from app.config import settings as app_settings

    enc_ktc = encrypt_carmen_token("old-ktc-pass", app_settings.session_encryption_key)
    enc_bbl = encrypt_carmen_token("old-bbl-pass", app_settings.session_encryption_key)

    existing = SimpleNamespace(
        tenant_id=tenant.id,
        enabled=False,
        tax_ids=[],
        rules=[
            {
                "bank_code": "KTC",
                "bank_sender_email": None,
                "filename_patterns": ["x"],
                "is_active": True,
                "pdf_password_enc": enc_ktc,
            },
            {
                "bank_code": "BBL",
                "bank_sender_email": None,
                "filename_patterns": ["x"],
                "is_active": True,
                "pdf_password_enc": enc_bbl,
            },
            {
                "bank_code": "SCB",
                "bank_sender_email": None,
                "filename_patterns": ["x"],
                "is_active": True,
                "pdf_password_enc": None,
            },
        ],
        carmen_token_enc=None,
    )
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[
            _exec(scalar_one_or_none=existing),
            _exec(scalars=["KTC", "BBL"]),  # active bank codes (no tax_ids -> no conflict check)
        ]
    )

    payload = SettingsIn(
        uri="h",
        bu="b",
        enabled=False,
        tax_ids=[],
        rules=[
            RuleIn(
                bank_code="KTC", filename_patterns=["MDR"], pdf_password=None, is_active=True
            ),  # omit = keep
            RuleIn(
                bank_code="BBL", filename_patterns=["stmt"], pdf_password="", is_active=True
            ),  # "" = clear
        ],
    )
    row = await es.save_settings(db, tenant, payload)

    assert row is existing
    by_bank = {r["bank_code"]: r for r in row.rules}
    assert set(by_bank) == {"KTC", "BBL"}  # SCB dropped — wholesale replace, not merge
    assert by_bank["KTC"]["pdf_password_enc"] == enc_ktc  # kept
    assert by_bank["BBL"]["pdf_password_enc"] is None  # cleared


def test_a_rule_key_this_version_does_not_know_survives_a_save():
    """F-5: the AR branch stores `doc_type` on a rule; a save from code
    that does not know the field rebuilt the rule without it, silently turning a
    settlement rule back into a fee-invoice rule. Known fields still take the new value."""
    previous = {"bank_code": "KTC", "doc_type": "settlement", "is_active": True}
    merged = es._merge_rule(
        RuleIn(bank_code="KTC", filename_patterns=["ktc"], is_active=False), previous
    )
    assert merged["doc_type"] == "settlement"
    assert merged["is_active"] is False
    assert merged["filename_patterns"] == ["ktc"]


def _fake_row(**overrides):
    defaults = dict(
        tenant_id=uuid4(),
        enabled=True,
        auto_post=False,
        tax_ids=["1234567890123"],
        rules=[],
        ingest_tag="a1b2c3d4",
        owner_emails=[],
        gmail_confirm_code=None,
        gmail_confirm_at=None,
        gmail_confirmed_at=None,
        settings_saved_at=None,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_to_response_none_row_is_not_configured():
    body = es.to_response(None, "host", "bu")
    assert body["enabled"] is False
    assert body["status"]["blockers"] == ["not_configured"]


@pytest.fixture
def _mailbox(monkeypatch):
    """The mailbox is env-configured (a dev .env points it at a personal inbox), so
    pin it — asserting the production default made these tests pass or fail depending
    on whose machine they ran on."""
    monkeypatch.setattr(es.app_settings, "email_ingest_address", "AIAGENT@carmensoftware.com")


def test_to_response_ready_when_enabled_with_tax_id_and_active_rule(_mailbox):
    row = _fake_row(rules=[{"bank_code": "KTC", "is_active": True}])
    body = es.to_response(row, "host", "bu")
    assert body["ingest_address"] == "AIAGENT+a1b2c3d4@carmensoftware.com"
    assert body["status"]["ready"] is True
    assert body["status"]["blockers"] == []


def test_the_ingest_address_carries_this_bus_own_tag(_mailbox):
    """One mailbox, one address per BU. The tag is what identifies the owner from the
    envelope, so two BUs must never be shown the same string."""
    a = es.to_response(_fake_row(ingest_tag="a1b2c3d4"), "host", "bu")
    b = es.to_response(_fake_row(ingest_tag="ffffffff"), "host", "bu2")
    assert a["ingest_address"] == "AIAGENT+a1b2c3d4@carmensoftware.com"
    assert b["ingest_address"] == "AIAGENT+ffffffff@carmensoftware.com"


def test_the_bare_address_is_never_shown_to_anyone(_mailbox):
    """Null until a tag exists, rather than the untagged mailbox.

    Mail to the bare address cannot be attributed to a tenant, so showing it would
    hand the customer a string whose documents vanish. The `not_configured` /
    `disabled` blockers already say why there is nothing to copy yet.
    """
    assert es.to_response(None, "host", "bu")["ingest_address"] is None
    assert es.to_response(_fake_row(ingest_tag=None), "host", "bu")["ingest_address"] is None
    assert es.ingest_address(None) is None


def test_to_response_blockers_for_disabled_no_tax_id_no_active_rule():
    row = _fake_row(enabled=False, tax_ids=[], rules=[{"bank_code": "KTC", "is_active": False}])
    body = es.to_response(row, "host", "bu")
    assert set(body["status"]["blockers"]) == {"no_tax_id", "no_rule", "disabled"}


def test_to_response_carries_a_waiting_gmail_code_and_omits_it_otherwise():
    """The whole point of storing it: the person who can use the code is the one
    looking at this screen, and they can never open the mailbox it was sent to."""
    from datetime import UTC, datetime

    at = datetime(2026, 8, 7, 9, 30, tzinfo=UTC)
    body = es.to_response(_fake_row(gmail_confirm_code="123456789", gmail_confirm_at=at), "h", "b")
    assert body["gmail_confirm"] == {"code": "123456789", "at": at.isoformat()}
    assert es.to_response(_fake_row(), "h", "b")["gmail_confirm"] is None
    assert es.to_response(None, "h", "b")["gmail_confirm"] is None


def test_to_response_never_echoes_the_password_only_a_boolean():
    row = _fake_row(
        rules=[{"bank_code": "KTC", "pdf_password_enc": "encrypted-blob", "is_active": True}]
    )
    body = es.to_response(row, "host", "bu")
    assert body["rules"][0]["has_password"] is True
    assert "pdf_password_enc" not in body["rules"][0]
    assert "encrypted-blob" not in str(body)


def _db_scalar(value):
    """AsyncMock db whose .scalar() answers the tenant-host lookup in posting_target."""
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=value)
    return db


@pytest.mark.asyncio
async def test_rule_passwords_and_posting_target_round_trip():
    from app.auth.session import encrypt_carmen_token
    from app.config import settings as app_settings

    key = app_settings.session_encryption_key
    row = _fake_row(
        rules=[
            {
                "bank_code": "KTC",
                "is_active": True,
                "pdf_password_enc": encrypt_carmen_token("1234", key),
            },
            {
                "bank_code": "BBL",
                "is_active": False,
                "pdf_password_enc": encrypt_carmen_token("9999", key),
            },
        ],
        carmen_token_enc=encrypt_carmen_token("carmen-tok-abc", key),
        carmen_uri="https://hotel.carmenwork.com",
    )
    assert credential.rule_passwords(row) == ["1234"]  # inactive rule's password excluded
    token, uri = await credential.posting_target(_db_scalar(None), row)
    assert (token, uri) == ("carmen-tok-abc", "https://hotel.carmenwork.com")


@pytest.mark.asyncio
async def test_posting_target_falls_back_to_tenant_host_when_uri_unset():
    row = _fake_row(carmen_token_enc=None, carmen_uri=None)
    _, uri = await credential.posting_target(_db_scalar("hotel.carmenwork.com"), row)
    assert uri == "https://hotel.carmenwork.com"


@pytest.mark.asyncio
async def test_posting_target_dev_token_only_in_debug(monkeypatch):
    """The shared dev credential must never post a real customer's books."""
    monkeypatch.setattr(es.app_settings, "carmen_dev_token", "dev-tok-xyz")
    row = _fake_row(carmen_token_enc=None, carmen_uri="https://hotel.carmenwork.com")

    monkeypatch.setattr(es.app_settings, "app_debug", True)
    token, _ = await credential.posting_target(_db_scalar(None), row)
    assert token == "dev-tok-xyz"

    monkeypatch.setattr(es.app_settings, "app_debug", False)
    token, _ = await credential.posting_target(_db_scalar(None), row)
    assert token == ""  # empty → the caller parks the document instead of guessing


@pytest.mark.asyncio
async def test_set_token_stores_encrypted_plus_fingerprint_never_plaintext(monkeypatch):
    monkeypatch.setattr(credential, "verify_token", AsyncMock(return_value=None))
    row = _fake_row(
        carmen_token_enc=None,
        carmen_uri=None,
        carmen_token_fp=None,
        carmen_token_verified_at=None,
        updated_by=None,
    )
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=row)])

    saved = await credential.set_token(
        db, _tenant_with_host(), "crm_svc_secret", "https://h", "apikey:x"
    )

    assert saved.carmen_token_enc and saved.carmen_token_enc != "crm_svc_secret"
    assert saved.carmen_token_fp == credential.fingerprint("crm_svc_secret")
    assert saved.carmen_token_verified_at is not None
    assert saved.updated_by == "apikey:x"


@pytest.mark.asyncio
async def test_set_token_stores_nothing_when_carmen_rejects_it(monkeypatch):
    """Strict verification: a token Carmen will not accept never reaches the DB."""
    from app.services.shared.carmen import CarmenAPIError

    async def _reject(_token):
        raise CarmenAPIError(401, "Unauthorized")

    monkeypatch.setattr("app.services.shared.carmen.get_departments", _reject)

    row = _fake_row(carmen_token_enc=None, carmen_uri=None)
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=row)])

    with pytest.raises(FieldValidationError):
        await credential.set_token(db, _tenant_with_host(), "bad-token", "https://h", "apikey:x")
    assert row.carmen_token_enc is None
    db.commit.assert_not_awaited()


_PROVEN = datetime(2026, 10, 1, tzinfo=UTC)


def _row_holding(token, verified_at=_PROVEN):
    from app.auth.session import encrypt_carmen_token
    from app.config import settings as app_settings

    return _fake_row(
        carmen_token_enc=encrypt_carmen_token(token, app_settings.session_encryption_key),
        carmen_uri="https://h",
        carmen_token_fp=credential.fingerprint(token),
        carmen_token_verified_at=verified_at,
    )


def _adopt_db(row):
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_exec(scalar_one_or_none=row))
    return db


@pytest.mark.asyncio
async def test_adopt_keeps_a_held_credential_that_still_works(monkeypatch):
    """Decision-log #45: a Carmen write's token must not replace one that still posts. The
    probe goes to the origin the caller validated, not to the one stored with the row."""
    probe = AsyncMock(return_value=True)
    store = AsyncMock()
    monkeypatch.setattr(credential, "_probe_held", probe)
    monkeypatch.setattr(credential, "set_token", store)
    row = _row_holding("held")
    row.carmen_uri = "https://stale-origin"
    db = _adopt_db(row)

    kept = await credential.adopt_token(db, _tenant_with_host(), "short-lived", "https://h", "u")

    assert kept is row
    assert probe.await_args.args == ("held", "https://h")
    assert row.carmen_token_fp == credential.fingerprint("held")
    assert row.carmen_token_verified_at is not None
    store.assert_not_awaited()
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_adopt_keeps_the_held_credential_when_carmen_gives_no_verdict(monkeypatch):
    """A timeout or a 5xx says nothing about the token: kept, but not marked re-proven."""
    store = AsyncMock()
    monkeypatch.setattr(credential, "_probe_held", AsyncMock(return_value=None))
    monkeypatch.setattr(credential, "set_token", store)
    row = _row_holding("held")
    db = _adopt_db(row)

    kept = await credential.adopt_token(db, _tenant_with_host(), "short-lived", "https://h", "u")

    assert kept is row
    assert row.carmen_token_verified_at == _PROVEN
    store.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_adopt_replaces_a_held_credential_already_refused_without_asking_again(monkeypatch):
    """`verified_at` is cleared only by a refusal (a real post's 401/403, or the daily check).
    Such a token may still read /department while Carmen refuses its posts, so the probe
    is not asked: the fresh token replaces it (decision-log #45)."""
    probe = AsyncMock(return_value=True)
    store = AsyncMock()
    monkeypatch.setattr(credential, "_probe_held", probe)
    monkeypatch.setattr(credential, "set_token", store)
    tenant = _tenant_with_host()
    row = _row_holding("held", verified_at=None)

    await credential.adopt_token(_adopt_db(row), tenant, "new", "https://h", "u")

    probe.assert_not_awaited()
    assert store.await_args.args[1:4] == (tenant, "new", "https://h")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "expected", "bucket"),
    [(True, "now", "ok"), (False, None, "failed"), (None, _PROVEN, "unknown")],
    ids=["accepted", "refused", "no-verdict"],
)
async def test_the_daily_check_clears_verified_at_only_on_a_refusal(
    monkeypatch, verdict, expected, bucket
):
    """A timeout at the check's hour must not mark a working token refused: that is what
    `adopt_token` reads to let a fresh token replace it."""
    row = _row_holding("held")
    result = MagicMock()
    result.scalars.return_value.all.return_value = [row]
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    monkeypatch.setattr(credential, "posting_target", AsyncMock(return_value=("held", "https://h")))
    monkeypatch.setattr(credential, "_probe_held", AsyncMock(return_value=verdict))

    summary = await credential.sweep_token_health(db)

    assert summary[bucket] == 1 and summary["checked"] == 1
    if expected == "now":
        assert row.carmen_token_verified_at > _PROVEN
    else:
        assert row.carmen_token_verified_at == expected


@pytest.mark.asyncio
async def test_the_daily_check_covers_a_bu_that_only_posts_pms():
    """A BU with a live PMS key and email off still holds the one credential (decision-log #42),
    and only this check re-proves it after a passing refusal, which is what wakes its stuck days
    (`process._wake_for_new_credential`)."""
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)

    await credential.sweep_token_health(db)

    where = str(db.execute.await_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "email_ingest_settings.enabled IS true OR" in where
    assert "api_keys.revoked_at IS NULL" in where and "api_keys.interface_name IS NOT NULL" in where


@pytest.mark.asyncio
async def test_adopt_replaces_a_held_credential_carmen_refuses(monkeypatch):
    store = AsyncMock()
    monkeypatch.setattr(credential, "_probe_held", AsyncMock(return_value=False))
    monkeypatch.setattr(credential, "set_token", store)
    tenant = _tenant_with_host()

    await credential.adopt_token(_adopt_db(_row_holding("held")), tenant, "new", "https://h", "u")

    assert store.await_args.args[1:4] == (tenant, "new", "https://h")


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["no-row", "no-token", "same-token"])
async def test_adopt_stores_when_nothing_else_is_held(monkeypatch, held):
    """No row, no token, or the same token again: straight to `set_token`, which re-proves it."""
    probe = AsyncMock()
    store = AsyncMock()
    monkeypatch.setattr(credential, "_probe_held", probe)
    monkeypatch.setattr(credential, "set_token", store)
    row = {"no-row": None, "no-token": _fake_row(carmen_token_enc=None)}.get(held)
    if held == "same-token":
        row = _row_holding("new")

    await credential.adopt_token(_adopt_db(row), _tenant_with_host(), "new", "https://h", "u")

    probe.assert_not_awaited()
    store.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "verdict"),
    [(None, True), (401, False), (403, False), (504, None), (503, None), (500, None), (429, None)],
    ids=["accepted", "401", "403", "timeout", "unreachable", "5xx", "429"],
)
async def test_probe_held_only_a_refusal_means_dead(monkeypatch, status, verdict):
    from app.services.shared.carmen import CarmenAPIError

    async def _departments(_token):
        if status is not None:
            raise CarmenAPIError(status, "x")
        return []

    monkeypatch.setattr("app.services.shared.carmen.get_departments", _departments)
    assert await credential._probe_held("held", "https://h") is verdict


def test_token_status_never_contains_the_token_value():
    from app.auth.session import encrypt_carmen_token
    from app.config import settings as app_settings

    enc = encrypt_carmen_token("crm_svc_secret", app_settings.session_encryption_key)
    row = _fake_row(
        carmen_token_enc=enc,
        carmen_uri="https://h",
        carmen_token_fp="9c1f3a2b",
        carmen_token_verified_at=None,
    )
    body = credential.token_status(row)
    assert body["configured"] is True
    assert body["fingerprint"] == "9c1f3a2b"
    assert "crm_svc_secret" not in str(body)
    assert enc not in str(body)


@pytest.mark.asyncio
async def test_a_refused_old_token_does_not_mark_the_new_one_dead():
    """Carmen's menu mints a fresh token on every open (decision #35). A post that set out
    with the previous one and was refused after the new one landed must leave the new one alone."""
    from datetime import UTC, datetime

    verified = datetime.now(UTC)
    row = _fake_row(
        carmen_token_fp=credential.fingerprint("new"), carmen_token_verified_at=verified
    )
    db = AsyncMock()
    db.execute = AsyncMock(return_value=_exec(scalar_one_or_none=row))

    await credential.mark_token_unverified(db, uuid4(), "old")
    assert row.carmen_token_verified_at == verified
    db.commit.assert_not_awaited()

    await credential.mark_token_unverified(db, uuid4(), "new")
    assert row.carmen_token_verified_at is None
    db.commit.assert_awaited_once()


# Readiness gates: the two ways `ready: true` must not lie


@pytest.mark.asyncio
async def test_enabling_without_an_active_package_is_rejected(monkeypatch):
    """The feature is sold, not free — and the gate must not be hardcoded open."""
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=False))
    payload = SettingsIn(uri="h", bu="b", enabled=True, tax_ids=[_valid_tax_id()], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(), _exec(scalars=[])])  # own row, bank TINs

    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant_with_host(), payload)
    codes = {e["code"] for e in exc.value.errors}
    assert "not_entitled" in codes
    db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_disabled_settings_may_be_saved_without_a_package():
    """Only *enabling* needs a package — a customer may still edit while lapsed."""
    payload = SettingsIn(uri="h", bu="b", enabled=False, tax_ids=[], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=_fake_row())])
    await es.save_settings(db, _tenant_with_host(), payload)  # no raise
    db.commit.assert_awaited()


@pytest.mark.asyncio
async def test_the_response_reports_the_tenants_own_identity(monkeypatch):
    """One tenant, one identity — whatever the request called it.

    The caller names the BU with a full origin (`uri`) in any casing; what comes back
    is the stored `(host, bu_code)` pair. Without this the body would echo whatever
    spelling was sent and two callers would disagree about the same tenant.
    """
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=True))
    monkeypatch.setattr(es, "document_counts", AsyncMock(return_value={"documents_total": 0}))

    body = await es.build_settings_response(
        AsyncMock(), _tenant_with_host("hotel.carmenwork.com", "hq"), _fake_row()
    )

    assert body["host"] == "hotel.carmenwork.com"
    assert body["bu"] == "hq"


@pytest.mark.asyncio
async def test_build_response_flags_an_unpaid_bu(monkeypatch):
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=False))
    monkeypatch.setattr(es, "document_counts", AsyncMock(return_value={"documents_total": 0}))
    row = _fake_row(rules=[{"bank_code": "KTC", "is_active": True}])

    body = await es.build_settings_response(AsyncMock(), _tenant_with_host(), row)

    assert body["entitled"] is False
    assert body["status"]["blockers"] == ["not_entitled"]
    assert body["status"]["ready"] is False


@pytest.mark.asyncio
async def test_a_bu_with_no_gl_mapping_is_still_ready(monkeypatch):
    """The ingest job AI-fills what was never mapped, so it no longer blocks.

    `no_gl_mapping` must not park every document of a BU that has not opened the
    mapping page: the first document fills the gap and saves it.
    """
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=True))
    monkeypatch.setattr(es, "document_counts", AsyncMock(return_value={"documents_total": 0}))
    row = _fake_row(rules=[{"bank_code": "KTC", "is_active": True}])

    body = await es.build_settings_response(AsyncMock(), _tenant_with_host(), row)

    assert body["status"]["blockers"] == []
    assert body["status"]["ready"] is True


@pytest.mark.asyncio
async def test_build_response_is_ready_only_when_every_gate_passes(monkeypatch):
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=True))
    monkeypatch.setattr(es, "document_counts", AsyncMock(return_value={"documents_total": 3}))
    row = _fake_row(rules=[{"bank_code": "KTC", "is_active": True}])

    body = await es.build_settings_response(AsyncMock(), _tenant_with_host(), row)

    assert body["entitled"] is True
    assert body["status"]["blockers"] == []
    assert body["status"]["ready"] is True
    assert body["status"]["documents_total"] == 3


@pytest.mark.asyncio
async def test_unconfigured_bu_reports_only_not_configured(monkeypatch):
    """row is None: the counters and the other blockers are not meaningful yet."""
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=True))
    body = await es.build_settings_response(AsyncMock(), _tenant_with_host(), None)
    assert body["status"]["blockers"] == ["not_configured"]
    assert "documents_total" not in body["status"]


# SSRF: the origin we make a server-side request to


@pytest.mark.parametrize(
    "host",
    [
        "169.254.169.254",  # cloud metadata
        "127.0.0.1",  # loopback
        "10.0.0.5",  # private range
    ],
)
@pytest.mark.asyncio
async def test_carmen_origin_rejected_before_any_outbound_request(host):
    from app.routers.email_automation.settings_api import _safe_carmen_uri

    with pytest.raises(FieldValidationError) as exc:
        await _safe_carmen_uri(_tenant_with_host(host))
    assert exc.value.errors[0]["field"] == "carmen_uri"


@pytest.mark.asyncio
async def test_carmen_origin_is_derived_from_the_tenant_host():
    """One value, not two: the origin a token is validated against is the one we post to."""
    from app.routers.email_automation.settings_api import _safe_carmen_uri

    assert await _safe_carmen_uri(_tenant_with_host()) == "https://hotel.carmenwork.com"


# filename_patterns: required, and the hard gate behind it


def _patterns_payload(patterns):
    return SettingsIn(
        uri="h",
        bu="b",
        enabled=False,
        tax_ids=[],
        rules=[RuleIn(bank_code="KTC", filename_patterns=patterns)],
    )


@pytest.mark.parametrize("patterns", [[], ["", "   "]])
@pytest.mark.asyncio
async def test_a_rule_without_a_usable_filename_pattern_is_rejected(patterns):
    """An attachment matching no pattern is never extracted, so an empty list would
    switch the BU on and silently process nothing."""
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(), _exec(scalars=["KTC"])])  # own row, banks
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), _patterns_payload(patterns))
    assert exc.value.errors[0]["field"] == "rules[0].filename_patterns"
    assert exc.value.errors[0]["code"] == "required"


@pytest.mark.asyncio
async def test_patterns_are_stripped_and_blanks_dropped_before_storing():
    existing = SimpleNamespace(tenant_id=uuid4(), enabled=False, tax_ids=[], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=existing), _exec(scalars=["KTC"])])
    row = await es.save_settings(db, _tenant(), _patterns_payload(["  MDR ", "", "Commission"]))
    assert row.rules[0]["filename_patterns"] == ["MDR", "Commission"]


# A bank's own TIN is not a BU's


@pytest.mark.asyncio
async def test_registering_a_banks_own_tax_id_is_rejected():
    """The bank's TIN is printed on the same invoice the user reads to find theirs.

    Left open, one copy-paste captures every document that bank ever issues — and it
    would trip `foreign_tax_id` on all of them.
    """
    bank_tin = _valid_tax_id("010753600037")
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[_exec(), _exec(scalars=[bank_tin])]
    )  # own row, banks.tax_id
    payload = SettingsIn(uri="h", bu="b", enabled=True, tax_ids=[bank_tin], rules=[])

    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.errors[0]["field"] == "tax_ids[0]"
    assert exc.value.errors[0]["code"] == "reserved_tax_id"
    db.commit.assert_not_called()


async def _save(db, tenant, *, enabled, row, tax_ids=None):
    """save_settings with no rules, so the query sequence is the BU's own row → bank TINs →
    conflict (the last two only when tax_ids are sent)."""
    tids = tax_ids if tax_ids is not None else [_valid_tax_id()]
    seq = [_exec(scalars=[]), _exec(scalars=[])] if tids else []
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=row), *seq])
    db.scalar = AsyncMock(return_value=None)
    payload = SettingsIn(uri="h", bu="b", enabled=enabled, tax_ids=tids, rules=[])
    return await es.save_settings(db, tenant, payload)


@pytest.mark.asyncio
async def test_a_tag_is_not_allocated_while_the_feature_stays_off():
    """Most tenants sign in once and never buy anything — they must not consume a tag."""
    row = _fake_row(enabled=False, tax_ids=[], ingest_tag=None)
    saved = await _save(AsyncMock(), _tenant(), enabled=False, row=row, tax_ids=[])
    assert saved.ingest_tag is None
    assert es.to_response(saved, "h", "b")["ingest_address"] is None


@pytest.mark.asyncio
async def test_no_tag_is_allocated_without_an_active_package(monkeypatch):
    """The entitlement gate is what makes "only paying customers get an address" true
    with no logic of its own — allocation sits behind it."""
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=False))
    row = _fake_row(enabled=False, ingest_tag=None)
    db = AsyncMock()
    with pytest.raises(FieldValidationError):
        await _save(db, _tenant(), enabled=True, row=row)
    assert row.ingest_tag is None
    db.scalar.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_tag_survives_disable_then_re_enable():
    """Reissuing one silently breaks the customer's own mailbox rule — their documents
    would arrive at an address nobody owns, with no error anywhere."""
    row = _fake_row(ingest_tag="a1b2c3d4")
    await _save(AsyncMock(), _tenant(), enabled=False, row=row, tax_ids=[])
    assert row.ingest_tag == "a1b2c3d4"
    await _save(AsyncMock(), _tenant(), enabled=True, row=row)
    assert row.ingest_tag == "a1b2c3d4"


@pytest.mark.asyncio
async def test_the_allocator_skips_a_tag_another_bu_already_holds():
    """The partial unique index is the real guard; this keeps a collision from arriving
    as a failed commit that would take the whole save with it."""
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=None)])
    db.scalar = AsyncMock(side_effect=["taken", "taken", None])
    tag = await es._fresh_tag(db)
    assert len(tag) == 8 and db.scalar.await_count == 3


# auto_post: the switch that turns review off


def test_a_payload_that_says_nothing_about_the_switch_decides_nothing():
    """`None`, not `False` — the one field on this full-replace payload that merges.

    It has to be, because this route is the only writer left (the queue's gear and
    `PUT /api/v1/email/settings/auto-post` are gone). Absent must not mean False,
    or a caller that does not know the field — our own `#/CreditCardOCR/email-settings` page, or a Carmen
    build that predates it — would turn review back on with every unrelated settings save.
    """
    assert SettingsIn(uri="h", bu="b").auto_post is None


@pytest.mark.asyncio
async def test_omitting_the_switch_keeps_it_but_sending_it_writes_it():
    """The whole point of the `None` default, exercised both ways on one stored row.

    `#/CreditCardOCR/email-settings` saves a filename pattern by PUTting the complete settings back with
    no `auto_post` in it. Without merge-on-omit that would silently switch review on for a BU
    that had turned it off — and with no queue gear there is nowhere to notice, let
    alone put it back.
    """
    tenant = _tenant()
    row = SimpleNamespace(
        tenant_id=tenant.id,
        enabled=False,
        auto_post=True,
        ingest_tag="a1b2c3d4",
        owner_emails=[],
        tax_ids=[],
        rules=[],
    )

    async def _save(**over):
        db = AsyncMock()
        # No tax_ids and no rules, so `get_settings` is the only query this payload makes.
        db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=row)])
        return await es.save_settings(
            db, tenant, SettingsIn(uri="h", bu="b", enabled=False, **over)
        )

    assert (await _save()).auto_post is True  # omitted — the stored value survives
    assert (await _save(auto_post=False)).auto_post is False  # named — it is written


def test_to_response_reports_auto_post_but_never_as_a_blocker():
    """Review mode is the *safe* state, so a BU sitting in it is working as designed.
    Listing it as a blocker would put a warning chip on the correct configuration."""
    row = _fake_row(rules=[{"bank_code": "KTC", "filename_patterns": ["x.pdf"], "is_active": True}])
    body = es.to_response(row, "hotel.carmenwork.com", "hq")
    assert body["auto_post"] is False
    assert body["status"]["blockers"] == []


def test_an_unconfigured_bu_reports_review_mode_too():
    """`to_response(None, …)` is a different code path, and a missing key here would
    make the queue screen read `undefined` as "auto-post is on"."""
    assert es.to_response(None, "hotel.carmenwork.com", "hq")["auto_post"] is False


#
# The field that decides whether an attachment is read as a commission invoice or as a
# settlement report. It travels as ordinary rule data, which means three places have to
# agree or the AR-reconciliation path is simply unreachable: the schema has to accept it,
# `_merge_rule` has to store it, and the GET has to hand it back — PUT is a full replace,
# so a field the GET omits is a field the customer's next save silently clears.


def test_a_rule_defaults_to_the_document_type_that_existed_before_this_field():
    rule = RuleIn(bank_code="KTC", filename_patterns=[".pdf"])
    assert rule.doc_type is None  # omitted = keep whatever is stored (F-5)

    stored = es._merge_rule(rule, None)
    assert stored["doc_type"] == "fee_invoice"


def test_a_settlement_report_rule_keeps_its_document_type_through_the_store():
    rule = RuleIn(bank_code="KBANK", filename_patterns=["KB1P554V2"], doc_type="ar_reconcile")
    stored = es._merge_rule(rule, None)

    # `_run_document` reads this off the stored rule to pick the prompt, the page and the
    # JV builder. Dropping it here would make the whole feature do nothing.
    assert stored["doc_type"] == "ar_reconcile"


def test_the_settings_response_hands_doc_type_back():
    """PUT is a full replace, so a field the GET omits is one the next save clears."""
    row = SimpleNamespace(
        enabled=True,
        auto_post=False,
        ingest_tag="abc123",
        enabled_at=None,
        owner_emails=[],
        tax_ids=[],
        rules=[
            {"bank_code": "KBANK", "filename_patterns": ["KB1P554V2"], "doc_type": "ar_reconcile"},
            {"bank_code": "KTC", "filename_patterns": [".pdf"]},
        ],
        gmail_confirmed_at=None,
        gmail_confirm_code=None,
        gmail_confirm_at=None,
        settings_saved_at=None,
        carmen_token_fp=None,
        carmen_token_verified_at=None,
        carmen_uri=None,
    )
    body = es.to_response(row, "hotel.carmenwork.com", "hq")

    # A rule stored before this field existed reads as the type that existed then.
    assert [r["doc_type"] for r in body["rules"]] == ["ar_reconcile", "fee_invoice"]


# The rule as the settlement switch (decision-log #31)
#
# An active `ar_reconcile` rule *is* "reconcile this bank" — the Settings API is the
# one writer, so what that switch needs (a bank with a settlement layout) is checked
# here, where it is set.


def _settings(*rules):
    return SettingsIn(uri="h", bu="b", enabled=False, tax_ids=[], rules=list(rules))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule,field,code",
    [
        # SCB has no settlement layout — arming it would charge for a read no prompt exists for.
        (
            RuleIn(bank_code="SCB", filename_patterns=["x"], doc_type="ar_reconcile"),
            "doc_type",
            "no_settlement_layout",
        ),
        # "Other" cannot be a settlement rule: the pipeline needs the bank to pick a layout.
        (
            RuleIn(bank_code=None, filename_patterns=["x"], doc_type="ar_reconcile"),
            "doc_type",
            "no_settlement_layout",
        ),
        (
            RuleIn(bank_code="KBANK", filename_patterns=["x"], doc_type="statement"),
            "doc_type",
            "invalid",
        ),
    ],
)
async def test_a_settlement_rule_is_validated_where_it_is_set(rule, field, code):
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[
            _exec(),
            _exec(scalars=["KBANK", "SCB"]),
            _exec(scalars=["KBANK"]),
        ]  # own row, active, settlement
    )
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), _settings(rule))
    assert exc.value.errors[0]["field"] == f"rules[0].{field}"
    assert exc.value.errors[0]["code"] == code


# KBANK: a toggle and a merchant, not patterns (decision-log #37)


@pytest.mark.asyncio
async def test_the_kbank_rule_needs_no_filename_pattern():
    """Its toggle names its files (`imap.kbank_file`); a pattern there is never read."""
    existing = SimpleNamespace(tenant_id=uuid4(), enabled=False, tax_ids=[], rules=[])
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[_exec(scalar_one_or_none=existing), _exec(scalars=["KBANK"])]
    )
    row = await es.save_settings(
        db, _tenant(), _settings(RuleIn(bank_code="KBANK", doc_type="fee_invoice"))
    )
    assert row.rules[0]["bank_code"] == "KBANK"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("merchant", "code"), [(None, "required"), ("", "required"), ("12-34", "invalid")]
)
async def test_a_settlement_rule_needs_its_merchant(merchant, code):
    """Its file is `SUM_<merchant>` and nothing else, so without one it reads nothing."""
    db = AsyncMock()
    db.execute = AsyncMock(
        side_effect=[_exec(), _exec(scalars=["KBANK"]), _exec(scalars=["KBANK"])]
    )
    rule = RuleIn(bank_code="KBANK", doc_type="ar_reconcile", merchant_id=merchant)
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), _settings(rule))
    assert [(e["field"], e["code"]) for e in exc.value.errors] == [("rules[0].merchant_id", code)]


def test_the_merchant_is_stored_as_the_digits_the_file_name_carries():
    rule = RuleIn(bank_code="KBANK", doc_type="ar_reconcile", merchant_id=" 451-005282039001 ")
    assert es._merge_rule(rule, None)["merchant_id"] == "451005282039001"


def test_an_omitted_merchant_keeps_the_stored_one_and_an_empty_one_clears_it():
    previous = {"bank_code": "KBANK", "merchant_id": "451005282039001"}
    kept = es._merge_rule(RuleIn(bank_code="KBANK"), previous)
    cleared = es._merge_rule(RuleIn(bank_code="KBANK", merchant_id=""), previous)
    assert (kept["merchant_id"], cleared["merchant_id"]) == ("451005282039001", None)


def test_the_settings_response_hands_the_merchant_back():
    row = SimpleNamespace(
        enabled=True,
        auto_post=False,
        ingest_tag="abc123",
        enabled_at=None,
        owner_emails=[],
        tax_ids=[],
        rules=[
            {"bank_code": "KBANK", "doc_type": "ar_reconcile", "merchant_id": "451005282039001"},
            {"bank_code": "KTC", "filename_patterns": [".pdf"]},
        ],
        gmail_confirmed_at=None,
        gmail_confirm_code=None,
        gmail_confirm_at=None,
        settings_saved_at=None,
        carmen_token_fp=None,
        carmen_token_verified_at=None,
        carmen_uri=None,
    )
    body = es.to_response(row, "hotel.carmenwork.com", "hq")
    assert [r["merchant_id"] for r in body["rules"]] == ["451005282039001", None]


# What a save may refuse: only what it changes (decision-log #64)


def _stored(**over):
    return _fake_row(settings_saved_at=datetime(2026, 12, 29, 8, 0, tzinfo=UTC), **over)


def _save_db(row, *results):
    db = AsyncMock()
    db.execute = AsyncMock(side_effect=[_exec(scalar_one_or_none=row), *results])
    return db


@pytest.mark.asyncio
async def test_a_lapsed_bu_that_is_already_on_may_still_edit(monkeypatch):
    """The package gates switching on. Every poll checks it again, so nothing is read unpaid."""
    monkeypatch.setattr(es, "is_entitled", AsyncMock(return_value=False))
    row = _stored(enabled=True, rules=[])
    payload = SettingsIn(
        uri="h", bu="b", enabled=True, tax_ids=[_valid_tax_id()], owner_emails=["a@hotel.com"]
    )
    await es.save_settings(_save_db(row, _exec(), _exec()), _tenant(), payload)
    assert row.owner_emails == ["a@hotel.com"]


LEGACY_KBANK = {"bank_code": "KBANK", "filename_patterns": ["KB1P"], "doc_type": "ar_reconcile"}


@pytest.mark.asyncio
async def test_an_untouched_legacy_rule_does_not_block_a_change_to_another():
    row = _stored(
        enabled=False,
        tax_ids=[],
        rules=[dict(LEGACY_KBANK), {"bank_code": "GONE", "filename_patterns": ["x"]}],
    )
    db = _save_db(row, _exec(scalars=["KBANK", "KTC"]), _exec(scalars=["KBANK"]))
    payload = _settings(
        # As the settings page sends it back: no patterns on KBANK, "" for no merchant.
        RuleIn(bank_code="KBANK", doc_type="ar_reconcile", merchant_id="", is_active=False),
        RuleIn(bank_code="GONE", filename_patterns=["x"], doc_type="fee_invoice", merchant_id=""),
        RuleIn(bank_code="KTC", filename_patterns=["MDR"]),
    )
    await es.save_settings(db, _tenant(), payload)
    assert [(r["bank_code"], r["is_active"]) for r in row.rules] == [
        ("KBANK", False),
        ("GONE", True),
        ("KTC", True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("was_active", "change"),
    [(True, {"bank_sender_email": "k@kbank.com"}), (False, {"is_active": True})],
    ids=["edited", "switched on"],
)
async def test_a_legacy_rule_that_is_edited_must_become_valid(was_active, change):
    row = _stored(enabled=False, tax_ids=[], rules=[{**LEGACY_KBANK, "is_active": was_active}])
    db = _save_db(row, _exec(scalars=["KBANK"]), _exec(scalars=["KBANK"]))
    edited = RuleIn(bank_code="KBANK", doc_type="ar_reconcile", **change)
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(db, _tenant(), _settings(edited))
    assert [e["field"] for e in exc.value.errors] == ["rules[0].merchant_id"]


@pytest.mark.asyncio
async def test_a_save_from_a_stale_copy_is_refused_and_writes_nothing():
    row = _stored(enabled=False, tax_ids=[], rules=[LEGACY_KBANK])
    db = _save_db(row)
    payload = SettingsIn(uri="h", bu="b", version="2026-12-29T07:00:00+00:00")
    with pytest.raises(ConflictError) as exc:
        await es.save_settings(db, _tenant(), payload)
    assert exc.value.code == "settings_changed"
    assert row.rules == [LEGACY_KBANK]
    db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_the_version_a_read_returned_saves_and_leaving_it_out_skips_the_check():
    row = _stored(enabled=False, tax_ids=[], rules=[])
    version = es.to_response(row, "h", "b")["version"]
    await es.save_settings(_save_db(row), _tenant(), SettingsIn(uri="h", bu="b", version=version))
    assert es.to_response(row, "h", "b")["version"] != version  # the save moved it
    await es.save_settings(_save_db(row), _tenant(), SettingsIn(uri="h", bu="b"))


@pytest.mark.asyncio
async def test_a_bu_first_saved_by_someone_else_is_also_a_stale_copy():
    """`version: null` is what a never-saved BU reads, and is not the same as leaving it out."""
    db = _save_db(_stored(enabled=False, tax_ids=[], rules=[]))
    with pytest.raises(ConflictError):
        await es.save_settings(db, _tenant(), SettingsIn(uri="h", bu="b", version=None))
    fresh = _save_db(None)
    fresh.add = MagicMock()
    await es.save_settings(fresh, _tenant(), SettingsIn(uri="h", bu="b", version=None))


@pytest.mark.asyncio
async def test_a_refusal_names_the_value_and_a_repeated_one_is_stored_once():
    good, bad = _valid_tax_id(), "0105536000128"
    payload = SettingsIn(uri="h", bu="b", tax_ids=[good, bad], owner_emails=["nope"])
    with pytest.raises(FieldValidationError) as exc:
        await es.save_settings(_save_db(None, _exec()), _tenant(), payload)
    messages = {e["field"]: e["message"] for e in exc.value.errors}
    assert bad in messages["tax_ids[1]"] and "nope" in messages["owner_emails[0]"]

    row = _stored(enabled=False, rules=[])
    payload = SettingsIn(uri="h", bu="b", tax_ids=[good, good], owner_emails=["A@x.co", "a@x.co"])
    await es.save_settings(_save_db(row, _exec(), _exec()), _tenant(), payload)
    assert (row.tax_ids, row.owner_emails) == ([good], ["a@x.co"])


@pytest.mark.asyncio
async def test_a_tax_id_clash_names_its_field():
    tid = _valid_tax_id()
    db = _save_db(None, _exec(), _exec(scalars=[SimpleNamespace(tax_ids=[tid])]))
    with pytest.raises(ConflictError) as exc:
        await es.save_settings(db, _tenant(), SettingsIn(uri="h", bu="b", tax_ids=[tid]))
    assert [(e["field"], e["code"]) for e in exc.value.errors] == [("tax_ids[0]", "tax_id_taken")]
