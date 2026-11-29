"""Postgres persistence (Phase 7): engine helpers.

The app connects as the least-privilege role in DATABASE_URL (DML only). Schema changes run
only through `python -m app.db.migrate`, which uses DATABASE_ADMIN_URL (the owner role).
"""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings


def libpq_url(url: str) -> str:
    """SQLAlchemy URL -> plain libpq URL for psycopg ("postgresql+asyncpg://" -> "postgresql://").

    `localhost` becomes 127.0.0.1: compose publishes Postgres on 127.0.0.1 only, and psycopg's
    async connect tries ::1 first and waits for the full connect_timeout before falling back.
    """
    scheme, sep, rest = url.partition("://")
    userinfo, at, hostpart = rest.rpartition("@")
    if hostpart.startswith("localhost:") or hostpart.startswith("localhost/"):
        hostpart = "127.0.0.1" + hostpart[len("localhost") :]
    return f"{scheme.split('+', 1)[0]}{sep}{userinfo}{at}{hostpart}"


def app_engine() -> AsyncEngine:
    url = get_settings().database_url.get_secret_value()
    return create_async_engine(url, pool_size=5, max_overflow=5, pool_pre_ping=True)


def admin_url() -> str:
    s = get_settings()
    if s.database_admin_url is None:
        raise SystemExit("DATABASE_ADMIN_URL is not set: migrations need the owner role")
    return s.database_admin_url.get_secret_value()
