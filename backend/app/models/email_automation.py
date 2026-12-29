"""Email Automation: per-BU ingest settings and the seen-message ledger.

The ledger is its own table, not a column on ocr_tasks:
supabase/migrations/20260803000000_email_automation.sql.
"""

import uuid

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from app.database import Base

from .encrypted_json import EncryptedJSON, EncryptedText
from .mixins import TenantFKMixin, TimestampMixin, WriterMixin

# JSONB on Postgres, plain JSON on SQLite (the unit-test engine).
_JSON = JSON().with_variant(JSONB(), "postgresql")


class EmailIngestSettings(Base, TimestampMixin, WriterMixin):
    """What a BU configured. Written only through PUT /api/v1/carmen/settings — by our
    `#/CreditCardOCR/email-settings` screen, which Carmen's menu opens (decision #34)."""

    __tablename__ = "email_ingest_settings"

    tenant_id = Column(PGUUID(as_uuid=True), ForeignKey("tenants.id"), primary_key=True)
    # AIAGENT+<tag>@...: identifies the BU from the envelope, before any LLM call.
    # Allocated on the first successful enable; never reissued.
    ingest_tag = Column(String(32), nullable=True)
    enabled = Column(Boolean, nullable=False, default=False)
    # The off→on edge, stamped by `save_settings`. Mail that arrived before it is skipped
    # (`ingest_paused`), not replayed: the customer keyed those by hand, and a manual
    # Carmen entry is invisible to the duplicate guard. Null = no filtering.
    enabled_at = Column(DateTime(timezone=True), nullable=True)
    # False = every document parks at pending_review. True = post straight to Carmen
    # when `_review_flags()` is empty (decision-log #24).
    auto_post = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    # Empty = accept any sender; else the message must carry one in From/To/Cc. A second
    # layer, not the routing key: the sender composes these headers. Encrypted at rest;
    # only Python compares them (`sender_allowed`).
    owner_emails = Column(EncryptedJSON(), nullable=False, default=list)
    tax_ids = Column(_JSON, nullable=False, default=list)
    rules = Column(_JSON, nullable=False, default=list)
    # Must be replayed to Carmen on every post, so it is encrypted, not hashed.
    carmen_token_enc = Column(Text, nullable=True)
    carmen_uri = Column(Text, nullable=True)
    carmen_token_fp = Column(String(16), nullable=True)
    carmen_token_verified_at = Column(DateTime(timezone=True), nullable=True)
    # Gmail's single-use forwarding confirmation code for this BU's tag. Expect null:
    # Google no longer prints a code in the subject or body, only the confirmation link.
    gmail_confirm_code = Column(String(32), nullable=True)
    gmail_confirm_at = Column(DateTime(timezone=True), nullable=True)
    # When the poll followed the confirmation link and Google accepted it: what the
    # settings screen reads to say "done".
    gmail_confirmed_at = Column(DateTime(timezone=True), nullable=True)
    # When a person last saved these settings. Written only by `save_settings`; opens the
    # per-minute confirmation sweep (`tags_awaiting_confirmation`). Not `updated_at`, which
    # the daily credential check moves too (decision-log #46).
    settings_saved_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "uq_email_ingest_tag",
            "ingest_tag",
            unique=True,
            postgresql_where=text("ingest_tag is not null"),
        ),
    )


class EmailDocument(Base, TenantFKMixin, TimestampMixin):
    """One row per (message, attachment) we have looked at — the dedupe ledger."""

    __tablename__ = "email_documents"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    message_id = Column(String(500), nullable=False)
    attachment = Column(String(255), nullable=False, default="")
    status = Column(String(20), nullable=False, default="received")
    task_id = Column(PGUUID(as_uuid=True), ForeignKey("ocr_tasks.id"), nullable=True)
    bank_code = Column(String(20), nullable=True)
    doc_no = Column(String(100), nullable=True)
    jv_no = Column(String(50), nullable=True)
    reason_code = Column(String(50), nullable=True)
    # Can name the addresses a refused mail carried (`sender_not_allowed`), so encrypted
    # (decision-log #49). SQL filters on reason_code, never on this column.
    error_message = Column(EncryptedText(), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    # Set only while status == 'pending_review'; _finish clears it on every terminal
    # transition. The one place extracted line items touch disk. Encrypted at rest;
    # `doc_type` stays readable because `ar_reconcile.latest_real_sample` filters on it.
    review_payload = Column(EncryptedJSON(clear=("doc_type",)), nullable=True)
    # Who clicked approve/reject. Audit only: no FK, there is no users table.
    reviewed_by = Column(String(36), nullable=True)
    # Their display name at decision time; denormalised because the ocr_sessions route
    # decays once the session is scrubbed. `fn_purge_email_documents` nulls it at 90 days.
    reviewed_by_name = Column(String(100), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    # Somebody is approving or rejecting this row now. A claim, not a status: it expires
    # (`POSTING_CLAIM_TTL`) so a process that died mid-post cannot strand the document.
    posting_started_at = Column(DateTime(timezone=True), nullable=True)
    # Only set on a row with no `review_payload`: a parked document is retired with
    # Reject, which records who and why. Dismissed rows leave the Review chip but stay
    # visible under Not posted and Today; not a soft delete.
    dismissed_at = Column(DateTime(timezone=True), nullable=True)
    # What our own MX concluded about the sender. Measurement only; nothing gates on it.
    auth_verdict = Column(String(100), nullable=True)

    __table_args__ = (
        Index("uq_email_documents_message", "tenant_id", "message_id", "attachment", unique=True),
    )


def shown_attachment(name: str | None) -> str:
    """An `email_documents.attachment` for a screen: "" once retention has scrubbed it.

    `fn_purge_email_documents` writes `scrubbed:<id>` because the column is part of the
    unique key.
    """
    return "" if not name or name.startswith("scrubbed:") else name
