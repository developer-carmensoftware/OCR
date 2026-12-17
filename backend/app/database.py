"""
Database setup: one shared PostgreSQL database, multi-tenant via tenant_id FKs.

The app never creates the database or its schema; schema is owned by
supabase/migrations/*.sql (`supabase db push`).

Engine: one AsyncEngine, created lazily, pool sized for Supavisor's connection cap.
async_session() returns a session (`async with async_session() as db:`); get_db() is the
FastAPI dependency yielding a committed session.
"""

import logging
from collections.abc import AsyncGenerator

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings

logger = logging.getLogger(__name__)


def _db_root_url() -> str:
    """Return the connection URL with the password masked, for logging."""
    url = settings.database_url
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        if "@" in rest:
            creds, host = rest.split("@", 1)
            if ":" in creds:
                user = creds.split(":", 1)[0]
                return f"{scheme}://{user}:***@{host}"
    return url


_ENGINE = None
_SESSION_FACTORY: async_sessionmaker[AsyncSession] | None = None


def _get_engine():
    global _ENGINE, _SESSION_FACTORY
    if _ENGINE is None:
        # Transaction-mode poolers (Supavisor on 6543) cannot take prepared statements.
        connect_args: dict = {}
        db_url = settings.database_url
        if "pooler" in db_url or "6543" in db_url:
            connect_args["statement_cache_size"] = 0
            if "?" in db_url:
                db_url += "&prepared_statement_cache_size=0"
            else:
                db_url += "?prepared_statement_cache_size=0"

        _ENGINE = create_async_engine(
            db_url,
            echo=settings.app_debug,
            pool_pre_ping=True,
            # Supavisor session mode (port 5432) holds one Postgres backend per pooled
            # connection, so pool_size+max_overflow must stay under the project's limit
            # of 15. 5+5=10 leaves slack for scripts and admin sessions; prevents
            # EMAXCONNSESSION (docs/LOAD_TEST_REPORT_V2.md section 6.1).
            pool_size=5,
            max_overflow=5,
            pool_recycle=1800,  # before the pooler's idle timeout drops the connection
            connect_args=connect_args,
        )

        # Hard ceiling on any query, admin analytics included: with 10 pooled
        # connections, a few hung queries exhaust the pool for the whole app.
        #
        # Not connect_args server_settings, and not a "connect" listener: Supavisor drops
        # startup-packet parameters and resets session GUCs on a reused pooled connection
        # between logical sessions (verified), so the SET is re-applied on every checkout.
        @event.listens_for(_ENGINE.sync_engine, "checkout")
        def _set_statement_timeout(dbapi_connection, connection_record, connection_proxy):
            cursor = dbapi_connection.cursor()
            cursor.execute("SET statement_timeout = '30000'")

        _SESSION_FACTORY = async_sessionmaker(
            _ENGINE,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        logger.debug("Engine created for carmen_ai")
    return _ENGINE


def async_session() -> AsyncSession:
    _get_engine()
    assert _SESSION_FACTORY is not None
    return _SESSION_FACTORY()


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    _get_engine()
    assert _SESSION_FACTORY is not None
    async with _SESSION_FACTORY() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


class Base(DeclarativeBase):
    pass


_DB_INITIALIZED = False


async def ensure_db() -> None:
    """Verify DB connectivity at startup; later calls are no-ops."""
    global _DB_INITIALIZED
    if _DB_INITIALIZED:
        return

    engine = _get_engine()
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))

    _DB_INITIALIZED = True


async def provision_tenant(_tenant: str = "") -> None:
    await ensure_db()
