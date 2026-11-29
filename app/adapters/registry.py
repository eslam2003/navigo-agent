"""Live adapters per booking task (a browser must survive between chat messages, e.g. OTP)."""

import asyncio
import logging
from collections.abc import Callable

from app.adapters.base import SiteAdapter
from app.adapters.session_store import SessionStore
from app.agent.catalog import SITES

log = logging.getLogger(__name__)

AdapterFactory = Callable[[str, dict | None], SiteAdapter]
ADAPTER_MODES = ("playwright", "browser_use")


def default_factory(site: str, storage_state: dict | None) -> SiteAdapter:
    """Deterministic adapter (used by the monitoring worker and by default)."""
    kind = SITES[site].adapter
    if kind == "playwright:mock":
        from app.adapters.mock_playwright import MockSitePlaywrightAdapter

        return MockSitePlaywrightAdapter(storage_state=storage_state)
    if kind == "generic":
        return browser_use_factory(site, storage_state)
    raise ValueError(f"no adapter for {kind!r}")


def browser_use_factory(site: str, storage_state: dict | None) -> SiteAdapter:
    """LLM-driven adapter (Phase 6): only when forced, it costs LLM calls."""
    from app.adapters.browser_use_adapter import BrowserUseAdapter
    from app.core.config import get_settings

    sd = SITES[site]
    base = get_settings().mock_site_url if site == "mock" else None
    return BrowserUseAdapter(
        base,
        storage_state,
        site_key=site,
        services={s.code: s.name for s in sd.services},
    )


class AdapterRegistry:
    def __init__(
        self,
        sessions: SessionStore,
        factory: AdapterFactory = default_factory,
        *,
        mode_for: Callable[[int], str] | None = None,
        forced_factory: AdapterFactory = browser_use_factory,
    ):
        """mode_for(user_id) -> "playwright" | "browser_use". Without it, always `factory`."""
        self.sessions = sessions
        self.factory = factory
        self.mode_for = mode_for
        self.forced_factory = forced_factory
        self._live: dict[str, SiteAdapter] = {}
        self._lock = asyncio.Lock()

    async def get(self, task_id: str, user_id: int, site: str) -> SiteAdapter:
        async with self._lock:
            if task_id not in self._live:
                mode = self.mode_for(user_id) if self.mode_for else "playwright"
                factory = self.forced_factory if mode == "browser_use" else self.factory
                log.info("task %s: %s adapter for site %s", task_id, mode, site)
                self._live[task_id] = factory(site, self.sessions.load(user_id, site))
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
