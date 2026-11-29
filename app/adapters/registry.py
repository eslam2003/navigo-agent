"""Live adapters per booking task (a browser must survive between chat messages, e.g. OTP)."""

import asyncio
import logging
from collections.abc import Callable

from app.adapters.base import SiteAdapter
from app.adapters.session_store import SessionStore
from app.agent.catalog import SITES

log = logging.getLogger(__name__)

AdapterFactory = Callable[[str, dict | None], SiteAdapter]


def default_factory(site: str, storage_state: dict | None) -> SiteAdapter:
    kind = SITES[site].adapter
    if kind == "playwright:mock":
        from app.adapters.mock_playwright import MockSitePlaywrightAdapter

        return MockSitePlaywrightAdapter(storage_state=storage_state)
    raise ValueError(f"no adapter for {kind!r}")


class AdapterRegistry:
    def __init__(self, sessions: SessionStore, factory: AdapterFactory = default_factory):
        self.sessions = sessions
        self.factory = factory
        self._live: dict[str, SiteAdapter] = {}
        self._lock = asyncio.Lock()

    async def get(self, task_id: str, user_id: int, site: str) -> SiteAdapter:
        async with self._lock:
            if task_id not in self._live:
                self._live[task_id] = self.factory(site, self.sessions.load(user_id, site))
            return self._live[task_id]

    def peek(self, task_id: str) -> SiteAdapter | None:
        return self._live.get(task_id)

    async def save_session(self, task_id: str, user_id: int, site: str) -> None:
        adapter = self._live.get(task_id)
        if adapter is not None:
            self.sessions.save(user_id, site, await adapter.export_state())

    async def close(self, task_id: str) -> None:
        adapter = self._live.pop(task_id, None)
        if adapter is not None:
            try:
                await adapter.close()
            except Exception:  # closing must never break the flow
                log.exception("closing adapter for task %s failed", task_id)
