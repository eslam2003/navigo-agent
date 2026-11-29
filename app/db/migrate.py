"""Schema migrations (Phase 7). Run: `python -m app.db.migrate` (idempotent).

Uses DATABASE_ADMIN_URL (owner role `booking`); the app role `navigo_app` can never change the
schema. Steps:
1. Alembic `upgrade head` (our tables: bookings, audit_log).
2. LangGraph's checkpoint migrations (checkpoints, checkpoint_blobs, checkpoint_writes, ...).
3. Privileges for navigo_app: DML on app tables, but audit_log is append-only (no UPDATE) and the
   migration bookkeeping tables are read-only.
"""

import asyncio
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config

from app.core.logging import setup_logging
from app.db import admin_url, libpq_url
from app.db.checkpoint import selector_loop

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]

GRANTS = """
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO navigo_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO navigo_app;
REVOKE UPDATE ON audit_log FROM navigo_app;
REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM navigo_app;
REVOKE INSERT, UPDATE, DELETE ON checkpoint_migrations FROM navigo_app;
"""


def alembic_upgrade(url: str, revision: str = "head") -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.attributes["url"] = url
    command.upgrade(cfg, revision)


async def checkpoint_setup_and_grants(url: str) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(
        libpq_url(url), autocommit=True, connect_timeout=10
    ) as conn:
        await AsyncPostgresSaver(conn).setup()
        role = await (
            await conn.execute("SELECT 1 FROM pg_roles WHERE rolname='navigo_app'")
        ).fetchone()
        if role is None:
            log.warning("role navigo_app missing: run docker/postgres/init/10-app-role.sh")
            return
        for stmt in filter(None, (s.strip() for s in GRANTS.split(";"))):
            await conn.execute(stmt)


def main() -> None:
    setup_logging()
    url = admin_url()
    alembic_upgrade(url)
    # psycopg async needs a selector loop (Windows defaults to Proactor)
    asyncio.run(checkpoint_setup_and_grants(url), loop_factory=selector_loop)
    log.info("migrations done (alembic head, langgraph checkpoints, navigo_app grants)")


if __name__ == "__main__":
    main()
