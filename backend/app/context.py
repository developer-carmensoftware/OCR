"""Request-scoped context variables, set by auth/dependencies.py per authenticated request.

tenant_id is the single FK used for all data isolation; carmen_user_id is Carmen's user
UUID (external, no FK in our DB).
"""

import logging
from contextvars import ContextVar

current_tenant_id: ContextVar[str] = ContextVar("current_tenant_id", default="")

current_carmen_user_id: ContextVar[str] = ContextVar("current_carmen_user_id", default="")
current_username: ContextVar[str] = ContextVar("current_username", default="")

current_ocr_session_id: ContextVar[str] = ContextVar("current_ocr_session_id", default="")
current_carmen_token: ContextVar[str] = ContextVar("current_carmen_token", default="")
current_carmen_uri: ContextVar[str] = ContextVar("current_carmen_uri", default="")

# Set by route handlers once the target document is known.
current_document_ref: ContextVar[str] = ContextVar("current_document_ref", default="")

current_scheduler_tenant: ContextVar[str] = ContextVar("current_scheduler_tenant", default="")

# Set by PerformanceMiddleware per request.
current_request_id: ContextVar[str] = ContextVar("current_request_id", default="")


def require_tenant() -> str:
    """Return the current tenant_id or raise TenantContextMissing.

    Call at the entry of every service touching tenant-scoped data, so a missing context
    is a loud 500 instead of a silent cross-tenant query with tenant_id=''.
    """
    tid = current_tenant_id.get("")
    if not tid:
        from app.exceptions import TenantContextMissing

        raise TenantContextMissing("tenant_id not set in request context")
    return tid


class RequestIdFilter(logging.Filter):
    """Injects current_request_id into every log record; attach once to the root logger."""

    def filter(self, record: logging.LogRecord) -> bool:
        rid = current_request_id.get("")
        record.request_id = f"{rid} " if rid else ""
        return True
