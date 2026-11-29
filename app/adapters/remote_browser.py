"""Client for the isolated browser launcher (security part 4).

When BROWSER_LAUNCHER_URL is set, adapters never start Chromium in this process: they ask the
launcher (in the hardened browser container) for a fresh browser and attach over CDP through the
launcher's proxy. Without it (local Windows dev), adapters launch Chromium locally as before.
"""

import httpx

from app.core.config import get_settings


def remote_enabled() -> bool:
    return bool(get_settings().browser_launcher_url)


class RemoteBrowser:
    """One leased browser. `cdp_url` works for Playwright connect_over_cdp and browser-use."""

    def __init__(self):
        s = get_settings()
        if not s.browser_launcher_url or s.browser_launcher_token is None:
            raise RuntimeError("BROWSER_LAUNCHER_URL and BROWSER_LAUNCHER_TOKEN are required")
        self.base = s.browser_launcher_url.rstrip("/")
        self._auth = {"Authorization": f"Bearer {s.browser_launcher_token.get_secret_value()}"}
        self.id: str | None = None

    @property
    def cdp_url(self) -> str:
        return f"{self.base}/b/{self.id}"

    async def acquire(self) -> str:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{self.base}/browsers", headers=self._auth)
            r.raise_for_status()
            self.id = r.json()["id"]
        return self.cdp_url

    async def release(self) -> None:
        if self.id is None:
            return
        async with httpx.AsyncClient(timeout=30) as c:
            await c.delete(f"{self.base}/browsers/{self.id}", headers=self._auth)
        self.id = None
