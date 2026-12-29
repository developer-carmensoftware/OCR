from typing import Any

from pydantic import BaseModel, Field

from app.models.schemas.common import FieldMapping


class AccountingConfigRequest(BaseModel):
    bank_code: str | None = None
    file_prefix: str | None = None
    file_source: str | None = None
    # A Revenue Department branch number: five digits, 00000 for the head office. The
    # input-tax record posts it as stored, so this boundary validates it.
    branch: str | None = Field(None, pattern=r"^\d{5}$")
    # The `version` this bank's rules had when the page loaded them; a newer server version
    # refuses the save (409). Omitted = no check.
    base_version: str | None = None
    mappings: dict[str, FieldMapping] | None = None
    custom_types: list[str] | None = None
    # bank_code -> description (decision-log #33). Omitted entirely = keep what is stored;
    # see accounting_config.save_accounting_config.
    bank_descriptions: dict[str, str] | None = None


class ConfigPatchRequest(BaseModel):
    """A correction to the named parts of the accounting config, and nothing else.

    Separate from `AccountingConfigRequest`, a full replace that wipes everything it does
    not carry: the review screen corrects one or two things while someone else may have
    the config open. See `patch_config` in services/credit_card/accounting_config.py.

    Every field is optional and `None` means "not mentioned", never "clear it".
    `bank_code` is not written itself; it scopes the others: which bank's wording
    `description` belongs to (without one it is dropped, decision-log #33) and which
    bank's entries `mappings` reads and writes (20260924000000_bank_scoped_mapping_entries).
    """

    mappings: dict[str, FieldMapping] | None = None
    file_prefix: str | None = None
    description: str | None = None
    bank_code: str | None = None


class AccountingConfigResponse(BaseModel):
    bank_code: str | None = None
    file_prefix: str | None = None
    file_source: str | None = None
    branch: str | None = None
    # When this bank's rules last changed (ISO timestamp); sent back as `base_version`.
    version: str | None = None
    mappings: dict[str, Any] = {}
    custom_types: list[str] = []
    bank_descriptions: dict[str, str] = {}
