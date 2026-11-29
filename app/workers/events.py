"""Worker -> bot events over a Redis list (durable: events wait if the bot is down)."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)
EVENTS_KEY = "navigo:events"


class EventQueue:
    """In-memory queue (tests)."""

    def __init__(self):
        self.items: list[dict] = []

    def publish(self, event: dict) -> None:
        self.items.append(event)


class RedisEventQueue:
    def __init__(self, redis_client, key: str = EVENTS_KEY):
        self.r = redis_client
        self.key = key

    def publish(self, event: dict) -> None:
        self.r.lpush(self.key, json.dumps(event))


async def consume_events(
    async_redis,
    handler: Callable[[dict], Awaitable[None]],
    key: str = EVENTS_KEY,
    stop: asyncio.Event | None = None,
) -> None:
    """Bot-side loop: BRPOP events and hand them to the coordinator, one at a time."""
    while not (stop and stop.is_set()):
        try:
            item = await async_redis.brpop([key], timeout=1)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("event queue read failed; retrying in 2s")
            await asyncio.sleep(2)
            continue
        if not item:
            continue
        try:
            await handler(json.loads(item[1]))
        except Exception:
            log.exception("handling monitoring event failed")
