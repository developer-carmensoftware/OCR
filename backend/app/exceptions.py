"""Typed application exceptions; the global handler in factory.py maps each to its HTTP status."""


class LLMServiceError(RuntimeError):
    """The LLM provider cannot serve us (network, key, rate limit, retired model). → 503

    `str(exc)` is the cause, kept for the log and `ocr_tasks.error_message`; the response
    carries `public_message` instead, and `code` lets the wizards name the AI service.
    """

    code = "llm_unavailable"
    public_message = (
        "The AI service is temporarily unavailable. This is not a problem with your file. "
        "Please try again later."
    )


class LLMParseError(RuntimeError):
    """LLM returned content that could not be parsed as JSON. → 422

    The default message is what the end user reads: `_error_response` puts `str(exc)`
    straight into the response `detail`.
    """

    def __init__(
        self,
        message: str = (
            "Could not read this document. Please try again, or upload a clearer photo or PDF."
        ),
    ):
        super().__init__(message)


class ModuleDisabled(RuntimeError):
    """This module has been turned off for the tenant by an admin. → 403

    Opt-out: enforced only on an explicit enabled=False tenant_modules row; no row means allowed.
    """

    def __init__(self, module_id: str = ""):
        self.module_id = module_id
        super().__init__("This module is turned off for your account. Contact your administrator.")


class ExtractionError(RuntimeError):
    """Document could not be processed (unsupported format, blank page). → 422"""


class DuplicateDocumentError(RuntimeError):
    """Document number already exists and overwrite was not requested. → 409

    Its `code` rides in the error body, so a client can tell "this is a copy" from the other
    409s (a lost race, a claim someone else holds) without reading the sentence.
    """

    code = "duplicate_document"


class CarmenServiceError(RuntimeError):
    """Carmen Cloud API call failed. → 503"""


class ValidationError(RuntimeError):
    """Request data failed business-level validation. → 400"""


class FieldValidationError(ValidationError):
    """One or more per-field failures → 422 with an `errors` list.

    Distinct from ValidationError (a single 400 message) because the settings screen
    renders these inline against the field that caused them.
    """

    def __init__(self, errors: list[dict]):
        self.errors = errors
        super().__init__("; ".join(e.get("message", "") for e in errors) or "Validation failed")


class NotFoundError(RuntimeError):
    """Requested resource does not exist (or is soft-deleted). → 404"""


class ConflictError(RuntimeError):
    """Resource is in a state that conflicts with the requested action. → 409

    `code` and `errors` (the 422 `errors[]` shape) go out in the body when a caller has to
    tell one conflict from another, or knows the field that caused it.
    """

    def __init__(self, message: str, *, code: str | None = None, errors: list[dict] | None = None):
        self.code = code
        self.errors = errors
        super().__init__(message)


class InsufficientCredits(RuntimeError):
    """Subscription allowance spent (or absent) and the credit balance is empty. → 402

    Distinct from RequestRateLimitExceeded (429): the tenant should buy documents, not slow down.
    """

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id
        super().__init__(
            "No documents left — the plan allowance is spent and the credit balance "
            "is empty. Purchase a plan or a credit pack to continue."
        )


class RequestRateLimitExceeded(RuntimeError):
    """Caller has exceeded per-IP request rate limit. → 429"""

    def __init__(
        self, message: str = "Too many requests — please slow down.", retry_after: int = 60
    ):
        self.retry_after = retry_after
        super().__init__(message)


class LLMCapacityError(RuntimeError):
    """All LLM key slots stayed saturated past llm_max_queue_wait_seconds. → 429 + Retry-After

    Distinct from RequestRateLimitExceeded (per-IP): the LLM concurrency pool itself is full.
    """

    def __init__(self, retry_after: int = 5):
        self.retry_after = retry_after
        super().__init__("Service is at capacity — please retry shortly.")


class FileTooLargeError(ValidationError):
    """Uploaded file exceeds the configured size limit. → 413"""


class PdfPasswordRequired(ValidationError):
    """PDF is encrypted and no correct password was supplied. → 400

    Its ``code`` lets the frontend prompt for the password.
    """

    code = "pdf_password_required"

    def __init__(self, message: str = "This PDF is password-protected. Please enter its password."):
        super().__init__(message)


class TenantContextMissing(RuntimeError):
    """Service called without tenant context: a wiring bug, hence 500. Raised by require_tenant()."""
