"""Postgres checkpointer for the booking graph (Phase 7).

Pending decisions (confirm_slot / confirm_payment / login_required) now survive a bot restart.
Checkpoints hold personal data (full name, slot, booking reference), so every blob is
Fernet-encrypted with the app key ring before it reaches Postgres. Credentials never enter graph
state (tests/test_booking_flow.py asserts this), so they cannot reach a checkpoint either.

The tables come from LangGraph's own migrations, run by `python -m app.db.migrate` with the
owner role; the app role only reads and writes rows, so `setup()` is never called here.

Event loops: psycopg's async mode cannot run on Windows' ProactorEventLoop, which Playwright
needs. So the real AsyncPostgresSaver lives on its own SelectorEventLoop in a daemon thread, and
`ThreadLoopSaver` forwards each call there. Same code path on Linux, so it is always tested.
"""

import asyncio
import contextlib
import selectors
import threading
from collections.abc import AsyncIterator, Coroutine, Mapping, Sequence
from typing import Any

from cryptography.fernet import InvalidToken
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.crypto import fernet
from app.db import libpq_url

CIPHER_NAME = "fernet"


class FernetCipher:
    """LangGraph CipherProtocol over our MultiFernet key ring (rotation-aware)."""

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        return CIPHER_NAME, fernet().encrypt(plaintext)

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        if ciphername != CIPHER_NAME:
            raise ValueError(f"unknown checkpoint cipher {ciphername!r}")
        try:
            return fernet().decrypt(ciphertext)
        except InvalidToken as e:
            raise ValueError("checkpoint blob cannot be decrypted with the current key ring") from e


def encrypted_serde() -> EncryptedSerializer:
    return EncryptedSerializer(FernetCipher())


def selector_loop() -> asyncio.AbstractEventLoop:
    """A loop psycopg can use on every platform."""
    return asyncio.SelectorEventLoop(selectors.SelectSelector())


class LoopThread:
    """A private event loop running in a daemon thread."""

    def __init__(self, name: str = "pg-checkpointer"):
        self.loop = selector_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name=name, daemon=True)
        self._thread.start()

    async def run(self, coro: Coroutine) -> Any:
        """Await `coro` on the private loop from any other loop."""
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self.loop))

    def stop(self) -> None:
        async def cancel_leftovers() -> None:
            me = asyncio.current_task()
            tasks = [t for t in asyncio.all_tasks() if t is not me]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(cancel_leftovers(), self.loop).result(timeout=5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=5)
        if not self._thread.is_alive():
            self.loop.close()


class ThreadLoopSaver(BaseCheckpointSaver):
    """Forwards the async checkpointer API to a saver living on a LoopThread."""

    def __init__(self, inner: AsyncPostgresSaver, runner: LoopThread):
        super().__init__(serde=inner.serde)
        self.inner = inner
        self.runner = runner

    async def aget_tuple(self, config):
        return await self.runner.run(self.inner.aget_tuple(config))

    async def alist(self, config, *, filter=None, before=None, limit=None):
        async def collect():
            return [
                t async for t in self.inner.alist(config, filter=filter, before=before, limit=limit)
            ]

        for item in await self.runner.run(collect()):
            yield item

    async def aput(self, config, checkpoint, metadata, new_versions):
        return await self.runner.run(self.inner.aput(config, checkpoint, metadata, new_versions))

    async def aput_writes(self, config, writes: Sequence[tuple[str, Any]], task_id, task_path=""):
        return await self.runner.run(self.inner.aput_writes(config, writes, task_id, task_path))

    async def adelete_thread(self, thread_id: str) -> None:
        return await self.runner.run(self.inner.adelete_thread(thread_id))

    async def aprune(self, thread_ids: Sequence[str], *, strategy: str = "keep_latest") -> None:
        return await self.runner.run(self.inner.aprune(thread_ids, strategy=strategy))

    async def aget_delta_channel_history(self, *, config, channels) -> Mapping[str, Any]:
        return await self.runner.run(
            self.inner.aget_delta_channel_history(config=config, channels=channels)
        )

    def get_next_version(self, current, channel):
        return self.inner.get_next_version(current, channel)


@contextlib.asynccontextmanager
async def open_checkpointer(database_url: str) -> AsyncIterator[ThreadLoopSaver]:
    """A pooled Postgres checkpointer on the app role, usable from any event loop."""
    runner = LoopThread()

    async def open_pool() -> AsyncConnectionPool:
        pool = AsyncConnectionPool(
            libpq_url(database_url),
            min_size=1,
            max_size=5,
            open=False,
            # connect_timeout: without it psycopg async can hang forever on connect (seen on
            # Windows with "localhost"; with it the attempt completes immediately).
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "connect_timeout": 10,
            },
        )
        await pool.open(wait=True, timeout=15)
        return pool

    try:
        pool = await runner.run(open_pool())
        try:
            yield ThreadLoopSaver(AsyncPostgresSaver(pool, serde=encrypted_serde()), runner)
        finally:
            await runner.run(pool.close())
    finally:
        runner.stop()
