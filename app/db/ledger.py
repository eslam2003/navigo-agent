"""Postgres booking ledger (Phase 7): idempotency for (user, service, slot) across restarts.

Same contract as the in-memory `BookingLedger`:
- `claim` succeeds for exactly one caller per key (the primary key decides races).
- `release` drops an in-progress claim (the booking did not happen).
- `complete` records the booking; later `get` returns it, so a repeated `book` never books twice.

A claim left behind by a crash mid-booking would block that slot forever, so a claim older than
LEDGER_CLAIM_TTL_SECONDS may be taken over (an atomic conditional UPDATE, so only one wins).
The booking JSON is Fernet-encrypted (key ring); it holds the reference and the slot.
"""

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.crypto import fernet
from app.db.models import bookings

IN_PROGRESS = "in_progress"
DONE = "done"


def _user_of(key: str) -> int:
    return int(key.split(":", 1)[0])


class PgBookingLedger:
    def __init__(self, engine: AsyncEngine, claim_ttl_seconds: float = 900):
        self.engine = engine
        self.claim_ttl = timedelta(seconds=claim_ttl_seconds)

    async def claim(self, key: str) -> bool:
        now = datetime.now(UTC)
        try:
            async with self.engine.begin() as c:
                await c.execute(
                    insert(bookings).values(
                        key=key, user_id=_user_of(key), state=IN_PROGRESS, claimed_at=now
                    )
                )
            return True
        except IntegrityError:
            pass
        async with self.engine.begin() as c:  # take over an abandoned claim, atomically
            res = await c.execute(
                update(bookings)
                .where(
                    bookings.c.key == key,
                    bookings.c.state == IN_PROGRESS,
                    bookings.c.claimed_at < now - self.claim_ttl,
                )
                .values(claimed_at=now)
            )
            return res.rowcount == 1

    async def complete(self, key: str, booking: dict) -> None:
        now = datetime.now(UTC)
        token = fernet().encrypt(json.dumps(booking).encode())
        values = {"state": DONE, "booking": token, "completed_at": now}
        async with self.engine.begin() as c:
            res = await c.execute(update(bookings).where(bookings.c.key == key).values(**values))
            if res.rowcount == 0:  # claim row vanished (e.g. /deletemydata raced): record anyway
                await c.execute(
                    insert(bookings).values(
                        key=key, user_id=_user_of(key), claimed_at=now, **values
                    )
                )

    async def release(self, key: str) -> None:
        async with self.engine.begin() as c:
            await c.execute(
                delete(bookings).where(bookings.c.key == key, bookings.c.state == IN_PROGRESS)
            )

    async def get(self, key: str) -> dict | None:
        async with self.engine.connect() as c:
            row = (
                await c.execute(
                    select(bookings.c.booking).where(
                        bookings.c.key == key, bookings.c.state == DONE
                    )
                )
            ).first()
        if row is None or row.booking is None:
            return None
        return json.loads(fernet().decrypt(bytes(row.booking)))

    async def in_progress(self, key: str) -> bool:
        async with self.engine.connect() as c:
            state = (
                await c.execute(select(bookings.c.state).where(bookings.c.key == key))
            ).scalar()
        return state == IN_PROGRESS

    async def delete_user(self, user_id: int) -> int:
        async with self.engine.begin() as c:
            res = await c.execute(delete(bookings).where(bookings.c.user_id == user_id))
        return res.rowcount
