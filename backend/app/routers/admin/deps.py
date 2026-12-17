"""Shared dependencies for all admin endpoints."""

import hmac

from fastapi import Depends, Header, HTTPException

from app.auth.admin_session import AdminPrincipal, decode_admin_jwt
from app.config import settings
from app.services.admin.auth import get_admin_jwt_secret


def decode_admin_principal(token: str) -> AdminPrincipal:
    """A bare admin JWT → the principal it names. Raises 401 on anything else.

    The one place a signed token becomes an identity, so `perms` and `tenant_scope` cannot
    be dropped by a caller that only wanted a username. What the principal may *do* is the
    caller's job (`require_permission`, `has_perm`).
    """
    try:
        payload = decode_admin_jwt(token, get_admin_jwt_secret())
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid or expired admin token") from None

    aid = payload.get("aid", "")
    if not aid:
        raise HTTPException(status_code=401, detail="Malformed admin token")

    return AdminPrincipal(
        admin_id=str(aid),
        # ponytail: email fallback covers 8h-TTL tokens issued before deploy; delete after rollout
        username=str(payload.get("username") or payload.get("email") or ""),
        roles=list(payload.get("roles") or []),
        perms=set(payload.get("perms") or []),
        tenant_scope=str(payload.get("tenant_scope", "")),
        mfa_passed=bool(payload.get("mfa_passed", True)),
    )


def get_current_admin(
    authorization: str = Header(..., description="Bearer <admin_jwt>"),
) -> AdminPrincipal:
    """Decode and validate an admin JWT into an AdminPrincipal; no DB access, claims are in the token."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authorization header must be 'Bearer <token>'")
    return decode_admin_principal(authorization[7:])


def require_permission(resource: str, action: str):
    """Dependency factory checking the admin holds a permission:
    `Depends(require_permission("banks", "write"))`."""
    perm_id = f"{resource}:{action}"

    def _check(admin: AdminPrincipal = Depends(get_current_admin)) -> AdminPrincipal:
        if not admin.has_perm(perm_id):
            raise HTTPException(
                status_code=403,
                detail=f"Permission denied: {perm_id}",
            )
        return admin

    return _check


# Machine-auth dependency (maintenance endpoints callable by pg_net)


def require_maintenance_auth(
    authorization: str | None = Header(None, alias="Authorization"),
) -> AdminPrincipal | None:
    """Accept an admin JWT (configs:write) or the internal job token, for maintenance
    endpoints pg_net cron jobs call. The token compare is constant-time. Returns None
    for machine callers."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization required")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authorization must be 'Bearer <token>'")

    token = authorization[7:]

    if settings.internal_job_token and hmac.compare_digest(
        token.encode(), settings.internal_job_token.encode()
    ):
        return None

    admin = decode_admin_principal(token)
    if not admin.has_perm("configs:write"):
        raise HTTPException(status_code=403, detail="Permission denied: configs:write")
    # Every route behind this acts on every BU at once (encryption backfill and rotation,
    # the mailbox purge, summary rebuilds), so a BU-scoped admin may not start one, whatever
    # its permissions (decision-log #50).
    if not admin.is_global:
        raise HTTPException(status_code=403, detail="A global admin is required for this job")
    return admin
