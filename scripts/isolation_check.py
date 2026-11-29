"""Verify the isolated browser setup from INSIDE the internal network (security part 4).

    docker compose --profile isolated run --rm isolation-check

1. A full booking on mock_site through a launcher browser (Playwright adapter, remote mode).
2. The browser itself has no internet: an external page fails at the network level, with our
   request guard disabled, so only the network isolation is being tested.
3. Every leased browser is released.
Prints PASS/FAIL lines only; exit code 0 = all passed.
"""

import asyncio
import json
import os
import sys
import urllib.request

from app.adapters.base import LoginStatus
from app.adapters.mock_playwright import MockSitePlaywrightAdapter
from app.adapters.remote_browser import RemoteBrowser

results: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    results.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}")


def admin_get(path: str) -> dict:
    site = os.environ["MOCK_SITE_URL"]
    if not site.startswith(("http://", "https://")):
        raise SystemExit("MOCK_SITE_URL must be http(s)")
    req = urllib.request.Request(site + path, headers={"X-Admin-Token": os.environ["ADMIN_TOKEN"]})
    # Scheme checked above.
    return json.loads(urllib.request.urlopen(req, timeout=10).read())  # nosec B310


async def booking_through_isolated_browser() -> None:
    site = os.environ["MOCK_SITE_URL"]
    async with MockSitePlaywrightAdapter(site) as a:
        status = await a.login("demo", "demo123")
        check("login reaches OTP step via the isolated browser", status is LoginStatus.OTP_REQUIRED)
        otp = (await asyncio.to_thread(admin_get, "/admin/otp/demo"))["otp"]
        await a.submit_otp(otp)
        check("session valid after OTP", await a.check_session())
        slots = await a.list_slots("passport")
        check("slots listed", len(slots) > 0)
        result = await a.book(slots[0], "Isolation Check")
        check("booking confirmed with a reference", result.ref.startswith("MB-"))


async def browser_has_no_internet() -> None:
    from playwright.async_api import async_playwright

    remote = RemoteBrowser()
    url = await remote.acquire()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(url)
            page = await browser.contexts[0].new_page()
            for target in ("https://example.com/", "http://1.1.1.1/"):
                try:
                    await page.goto(target, timeout=8000)
                    check(f"browser cannot reach {target}", False)
                except Exception:
                    check(f"browser cannot reach {target}", True)
            # Fresh page: a timed-out navigation can still commit its chrome-error page later
            # and interrupt the next goto on the same page.
            await page.close()
            page = await browser.contexts[0].new_page()
            await page.goto(os.environ["MOCK_SITE_URL"] + "/login", timeout=8000)
            check("browser can reach mock_site", "Sign in" in await page.content())
            await browser.close()
    finally:
        await remote.release()
    import httpx

    async with httpx.AsyncClient(timeout=5) as c:
        running = (await c.get(f"{os.environ['BROWSER_LAUNCHER_URL']}/healthz")).json()
    check("all leased browsers released", running["running"] == 0)


async def main() -> int:
    await booking_through_isolated_browser()
    await browser_has_no_internet()
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
