"""Diagnose why Nusuk's auth endpoint answers HTTP 406 (investigation only, no login).

    .venv/Scripts/python.exe scripts/nusuk_probe.py [--browsers]

Low volume by design: one request per variant, 6 s apart, public URLs only, no credentials,
no cookies carried over between variants. Prints status, the server/CDN markers and the shape of
the answer (Cloudflare challenge page vs. the application's own JSON error). Never prints cookie
values, tokens or the request reference.

Variants isolate one factor at a time:
- plain HTTP clients with an honest User-Agent and different Accept headers (content negotiation);
- the Playwright-bundled Chromium, headless and headed (what codegen used);
- the installed Google Chrome driven by Playwright (`channel="chrome"`): same automation, different
  browser build. This is a diagnostic comparison only, not a way around any protection.
"""

import asyncio
import json
import re
import sys

import httpx

HOME = "https://www.nusuk.sa/"
AUTH = "https://services.nusuk.sa/nusuk-svc/auth/login"
GAP = 6.0
_REF = re.compile(r"[A-Za-z0-9-]{16,}")


def describe(status: int, headers: dict, body: str) -> str:
    h = {k.lower(): v for k, v in headers.items()}
    ctype = h.get("content-type", "").split(";")[0]
    parts = [f"status={status}", f"type={ctype}", f"server={h.get('server', '-')}"]
    if "cf-mitigated" in h:
        parts.append(f"cf-mitigated={h['cf-mitigated']}")
    if "cf-ray" in h:
        parts.append("via=cloudflare")
    if ctype.endswith("json"):
        try:
            r = json.loads(body).get("response", {})
            desc = _REF.sub("<ref>", str(r.get("responseDesc", "")))[:90]
            parts.append(f"app-json code={r.get('responseCode')!s} desc={desc!r}")
        except ValueError:
            parts.append("json?")
    elif "html" in ctype:
        m = re.search(r"<title>(.*?)</title>", body, re.S | re.I)
        title = (m.group(1).strip() if m else "")[:60]
        challenge = "challenge-platform" in body and ("Just a moment" in body or "cf-chl" in body)
        parts.append(f"title={title!r}" + (" CLOUDFLARE-CHALLENGE" if challenge else ""))
    return " ".join(parts)


async def http_variants() -> None:
    variants = {
        "httpx Accept */*": {"Accept": "*/*"},
        "httpx Accept html (navigation-like)": {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ar,en;q=0.8",
        },
        "httpx Accept json": {"Accept": "application/json"},
    }
    ua = {"User-Agent": "NaviGo-diagnostic/0.1 (personal use)"}
    for name, hdrs in variants.items():
        async with httpx.AsyncClient(timeout=20, follow_redirects=False, headers=ua) as c:
            try:
                r = await c.get(AUTH, headers=hdrs)
                print(f"[{name}] AUTH: {describe(r.status_code, dict(r.headers), r.text)}")
                if r.is_redirect:
                    print(f"    -> redirect host={httpx.URL(r.headers['location']).host}")
            except httpx.HTTPError as e:
                print(f"[{name}] AUTH: error {type(e).__name__}")
        await asyncio.sleep(GAP)
    async with httpx.AsyncClient(timeout=20, headers=ua) as c:
        r = await c.get(HOME, headers=variants["httpx Accept html (navigation-like)"])
        print(f"[httpx] HOME: {describe(r.status_code, dict(r.headers), r.text)}")
    await asyncio.sleep(GAP)


async def browser_variants() -> None:
    from playwright.async_api import async_playwright

    variants = [
        ("bundled chromium headless", {"headless": True}),
        ("bundled chromium headed", {"headless": False}),
        ("installed Chrome headed", {"headless": False, "channel": "chrome"}),
    ]
    async with async_playwright() as pw:
        for name, opts in variants:
            browser = await pw.chromium.launch(**opts)
            ctx = await browser.new_context()
            page = await ctx.new_page()
            try:
                wd = None
                r = await page.goto(HOME, wait_until="domcontentloaded", timeout=30000)
                wd = await page.evaluate("navigator.webdriver")
                print(f"[{name}] HOME: {describe(r.status, await r.all_headers(), '')}")
                await asyncio.sleep(GAP)
                r = await page.goto(AUTH, wait_until="domcontentloaded", timeout=30000)
                body = await r.text()
                print(f"[{name}] AUTH: {describe(r.status, await r.all_headers(), body)}")
                print(f"    final host={page.url.split('/')[2]} webdriver={wd}")
            except Exception as e:  # report and move on; never retry
                print(f"[{name}] error {type(e).__name__}: {str(e)[:120]}")
            finally:
                await browser.close()
            await asyncio.sleep(GAP)


async def main() -> int:
    await http_variants()
    if "--browsers" in sys.argv:
        await browser_variants()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
