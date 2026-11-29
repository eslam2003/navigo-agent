"""Phase 7 persistence: Postgres ledger, audit sink, encrypted checkpoints.

Offline tests run the SQLAlchemy code on SQLite (aiosqlite). Tests marked `pg` need the local
Postgres from docker compose and run only with RUN_PG=1 (they use the real .env URLs).
"""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import audit as audit_log
from app.db.audit_sink import drain_once, purge_old
from app.db.checkpoint import FernetCipher, encrypted_serde
from app.db.ledger import PgBookingLedger
from app.db.models import audit_log as audit_table
from app.db.models import bookings, metadata


@pytest.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as c:
        await c.run_sync(metadata.create_all)
    yield eng
    await eng.dispose()


# ------------------------------------------------------------------ ledger


async def test_ledger_claim_complete_get(engine):
    led = PgBookingLedger(engine)
    assert await led.claim("1:passport:s1")
    assert not await led.claim("1:passport:s1")  # second claimer loses
    assert await led.in_progress("1:passport:s1")
    assert await led.get("1:passport:s1") is None
    await led.complete("1:passport:s1", {"ref": "MB-0001", "paid": False})
    assert await led.get("1:passport:s1") == {"ref": "MB-0001", "paid": False}
    assert not await led.claim("1:passport:s1")  # done: never booked again


async def test_ledger_survives_a_new_instance(engine):
    """A restarted bot (new ledger object, same DB) still sees the booking."""
    await PgBookingLedger(engine).claim("1:visa:v4")
    await PgBookingLedger(engine).complete("1:visa:v4", {"ref": "MB-0009"})
    assert (await PgBookingLedger(engine).get("1:visa:v4"))["ref"] == "MB-0009"


async def test_ledger_release_allows_a_new_claim(engine):
    led = PgBookingLedger(engine)
    assert await led.claim("2:passport:s1")
    await led.release("2:passport:s1")
    assert await led.claim("2:passport:s1")


async def test_ledger_release_never_drops_a_done_booking(engine):
    led = PgBookingLedger(engine)
    await led.claim("2:passport:s2")
    await led.complete("2:passport:s2", {"ref": "MB-1"})
    await led.release("2:passport:s2")
    assert await led.get("2:passport:s2") == {"ref": "MB-1"}


async def test_ledger_concurrent_claims_have_one_winner(engine):
    led = PgBookingLedger(engine)
    wins = await asyncio.gather(*[led.claim("3:passport:s1") for _ in range(8)])
    assert sum(wins) == 1


async def test_ledger_abandoned_claim_can_be_taken_over(engine):
    led = PgBookingLedger(engine, claim_ttl_seconds=60)
    assert await led.claim("4:passport:s1")
    assert not await led.claim("4:passport:s1")  # fresh claim is respected
    async with engine.begin() as c:  # simulate a crash 2 minutes ago
        await c.execute(
            update(bookings).values(claimed_at=datetime.now(UTC) - timedelta(minutes=2))
        )
    assert await led.claim("4:passport:s1")
    assert not await led.claim("4:passport:s1")


async def test_ledger_booking_is_encrypted_at_rest(engine):
    led = PgBookingLedger(engine)
    await led.claim("5:passport:s1")
    await led.complete("5:passport:s1", {"ref": "MB-SECRET-REF"})
    async with engine.connect() as c:
        raw = (await c.execute(select(bookings.c.booking))).scalar()
    assert b"MB-SECRET-REF" not in bytes(raw)


async def test_ledger_delete_user(engine):
    led = PgBookingLedger(engine)
    for k in ("6:passport:a", "6:visa:b", "7:passport:a"):
        await led.claim(k)
    assert await led.delete_user(6) == 2
    assert await led.in_progress("7:passport:a")
    assert not await led.in_progress("6:passport:a")


# ------------------------------------------------------------------ audit sink


@pytest.fixture
def redis_pair():
    server = fakeredis.FakeServer()
    sync = fakeredis.FakeRedis(server=server, decode_responses=True)
    aio = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
    audit_log.configure(sync)
    yield sync, aio
    audit_log.configure(None)


async def test_audit_events_reach_postgres(engine, redis_pair):
    sync, aio = redis_pair
    audit_log.audit("booking_done", user=42, ref_len=7)
    audit_log.audit("access_denied", user=99)
    sync.rpush(audit_log.OUTBOX_KEY, "not json")  # malformed lines are dropped, not stuck
    assert await drain_once(aio, engine) == 3
    assert sync.llen(audit_log.OUTBOX_KEY) == 0
    assert len(audit_log.recent()) == 2  # the capped Redis view is unchanged
    async with engine.connect() as c:
        rows = (await c.execute(select(audit_table).order_by(audit_table.c.id))).all()
    assert [(r.event, r.user_id) for r in rows] == [("booking_done", 42), ("access_denied", 99)]
    assert rows[0].fields == {"ref_len": 7}


async def test_audit_sink_failure_keeps_the_outbox(redis_pair):
    sync, aio = redis_pair
    audit_log.audit("login_ok", user=1)
    broken = create_async_engine("sqlite+aiosqlite:///:memory:")  # no tables: insert fails
    with pytest.raises(Exception):  # noqa: B017
        await drain_once(aio, broken)
    await broken.dispose()
    assert sync.llen(audit_log.OUTBOX_KEY) == 1  # nothing lost


async def test_audit_retention(engine):
    old = datetime.now(UTC) - timedelta(days=400)
    async with engine.begin() as c:
        await c.execute(
            audit_table.insert(),
            [
                {"ts": old, "event": "login_ok", "user_id": 1, "fields": {}},
                {"ts": datetime.now(UTC), "event": "login_ok", "user_id": 1, "fields": {}},
            ],
        )
    assert await purge_old(engine, 365) == 1


# ------------------------------------------------------------------ checkpoint encryption


def test_checkpoint_serde_encrypts_and_round_trips():
    serde = encrypted_serde()
    state = {"full_name": "Mona Example", "slot": {"id": "passport-2"}}
    kind, blob = serde.dumps_typed(state)
    assert b"Mona Example" not in blob and "fernet" in kind
    assert serde.loads_typed((kind, blob)) == state


def test_checkpoint_cipher_rejects_unknown_cipher():
    with pytest.raises(ValueError):
        FernetCipher().decrypt("aes", b"x")


# ------------------------------------------------------------------ real Postgres (RUN_PG=1)

pg = pytest.mark.skipif(os.environ.get("RUN_PG") != "1", reason="needs Postgres; set RUN_PG=1")


def _real_settings():
    """The real .env URLs and key ring (conftest replaces only Telegram/Gemini/encryption)."""
    from app.core.config import Settings

    return Settings(_env_file=".env")


@pg
async def test_pg_pending_confirmation_survives_restart(tmp_path, monkeypatch):
    """Start a booking, 'restart' (new checkpointer + runner), then confirm: it books once."""
    from app.adapters.registry import AdapterRegistry
    from app.adapters.session_store import SessionStore
    from app.agent.graph import GraphDeps
    from app.agent.intent import BookingIntent
    from app.agent.runner import BookingRunner
    from app.db import libpq_url
    from app.db.checkpoint import open_checkpointer
    from tests.fakes import FakeAdapter, FakeSite

    url = _real_settings().database_url.get_secret_value()
    eng = create_async_engine(url)
    site = FakeSite({"passport": [2]})
    sessions = SessionStore(tmp_path)
    sessions.save(1, "mock", {"ok": True})
    intent = BookingIntent(action="book", service="passport", date_flexible=True)
    task = f"pgtest-{os.getpid()}-{datetime.now(UTC).timestamp()}"
    key = "1:passport:passport-2"
    led = PgBookingLedger(eng)
    await led.delete_user(1)
    try:

        def runner(cp):
            reg = AdapterRegistry(sessions, lambda s, st: FakeAdapter(site, st))
            return BookingRunner(GraphDeps(reg, led), cp)

        async with open_checkpointer(url) as cp:
            out = await runner(cp).start(task, 1, intent, "Mona Example")
            assert out.waiting_for["type"] == "confirm_slot"
        async with open_checkpointer(url) as cp:  # the bot restarted
            r2 = runner(cp)
            assert (await r2.waiting_for(task))["type"] == "confirm_slot"
            out = await r2.resume(task, "confirm", expect="confirm_slot")
            assert out.status == "booked" and site.book_calls == 1
            assert await r2.resume(task, "confirm", expect="confirm_slot") is None

        from psycopg import AsyncConnection

        from app.db.checkpoint import selector_loop

        async def raw_blobs() -> list[bytes]:
            async with await AsyncConnection.connect(libpq_url(url), connect_timeout=10) as c:
                cur = await c.execute(
                    "SELECT blob FROM checkpoint_blobs WHERE thread_id = %s AND blob IS NOT NULL",
                    (task,),
                )
                return [bytes(r[0]) for r in await cur.fetchall()]

        blobs = await asyncio.get_running_loop().run_in_executor(
            None, lambda: asyncio.run(raw_blobs(), loop_factory=selector_loop)
        )
        assert blobs and not any(b"Mona Example" in b for b in blobs)

        async with open_checkpointer(url) as cp:  # /deletemydata removes the thread
            await runner(cp).forget(1, [task])
            assert await cp.aget_tuple({"configurable": {"thread_id": task}}) is None
        assert await led.get(key) is None
    finally:
        await led.delete_user(1)
        await eng.dispose()


@pg
async def test_pg_app_role_cannot_change_schema_or_rewrite_audit():
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    eng = create_async_engine(_real_settings().database_url.get_secret_value())
    try:
        for stmt in (
            "CREATE TABLE evil (x int)",
            "UPDATE audit_log SET event = 'x' WHERE false",
            "DELETE FROM alembic_version WHERE false",
            "DROP TABLE bookings",
        ):
            with pytest.raises(DBAPIError, match=r"permission denied|must be owner"):
                async with eng.begin() as c:
                    await c.execute(text(stmt))
    finally:
        await eng.dispose()


@pg
async def test_pg_audit_drain_into_real_table():
    eng = create_async_engine(_real_settings().database_url.get_secret_value())
    server = fakeredis.FakeServer()
    aio = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
    marker = f"pgtest_{os.getpid()}"
    line = json.dumps({"ts": datetime.now(UTC).timestamp(), "event": marker, "user": None})
    await aio.rpush(audit_log.OUTBOX_KEY, line)
    try:
        assert await drain_once(aio, eng) == 1
        async with eng.connect() as c:
            n = (
                await c.execute(select(audit_table.c.id).where(audit_table.c.event == marker))
            ).all()
        assert len(n) == 1
    finally:
        async with eng.begin() as c:  # retention-style DELETE is allowed for the app role
            await c.execute(audit_table.delete().where(audit_table.c.event == marker))
        await eng.dispose()


def test_libpq_url_maps_scheme_and_localhost():
    from app.db import libpq_url

    assert libpq_url("postgresql+asyncpg://u:p@w@localhost:5432/b") == (
        "postgresql://u:p@w@127.0.0.1:5432/b"
    )
    assert libpq_url("postgresql+asyncpg://u@postgres:5432/b") == "postgresql://u@postgres:5432/b"
