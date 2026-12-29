"""Email Automation: the Settings API, plus the ingest job trigger.

Contract: docs/CARMEN_INTEGRATION.md section 2 (settings) and 3 (outcomes). The settings
screen is ours, `#/CreditCardOCR/email-settings` (decision-log #34), opened from Carmen's
menu; it calls these routes with the user's Carmen token, and Carmen itself calls
`/settings/token` and `/notifications`.

**Carmen authenticates with the logged-in user's own Carmen token**, sent as
`Authorization: <token>` with no scheme label, the same mechanism as `/auth/exchange`.
No key for us to issue: every customer runs their own Carmen installation.

`uri`/`bu` in the payload are not claims we verify against a scope; they are what the
token is proven *against*. Acting on a host requires a credential that host's own Carmen
accepts, and one host is one corporate group, which is the ownership boundary.

`uri` is the full Carmen origin, as sent to `/auth/exchange`; the tenant is the pair
(host, bu) (`_tenant_host`).

The `Bearer <admin jwt>` path is ours, for operators fixing a customer's settings. It has
no Carmen to prove against, so its boundary is `configs:write` (checked in `_caller`) and
`tenant_scope` (checked in `_resolve`, where a request becomes a concrete tenant). A
signed token is authentication; on its own it authorises nothing here, as under `/admin`.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.admin_session import AdminPrincipal
from app.auth.session import extract_user_id_from_token
from app.database import get_db
from app.exceptions import FieldValidationError, ValidationError
from app.models.identity import Tenant
from app.models.schemas.email_automation import URI_DOC, SettingsIn, TokenIn
from app.routers.admin.deps import decode_admin_principal, require_maintenance_auth

# ponytail: private imports across routers. validate_uri / validate_token raise
# HTTPException and the login path depends on those exact codes, so extracting them is a
# real refactor; do it when something else needs them too.
from app.routers.auth import ensure_tenant, validate_token, validate_uri
from app.services.email_automation import credential, ingest
from app.services.email_automation import ingest_settings as es
from app.services.shared import notification as notification_service
from app.services.shared.rate_limit import InMemoryRateLimiter

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/carmen", tags=["Email Automation"])

# A Carmen-token request costs a DB read, a DNS lookup and an outbound call to the
# customer's Carmen before the caller is known to be genuine. Three guards keep it cheap:
#   1. reject anything that cannot be a Carmen token
#   2. per-IP limit, then a global ceiling (per-IP alone fails against distributed
#      traffic; the ceiling also stops us flooding a customer's Carmen)
#   3. remember rejected tokens briefly
# A volumetric DDoS belongs at the network edge.

_settings_limiter = InMemoryRateLimiter(max_calls=20, window_seconds=60.0)
_probe_ceiling = InMemoryRateLimiter(max_calls=300, window_seconds=60.0)

_MAX_TOKEN_LEN = 512
_REJECTED_TTL = 30.0
_rejected: dict[str, float] = {}


def _token_is_plausible(token: str) -> bool:
    """Cheap shape check, no I/O.

    A Carmen token is `<hash>|<user_uuid>` (auth.session.extract_user_id_from_token). The
    separator is enough to drop junk; the UUID is not parsed, so a real credential is
    never rejected on thin evidence.
    """
    return 0 < len(token) <= _MAX_TOKEN_LEN and "|" in token


def _rejection_key(token: str, uri: str) -> str:
    return hashlib.sha256(f"{uri}\x00{token}".encode()).hexdigest()


def _recently_rejected(key: str) -> bool:
    expires = _rejected.get(key)
    if expires is None:
        return False
    if expires < time.monotonic():
        _rejected.pop(key, None)
        return False
    return True


def _remember_rejection(key: str) -> None:
    """Negative results only, never a success: a token accepted today may be revoked in a
    minute. A stale *no* costs nothing, since re-authenticating yields a different token.
    """
    now = time.monotonic()
    if len(_rejected) > 10_000:  # flood of distinct junk — drop what has expired
        for k, exp in list(_rejected.items()):
            if exp < now:
                del _rejected[k]
    _rejected[key] = now + _REJECTED_TTL


# The operator path's permission, for reads as well as writes. Not `configs:read`: the
# `viewer` role holds every `*:read` permission (20260615000002_seed_control_plane.sql),
# and a GET here returns the BU's `ingest_address`, which is itself the authorization to
# write a document into that BU's ledger (`ingest_settings._fresh_tag`).
_ADMIN_PERM = "configs:write"


@dataclass(frozen=True)
class Caller:
    actor: str  # audit trail: "user:<carmen uuid>" or "admin:<name>"
    carmen_token: str | None  # None = admin JWT, our own operator path
    # Set only on the admin path: `_resolve` needs `tenant_scope`. `_caller` never builds
    # `carmen_token is None and admin is None`, and `_resolve` refuses it rather than
    # reading the missing scope as "unrestricted".
    admin: AdminPrincipal | None = None


async def _caller(
    request: Request,
    authorization: str | None = Header(None),
) -> Caller:
    """Identify the caller.

    `Bearer <admin jwt>` is our own operator path. **Anything else is taken as a Carmen
    token, verbatim**, as `Authorization: <token>` everywhere in Carmen's world.

    For the Carmen path this is identification only: the proof is in `_resolve`, since
    which Carmen to ask is unknown until the payload is read. For the admin path the
    whole check is here plus `_resolve`'s scope test; a signed token authorises nothing
    on its own (`require_permission`, `require_maintenance_auth`).
    """
    raw = (authorization or "").strip()
    if not raw:
        raise HTTPException(status_code=401, detail="Authorization required")

    if raw.startswith("Bearer "):
        admin = decode_admin_principal(raw[7:].strip())
        if not admin.has_perm(_ADMIN_PERM):
            raise HTTPException(status_code=403, detail=f"Permission denied: {_ADMIN_PERM}")
        return Caller(
            actor=f"admin:{admin.username or admin.admin_id}", carmen_token=None, admin=admin
        )

    # A client that still sends the label keeps working.
    token = raw.removeprefix("CarmenToken ").strip()

    # Order matters: the free check, then the limiters, before _resolve spends a DB read
    # and an outbound call.
    if not _token_is_plausible(token):
        raise HTTPException(status_code=401, detail="Malformed Carmen token")
    _settings_limiter.check(request)
    _probe_ceiling.check(request, key="_global_probe")
    return Caller(actor=f"user:{extract_user_id_from_token(token)}", carmen_token=token)


def _tenant_host(uri: str) -> str:
    """The tenant's hostname, out of the origin Carmen sends: a lookup key, never a destination.

    Parsed as `/auth/exchange` parses it (`urlparse(validate_uri(uri)).hostname`, where
    `tenants.host` came from), so `tenant.host == hostname(uri)`; everything outbound
    starts from `tenants.host` via `_safe_carmen_uri`.

    Deliberately **not** `validate_uri`: its blocking `getaddrinfo` is a DNS lookup driven
    by unauthenticated input, the exposure the limiters bound. A bare hostname passes
    through unchanged (the old `host` value keeps working); a value naming no tenant is a 400.
    """
    value = uri.strip()
    try:
        parsed = urlparse(value).hostname
    except ValueError:  # e.g. "https://[::1" — urlsplit raises on a bad IPv6 literal
        parsed = None
    return (parsed or value).lower()


def _assert_in_scope(admin: AdminPrincipal | None, tenant: Tenant) -> None:
    """A tenant-scoped operator may act on that tenant and no other.

    `tenant_scope == ""` is global (`AdminPrincipal.is_global`) and passes. A missing
    principal is refused: `_caller` always sets one on the admin path, and reading "no
    scope recorded" as "every tenant" is the bug this closes.
    """
    if admin is None:
        raise HTTPException(status_code=403, detail="Caller has no proven identity")
    if not admin.is_global and admin.tenant_scope != str(tenant.id):
        raise HTTPException(status_code=403, detail="Outside this admin's tenant scope")


async def _resolve(
    db: AsyncSession, caller: Caller, uri: str, bu: str, *, create: bool = False
) -> Tenant:
    """The BU this request may act on — proven, not asserted.

    The token is checked against the Carmen instance the payload names, so claiming
    another company's host needs a credential that company's Carmen validates.
    `validate_token`'s 401 ("re-login") and 502 ("cannot reach Carmen") propagate
    unchanged: the settings screen tells them apart.

    The caller's `uri` is a lookup key that stops at `resolve_tenant`; the `origin` below
    is read off the tenant row and is the only value that leaves this process.

    The operator path proves nothing against Carmen; its boundary is `tenant_scope`.

    `create=True` (the writes of Carmen's PMS settings API) registers a BU that never
    opened the app, on the Carmen path only: an operator has no Carmen to prove a new BU
    against. The caller commits.
    """
    try:
        tenant = await es.resolve_tenant(db, _tenant_host(uri), bu)
    except ValidationError:
        if not (create and caller.carmen_token):
            raise
        host = await _prove_new(caller.carmen_token, uri)
        return await ensure_tenant(db, host, bu.strip().lower())
    if caller.carmen_token is None:
        _assert_in_scope(caller.admin, tenant)
        return tenant

    await _prove(caller.carmen_token, await _safe_carmen_uri(tenant))
    return tenant


async def _resolve_for_read(db: AsyncSession, caller: Caller, uri: str, bu: str) -> Tenant | None:
    """`_resolve` for a read that may meet a BU that never opened the app.

    On the Carmen path such a BU answers None once the token is proven: a read never
    creates a tenant (decision-log #44), the first write does. An operator still gets the
    400, as from `_resolve`.
    """
    if caller.carmen_token:
        try:
            await es.resolve_tenant(db, _tenant_host(uri), bu)
        except ValidationError:
            await _prove_new(caller.carmen_token, uri)
            return None
    return await _resolve(db, caller, uri, bu)


async def _prove(token: str, origin: str) -> None:
    """Carmen at `origin` accepts this token, or the request ends here."""
    key = _rejection_key(token, origin)
    if _recently_rejected(key):
        raise HTTPException(
            status_code=401, detail="Carmen token rejected — please re-login to Carmen"
        )
    try:
        await validate_token(token, origin)
    except HTTPException as exc:
        if exc.status_code == 401:
            # Only a definite "no" is remembered. A 502 means we could not ask.
            _remember_rejection(key)
        raise


async def _prove_new(token: str, uri: str) -> str:
    """Prove the token for a BU with no tenant, as `/auth/exchange` proves a login. Its host.

    `validate_uri` runs on the caller's `uri` here, DNS lookup included, which `_tenant_host`
    avoids; `/auth/exchange` takes the same exposure, and `_caller`'s limiters run first.
    """
    try:
        origin = await asyncio.to_thread(validate_uri, uri)
    except HTTPException as exc:
        raise FieldValidationError(
            [{"field": "carmen_uri", "code": "invalid_uri", "message": str(exc.detail)}]
        ) from exc
    await _prove(token, origin)
    return urlparse(origin).hostname or ""


async def _safe_carmen_uri(tenant: Tenant) -> str:
    """SSRF gate. Every server-side request we make on a caller's behalf goes through it.

    The origin is derived from `tenants.host`, which this same check produced at login, so
    the origin a token is validated against is the one we post with.

    `validate_uri` (routers/auth.py) is the `/auth/exchange` check: https only,
    ALLOWED_CARMEN_HOSTS, loopback/private-IP rejection including resolved addresses. Its
    400 is re-raised as the 422 field-error shape the settings screen renders inline.

    Runs in a thread: the check ends in a blocking `getaddrinfo`, and a slow DNS answer on
    the event loop would stall the whole worker.
    """
    candidate = f"https://{tenant.host}"
    try:
        return await asyncio.to_thread(validate_uri, candidate)
    except HTTPException as exc:
        raise FieldValidationError(
            [{"field": "carmen_uri", "code": "invalid_uri", "message": str(exc.detail)}]
        ) from exc


@router.get("/bank-codes")
async def read_bank_codes(db: AsyncSession = Depends(get_db), caller: Caller = Depends(_caller)):
    """Valid values for a rule's `bank_code` (section 2.3); not tenant-scoped, so no uri/bu.

    Reads the `banks` table the OCR wizard uses, so a bank added there shows up here.
    """
    return {"banks": await es.list_bank_codes(db)}


# Settings (§2.2 / §2.3)


@router.get("/settings")
async def read_settings(
    uri: str = Query(..., description=URI_DOC),
    bu: str = Query(...),
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
):
    tenant = await _resolve(db, caller, uri, bu)
    row = await es.get_settings(db, tenant)
    return await es.build_settings_response(db, tenant, row)


@router.get("/notifications")
async def read_notifications(
    uri: str = Query(..., description=URI_DOC),
    bu: str = Query(...),
    since: datetime | None = Query(
        None,
        description="ISO-8601. Anything created after it counts as new. Omit and 'new' "
        "means unread, which only our own in-app bell can clear.",
    ),
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
) -> dict[str, bool]:
    """Is there anything new for this BU? Poll substitute for the unbuilt section 3.2
    webhook (CARMEN_INTEGRATION.md).

    A badge, not a feed; the full list is the bell's job (`GET /api/v1/notifications`).
    Read-only: polling never marks anything read. **Pass `since`**: without it the answer
    is "has unread", which for a BU that never opens our app stays true forever.
    """
    tenant = await _resolve(db, caller, uri, bu)
    has = await notification_service.has_notification(db, tenant.id, since)  # type: ignore[arg-type]
    return {"has_notification": has}


@router.put("/settings")
async def write_settings(
    payload: SettingsIn,
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
):
    tenant = await _resolve(db, caller, payload.uri, payload.bu)
    row = await es.save_settings(db, tenant, payload)
    logger.info(
        "[email] Settings written for %s/%s by %s", tenant.host, tenant.bu_code, caller.actor
    )
    return await es.build_settings_response(db, tenant, row)


# The posting credential (§2.6)


@router.put("/settings/token")
async def write_token(
    payload: TokenIn,
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
):
    """Store the credential this BU's JVs are posted with.

    Verified against Carmen before it is stored, so a bad token is rejected on the
    customer's screen, not on a real document.

    `from_link` marks the token Carmen's menu link carried, offered on every open of the
    settings page (decision-log #35). It replaces the stored credential only if that no
    longer works (decision-log #45); a token set on purpose still replaces it.
    """
    tenant = await _resolve(db, caller, payload.uri, payload.bu)
    origin = await _safe_carmen_uri(tenant)
    store = credential.adopt_token if payload.from_link else credential.set_token
    row = await store(db, tenant, payload.token.get_secret_value(), origin, caller.actor)
    logger.info(
        "[email] Carmen token %s held for %s/%s by %s",
        row.carmen_token_fp,
        tenant.host,
        tenant.bu_code,
        caller.actor,
    )
    return credential.token_status(row)


@router.get("/settings/token")
async def read_token(
    uri: str = Query(..., description=URI_DOC),
    bu: str = Query(...),
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
):
    tenant = await _resolve(db, caller, uri, bu)
    return credential.token_status(await es.get_settings(db, tenant))


@router.delete("/settings/token", status_code=204)
async def delete_token(
    uri: str = Query(..., description=URI_DOC),
    bu: str = Query(...),
    db: AsyncSession = Depends(get_db),
    caller: Caller = Depends(_caller),
):
    """Drop our copy of the credential.

    This does NOT revoke it: only Carmen can, and a copy we deleted stays live elsewhere.
    """
    tenant = await _resolve(db, caller, uri, bu)
    await credential.clear_token(db, tenant, caller.actor)
    logger.info(
        "[email] Carmen token cleared for %s/%s by %s", tenant.host, tenant.bu_code, caller.actor
    )
    return Response(status_code=204)


@router.post("/email-ingest/run")
async def run_email_ingest(
    limit: int | None = Query(None, ge=1, le=100),
    _auth=Depends(require_maintenance_auth),
):
    """One mailbox poll. Same auth as every other cron-driven endpoint."""
    return await ingest.run_ingest(limit)


@router.post("/email-ingest/confirmations")
async def sweep_forwarding_confirmations(_auth=Depends(require_maintenance_auth)):
    """Follow any Gmail forwarding-confirmation link sitting in the mailbox.

    Scheduled every minute (`email-confirm`), unlike the document poll: it parses no
    attachment and opens IMAP only while a BU is mid-setup, and the customer is watching
    Gmail's "Awaiting verification" screen.

        select cron.schedule('email-confirm', '* * * * *', $$
        select net.http_post(
            url     := (select value #>> '{}' from system_configs
                         where key_name = 'app.base_url' limit 1)
                       || '/api/v1/carmen/email-ingest/confirmations',
            headers := jsonb_build_object(
                'Content-Type', 'application/json',
                'Authorization', 'Bearer ' || (select decrypted_secret
                    from vault.decrypted_secrets where name = 'internal_job_token' limit 1)),
            body    := '{}'::jsonb);
        $$);
    """
    return await ingest.sweep_confirmations()


@router.post("/email-ingest/purge")
async def purge_expired_mail(
    dry_run: bool = Query(False),
    _auth=Depends(require_maintenance_auth),
):
    """Move mail older than `IMAP_HOLD_DAYS` to the Trash (daily `email-mailbox-purge` cron).
    `dry_run` only counts. See `imap.purge_expired`."""
    return await ingest.purge_mailbox(dry_run=dry_run)


@router.post("/email-ingest/health")
async def check_token_health(
    db: AsyncSession = Depends(get_db),
    _auth=Depends(require_maintenance_auth),
):
    """Re-prove every BU's Carmen credential.

    Carmen's token has no expiry, so a revocation is silent until a real document fails;
    this is the substitute for an expiry date. Scheduled daily 02:15 by
    20260828000000_email_token_health_cron.sql.

    The ingest poll runs every 10 minutes, not 5: attachments are processed serially, so a
    full `imap_batch_size` batch takes roughly 3-5 minutes and polls must not overlap.

    The cron jobs share this shape:

        select cron.schedule('email-token-health', '15 2 * * *', $$
        select net.http_post(
            url     := (select value #>> '{}' from system_configs
                         where key_name = 'app.base_url' limit 1)
                       || '/api/v1/carmen/email-ingest/health',
            headers := jsonb_build_object(
                'Content-Type', 'application/json',
                'Authorization', 'Bearer ' || (select decrypted_secret
                    from vault.decrypted_secrets where name = 'internal_job_token' limit 1)),
            body    := '{}'::jsonb);
        $$);

    Use `value #>> '{}'`, not `trim(both '"' …)` — see 20260715010000_fix_cron_sql_bugs.sql,
    where that exact copy-paste silently disabled every HTTP cron job for months.
    """
    return await credential.sweep_token_health(db)
