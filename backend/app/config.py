"""
Application configuration — loads settings from .env file.
"""

import logging
import re
from pathlib import Path

from cryptography.fernet import Fernet as _Fernet
from pydantic import model_validator
from pydantic_settings import BaseSettings

_config_logger = logging.getLogger(__name__)

_WEAK_JWT_SECRETS = {
    "dev-ocr-jwt-secret-change-in-production",
    "secret",
    "changeme",
    "",
}
_WEAK_FERNET_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

# Patterns that match (nearly) every origin — catastrophic when combined with
# credentialed CORS, so we refuse to start with one of these in production.
_WILDCARD_REGEX_PATTERNS = {".*", ".+", "^.*$", "^.+$", "(.*)", ".*?"}


def _read_version() -> str:
    """App version from the repo-root VERSION file — the single source of truth.

    ponytail: a bare file, not a packaging tool, because the frontend (vite.config.ts)
    has to read the same number and neither side should parse the other's manifest.
    Falls back to "dev" so a partial checkout or a wheel without the file still boots.
    """
    try:
        return (Path(__file__).parents[2] / "VERSION").read_text().strip() or "dev"
    except OSError:
        return "dev"


def is_wildcard_origin_regex(pattern: str | None) -> bool:
    """True if the CORS origin regex effectively matches any origin."""
    if not pattern:
        return False
    return pattern.strip() in _WILDCARD_REGEX_PATTERNS


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    # OpenRouter API
    openrouter_api_key: str = ""
    # Comma-separated OpenRouter keys. OpenRouter rate-limits per key, so several keys
    # multiply throughput. Empty falls back to openrouter_api_key (openrouter_api_keys_list).
    openrouter_api_keys: str = ""
    # Per-key concurrency caps. Vision and text get separate semaphores so a burst of
    # suggestions never starves extractions. In-memory per process: under
    # `uvicorn --workers N` the real per-key cap is N × these values.
    llm_vision_concurrency_per_key: int = 6
    llm_text_concurrency_per_key: int = 6
    # Max seconds a request waits for a free slot before LLMCapacityError (429 +
    # Retry-After). 0 = wait indefinitely.
    llm_max_queue_wait_seconds: float = 10.0
    openrouter_ocr_model: str = "google/gemini-2.5-flash-lite"
    openrouter_ap_invoice_model: str = "google/gemini-3.1-flash-lite"
    # Non-Google on purpose: `llm_text_provider_allowlist` below names no provider that
    # serves a Google model, so a Google model here 404s (`text_model_unroutable`).
    openrouter_suggestion_model: str = "deepseek/deepseek-v4-flash"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Sent as OpenRouter `provider` preferences on EVERY request (llm/client.py): the
    # technical enforcement of the consent modal's no-training promise, independent of
    # the dashboard toggles. Do not relax without updating UserConsentModal +
    # docs/SECURITY_PDPA_CHECKLIST.md.
    llm_data_collection: str = "deny"  # "allow" | "deny"
    # Strict Zero-Data-Retention routing. Off: OpenRouter rejects a request outright when
    # the model has no ZDR endpoint (e.g. served only via Google AI Studio).
    llm_require_zdr: bool = False
    # Comma-separated OpenRouter provider slugs; empty = no restriction. Pins the
    # non-Google text model to US-jurisdiction hosts; vision is Google-only already.
    llm_text_provider_allowlist: str = "fireworks,deepinfra,digitalocean"
    llm_vision_provider_allowlist: str = ""
    # Provider display names OpenRouter may report (case-insensitive substrings); a call
    # routed elsewhere raises llm_provider_out_of_policy. Empty = alerting disabled.
    # ponytail: flat set, split per-kind only if a provider serves both kinds and we need to tell them apart.
    llm_expected_providers: str = "Google,DeepInfra,Fireworks,DigitalOcean"

    # Informational label; the engine is the OpenRouter vision LLM.
    ocr_engine: str = "openrouter_vision"

    # Application
    app_debug: bool = False
    # /docs, /redoc and /openapi.json map the whole API. Dev/QA set it (the deploy check
    # reads /openapi.json); prod leaves it off. Independent of app_debug.
    expose_api_docs: bool = False
    # Empty default = no regex origin matching. NEVER default to ".*" — combined with
    # allow_credentials it would let any site call the API with cookies/auth.
    allowed_origin_regex: str = ""
    allowed_origins: str = "http://localhost:3010"

    # Trust X-Forwarded-For for client IP (rate-limit / admin-lockout / audit). Only
    # behind a trusted reverse proxy; when False the spoofable header is ignored.
    trust_proxy: bool = False
    # Trusted proxy hops in front of the app. With trust_proxy on, the client IP is read
    # this many entries from the RIGHT of X-Forwarded-For (the end a client cannot
    # spoof). Render is 1; 2 with Cloudflare in front.
    trusted_proxy_hops: int = 1

    # Upload
    max_file_size_mb: int = 5

    # VAT rates the fee-invoice normalizer may meet. First = assumed when the document
    # does not reveal one. Thai 7% is a decree-reduced 10%; 0.10 stays so a lapse or a
    # 10% document is not misclassified. Zero-VAT documents are detected structurally.
    vat_rates: str = "0.07,0.10"

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/carmen_ai"

    # SSRF allowlist for the client-supplied Carmen origin at /auth/exchange:
    # comma-separated hostnames, no scheme. Empty accepts any public host.
    allowed_carmen_hosts: str = ""

    # Carmen AR posting (admin order review). SECRETS, never in system_configs. Admin
    # has no per-session Carmen token, so a service credential is used. carmen_ar_url is
    # the full interfacePostAR endpoint; empty disables posting ("not configured").
    carmen_ar_url: str = ""
    carmen_ar_token: str = ""  # value for the Authorization header

    # From the repo-root VERSION file; the APP_VERSION env overrides.
    app_version: str = _read_version()

    # session_encryption_key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    ocr_jwt_secret: str = "dev-ocr-jwt-secret-change-in-production"
    session_encryption_key: str = _WEAK_FERNET_KEY
    # Keys SESSION_ENCRYPTION_KEY replaced, comma-separated: they still decrypt, never
    # encrypt. Set only while rotating (app/utils/crypto.py, docs/KEY_ROTATION.md).
    session_encryption_keys_old: str = ""
    session_ttl_hours: float = 0.5

    # Separate secret so a user-token leak cannot forge admin JWTs. Empty falls back to
    # ocr_jwt_secret (dev only; production refuses to boot).
    admin_jwt_secret: str = ""

    # Read by `python -m app.bootstrap_admin`; unset them after bootstrapping.
    admin_bootstrap_username: str = ""
    admin_bootstrap_password: str = ""

    log_json: bool = False

    # Seconds to wait before cancelling background tasks on shutdown.
    shutdown_grace_seconds: int = 5

    # Presented by pg_net cron jobs as Bearer; must match vault.secrets
    # 'internal_job_token'. Secret: .env only, never system_configs.
    internal_job_token: str = ""

    # One mailbox for every tenant; the BU is the +tag subaddress (ocr+<tag>@...).
    email_ingest_address: str = "ocr@carmensoftware.com"
    imap_host: str = ""  # empty = ingestion disabled (dev default)
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    # Messages per poll, each possibly costing LLM calls. Also the memory ceiling:
    # `fetch_pending` holds the whole batch, attachments included, so this ×
    # MAX_FILE_SIZE_MB is resident at the peak.
    imap_batch_size: int = 10
    # How far back a poll looks (IMAP `SEARCH ... SINCE`): the retry window for mail the
    # pipeline hands back undecided (BU off, out of package, module disabled). Bounded so
    # mail nobody will accept is not re-fetched forever; a poller down longer than this
    # loses real mail too (#/admin/email cron health catches it). Decision-log #50.
    imap_hold_days: int = 14

    # Dev only: production gets a per-BU token through PUT /carmen/settings.
    carmen_dev_token: str = ""

    # OneApp FileService (slip upload). SECRETS, never system_configs. Empty disables slip storage.
    file_service_url: str = ""
    file_service_api_key: str = ""  # X-Api-Key access key (fsc_...)

    @property
    def vat_rates_list(self) -> list[float]:
        """Supported VAT rates (0 < r < 1), first = primary. Falls back to [0.07]."""
        out: list[float] = []
        for tok in self.vat_rates.split(","):
            tok = tok.strip()
            try:
                r = float(tok)
            except ValueError:
                continue
            if 0 < r < 1:
                out.append(r)
        return out or [0.07]

    @property
    def allowed_carmen_hosts_list(self) -> list[str]:
        """Lowercased Carmen host allowlist (empty list = not configured)."""
        return [h.strip().lower() for h in self.allowed_carmen_hosts.split(",") if h.strip()]

    @property
    def openrouter_api_keys_list(self) -> list[str]:
        """Resolved list of OpenRouter API keys for the capacity pool.

        Prefers the comma-separated `openrouter_api_keys`; falls back to the single
        `openrouter_api_key`. De-duplicates while preserving order and drops blanks.
        Always returns at least one entry (possibly an empty string if nothing is set,
        so the pool still constructs and surfaces auth errors at call time, not import).
        """
        raw = (
            [k.strip() for k in self.openrouter_api_keys.split(",")]
            if self.openrouter_api_keys
            else []
        )
        keys = [k for k in raw if k]
        if not keys and self.openrouter_api_key:
            # OPENROUTER_API_KEY=key1,key2 works without OPENROUTER_API_KEYS.
            keys = [k.strip() for k in self.openrouter_api_key.split(",") if k.strip()]
        deduped = list(dict.fromkeys(keys))
        return deduped or [self.openrouter_api_key]

    @model_validator(mode="after")
    def _openrouter_key_from_pool(self) -> "Settings":
        """Either variable alone is a configured key.

        The "is a key set?" checks read `openrouter_api_key` while the calls use
        `openrouter_api_keys_list`, so the single key borrows the pool's first.
        """
        if not self.openrouter_api_key:
            self.openrouter_api_key = self.openrouter_api_keys_list[0]
        return self

    @property
    def llm_text_provider_allowlist_list(self) -> list[str]:
        """Parsed text-model provider slug allowlist (empty = no restriction)."""
        return [p.strip() for p in self.llm_text_provider_allowlist.split(",") if p.strip()]

    @property
    def llm_vision_provider_allowlist_list(self) -> list[str]:
        """Parsed vision-model provider slug allowlist (empty = no restriction)."""
        return [p.strip() for p in self.llm_vision_provider_allowlist.split(",") if p.strip()]

    @property
    def llm_expected_providers_list(self) -> list[str]:
        """Parsed expected resolved-provider display names (empty = alerting off)."""
        return [p.strip() for p in self.llm_expected_providers.split(",") if p.strip()]

    class Config:
        env_file = Path(__file__).parent.parent / ".env"
        env_file_encoding = "utf-8"
        # Stale .env entries from removed features must not crash startup.
        extra = "ignore"


settings = Settings()


def text_model_unroutable(model: str, allowlist: list[str]) -> bool:
    """The text model pinned to providers none of which serves it.

    OpenRouter answers every such call with `404 No allowed providers`, and the GL
    suggestion swallows the failure: documents park with empty pickers and nothing says
    why. Google models are served only by `google-vertex` / `google-ai-studio`, and those
    serve nothing else — so either side of the pairing can break it.
    """
    if not allowlist:
        return False
    google = [p for p in allowlist if p.lower().startswith("google")]
    others = [p for p in allowlist if not p.lower().startswith("google")]
    return not (google if model.startswith("google/") else others)


# Every environment, not only production: a Google suggestion model fails silently.
if text_model_unroutable(
    settings.openrouter_suggestion_model, settings.llm_text_provider_allowlist_list
):
    _config_logger.critical(
        "OPENROUTER_SUGGESTION_MODEL=%r, but LLM_TEXT_PROVIDER_ALLOWLIST=%r names no provider "
        "that serves it — every AI GL suggestion will fail (OpenRouter 404) and documents "
        "will park with empty pickers. The pairing decided on 2026-07-13 is "
        "deepseek/deepseek-v4-flash with fireworks,deepinfra,digitalocean.",
        settings.openrouter_suggestion_model,
        settings.llm_text_provider_allowlist,
    )


def normalize_origin_regex(raw: str) -> str:
    """Clean a CORS origin regex pasted into a .env / hosting dashboard field.

    Strips an accidentally pasted `KEY=` prefix, surrounding quotes, and — the one
    that actually bit us — whitespace. A trailing newline compiles fine and then
    matches NOTHING, so every origin is silently blocked with no error logged.
    """
    raw = raw.strip()
    if raw.startswith("ALLOWED_ORIGIN_REGEX="):
        raw = raw[len("ALLOWED_ORIGIN_REGEX=") :]
    return raw.strip().strip("'\"").strip()


if settings.allowed_origin_regex:
    settings.allowed_origin_regex = normalize_origin_regex(settings.allowed_origin_regex)

# A bad pattern would crash the app on its first request.
if settings.allowed_origin_regex:
    try:
        re.compile(settings.allowed_origin_regex)
    except re.error as exc:
        _config_logger.error(
            "ALLOWED_ORIGIN_REGEX %r is invalid (%s); falling back to None (no regex matching).",
            settings.allowed_origin_regex,
            exc,
        )
        settings.allowed_origin_regex = None  # type: ignore[assignment]

# Skipped when app_debug=True (CI / local dev).
if not settings.app_debug and settings.ocr_jwt_secret in _WEAK_JWT_SECRETS:
    raise RuntimeError(
        "OCR_JWT_SECRET is set to a known-weak default. "
        "Set a strong random secret in your .env before starting."
    )

# Every environment: a non-Fernet old key would otherwise fail mid-rotation.
for _old in (k.strip() for k in settings.session_encryption_keys_old.split(",") if k.strip()):
    try:
        _Fernet(_old.encode())
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "SESSION_ENCRYPTION_KEYS_OLD holds a value that is not a Fernet key "
            "(comma-separate several; see docs/KEY_ROTATION.md)."
        ) from exc

if not settings.app_debug and settings.session_encryption_key == _WEAK_FERNET_KEY:
    raise RuntimeError(
        "SESSION_ENCRYPTION_KEY is set to the placeholder value. "
        'Generate a real key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
    )

# Production guards, only when app_debug=False. Wildcard CORS and weak or shared admin
# secrets refuse to boot; the rest only log, since a pilot may run without them.
if not settings.app_debug:
    _origins = [o.strip() for o in settings.allowed_origins.split(",") if o.strip()]
    # HARD FAIL: a wildcard origin regex lets any site call the API.
    if is_wildcard_origin_regex(settings.allowed_origin_regex):
        raise RuntimeError(
            f"ALLOWED_ORIGIN_REGEX={settings.allowed_origin_regex!r} matches any origin — "
            "refusing to start in production. Set ALLOWED_ORIGINS to your exact frontend "
            "origin(s), or a tightly-scoped regex (e.g. ^https://app\\.example\\.com$)."
        )
    _cors_unset = not settings.allowed_origin_regex and (
        not _origins or _origins == ["http://localhost:3010"]
    )
    if _cors_unset:
        _config_logger.critical(
            "CORS is not configured for production: ALLOWED_ORIGINS is still the localhost "
            "default and ALLOWED_ORIGIN_REGEX is empty. Set them to your real frontend origin(s) "
            "before exposing the API."
        )
    if "*" in _origins:
        _config_logger.critical(
            "ALLOWED_ORIGINS contains '*' — credentialed CORS is disabled and any origin is "
            "allowed. Set explicit origins for production."
        )
    if not settings.allowed_carmen_hosts_list:
        # Tenants self-host Carmen on arbitrary domains, so an allowlist is impractical.
        # validate_uri's DNS resolution + internal-IP block contains SSRF; only blind
        # SSRF to public hosts remains.
        _config_logger.warning(
            "ALLOWED_CARMEN_HOSTS is empty — /auth/exchange accepts any *public* Carmen host; "
            "internal/private targets are still blocked by the DNS-resolution check."
        )
    # HARD FAIL: admin and user tokens must not share a signing key.
    if not settings.admin_jwt_secret:
        raise RuntimeError(
            "ADMIN_JWT_SECRET is empty in production — admin JWTs would fall back to "
            "OCR_JWT_SECRET (shared signing key). Set a separate strong secret."
        )
    if settings.admin_jwt_secret == settings.ocr_jwt_secret:
        raise RuntimeError(
            "ADMIN_JWT_SECRET must differ from OCR_JWT_SECRET to prevent token confusion "
            "between user and admin tokens."
        )
    # Warning only: a pilot may relax it deliberately, but it breaks the consent modal's promise.
    if settings.llm_data_collection != "deny":
        _config_logger.critical(
            "LLM_DATA_COLLECTION=%r (not 'deny') — customer documents may be routed to "
            "providers that collect/train on them, contradicting the consent-modal "
            "no-training promise. Set LLM_DATA_COLLECTION=deny for the pilot.",
            settings.llm_data_collection,
        )

# Managed Postgres hands out libpq URLs; SQLAlchemy needs an explicit driver and
# asyncpg's connect() rejects libpq-only params (sslmode, channel_binding).


def _normalize_pg_url(url: str) -> str:
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    if not url:
        return url
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]

    parts = urlsplit(url)
    qs = parse_qsl(parts.query, keep_blank_values=True)
    cleaned: list[tuple[str, str]] = []
    for k, v in qs:
        kl = k.lower()
        if kl == "sslmode":
            # asyncpg takes no verify-ca/verify-full here.
            cleaned.append(("ssl", "require" if v in ("verify-ca", "verify-full") else v))
        elif kl == "channel_binding":
            # asyncpg negotiates SCRAM channel binding itself.
            continue
        elif kl in {"ssl", "options", "application_name", "connect_timeout"}:
            cleaned.append((k, v))
        else:
            continue

    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(cleaned), parts.fragment))


settings.database_url = _normalize_pg_url(settings.database_url)
