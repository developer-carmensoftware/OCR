"""Request/response schemas for a settlement report's per-bank posting profile.

The payment-type mapping is not part of these schemas (decision-log #29): it lives in
`bu_accounting_mapping_entries`, saved through `PUT /api/v1/config/accounting` (see
`AccountingConfigRequest`). What is here is the per-(tenant, bank) posting profile and
the JV preview, which needs the *unsaved* form state to track edits live.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from app.constants import PostType
from app.models.schemas.common import FieldMapping


class ARMappingItem(BaseModel):
    """One payment type this tenant's settlement report has printed, before it has a GL
    account (`GET /sample-payment-types`). Once mapped it is an ordinary entry in
    `AccountingConfigResponse.mappings`."""

    payment_type_code: str
    payment_type_desc: str | None = None


class ARSettingsIn(BaseModel):
    """One bank's settlement JV grouping, saved from the mapping page.

    Only `post_type`: whether the bank reconciles is its email rule (`doc_type:
    ar_reconcile`, decision-log #31), and a settlement JV's wording is the fee-invoice
    path's `description`/`bank_descriptions` (decision-log #30).
    """

    bank_code: str
    post_type: str = PostType.DETAIL

    @field_validator("post_type")
    @classmethod
    def _known_post_type(cls, v: str) -> str:
        if v not in PostType.ALL:
            raise ValueError(f"post_type must be one of {', '.join(PostType.ALL)}")
        return v


class ARSettingsOut(ARSettingsIn):
    # An active `ar_reconcile` email rule exists for this bank; read-only here, the
    # switch is the rule on `#/CreditCardOCR/email-settings`.
    enabled: bool = False
    # `banks.settlement_grouping is not null`: whether the mapping page renders its Settlement card.
    has_settlement_layout: bool = False


class ARPreviewRow(BaseModel):
    dept: str
    acc: str
    desc: str
    debit: float
    credit: float
    # The group this leg is, as `group_key` (services/credit_card/jv.py) resolved it; empty
    # on the debit leg. Lets the review screen pair each printed payment type with its leg.
    key: str = ""


class ARPreviewOut(BaseModel):
    """What the JV would look like for this configuration.

    Always computed from the worked example, never a real document (hence the fixed
    `doc_no`/`doc_date`, labelled as a sample): it shows the shape a configuration
    produces. A real document's JV is shown in the review screen.
    """

    rows: list[ARPreviewRow]
    description: str
    doc_no: str
    doc_date: str
    total_debit: float
    total_credit: float
    balanced: bool
    unmapped: list[str] = Field(default_factory=list)
    # Which grouping produced these rows; the reviewer does not otherwise know.
    post_type: str = ""


class ARPreviewIn(BaseModel):
    """The unsaved state of the merged mapping page, so the preview tracks what is on
    it rather than what was last saved.

    `mappings` is the page's whole live mapping dict in the flat shape of
    `AccountingConfigResponse.mappings`; keys this bank's grouping does not resolve are
    never looked up.

    `jv_description_template` is the page's one merged Description field (decision-log
    #30), rendered as `resolve_jv_description` would (`render_description` directly: this
    endpoint has no DB config read, decision-log #29).
    """

    bank_code: str
    post_type: str = PostType.DETAIL
    jv_description_template: str = ""
    mappings: dict[str, FieldMapping] = Field(default_factory=dict)

    @field_validator("post_type")
    @classmethod
    def _known_post_type(cls, v: str) -> str:
        if v not in PostType.ALL:
            raise ValueError(f"post_type must be one of {', '.join(PostType.ALL)}")
        return v
