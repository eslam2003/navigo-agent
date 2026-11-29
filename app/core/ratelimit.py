"""Async rate limiting + retry with exponential backoff and full jitter."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")


class RetryableError(Exception):
    """Transient failure (429 / 5xx / timeout). `retry_after` is a server hint in seconds."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class AsyncRateLimiter:
    """Limits concurrency and enforces a minimum interval between call starts."""

    def __init__(self, max_concurrency: int = 1, min_interval: float = 0.0):
        self._sem = asyncio.Semaphore(max_concurrency)
        self._lock = asyncio.Lock()
        self._min_interval = min_interval
        self._last = 0.0
        self._cooldown_until = 0.0

    def cooldown(self, seconds: float) -> None:
        """Make every caller wait (e.g. after a 429)."""
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + seconds)

    async def __aenter__(self):
        await self._sem.acquire()
        async with self._lock:
            now = time.monotonic()
            wait = max(self._last + self._min_interval, self._cooldown_until) - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
        return self

    async def __aexit__(self, *exc):
        self._sem.release()


def backoff_delay(attempt: int, base: float = 2.0, cap: float = 60.0) -> float:
    """Full-jitter exponential backoff: uniform(0, min(cap, base * 2**attempt))."""
    return random.uniform(0, min(cap, base * (2**attempt)))


async def with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    max_retries: int,
    limiter: AsyncRateLimiter | None = None,
    base: float = 2.0,
    cap: float = 60.0,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> T:
    sleep = sleep or asyncio.sleep  # resolved at call time (patchable in tests)
    attempt = 0
    while True:
        try:
            if limiter:
                async with limiter:
                    return await fn()
            return await fn()
        except RetryableError as e:
            if attempt >= max_retries:
                raise
            delay = max(backoff_delay(attempt, base, cap), e.retry_after or 0.0)
            if limiter and e.retry_after:
                limiter.cooldown(e.retry_after)
            log.warning(
                "transient error (%s); retry %d/%d in %.1fs", e, attempt + 1, max_retries, delay
            )
            await sleep(delay)
            attempt += 1
