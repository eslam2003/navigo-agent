"""Browser launcher: runs INSIDE the isolated browser container (security part 4).

One fresh Chromium (own temp profile) per booking run, nothing shared between users. Clients
(bot / worker adapters) never get raw Chromium ports:

    POST   /browsers            (Authorization: Bearer $LAUNCHER_TOKEN) -> {"id": "<capability>"}
    DELETE /browsers/<id>       (same auth)                            -> 204, profile deleted
    GET    /b/<id>/json/version                                        -> CDP discovery, rewritten
    WS     /b/<id>/devtools/...                                        -> proxied to that Chromium
    GET    /healthz

<id> is 192 random bits: it is the capability for that one browser (CDP itself has no auth).
Chromium listens on 127.0.0.1 inside the container only. Browsers are killed after
BROWSER_MAX_AGE_SECONDS, at most MAX_BROWSERS run at once.

Standard library + Playwright only (nothing else to install in the container).
"""

import asyncio
import contextlib
import hmac
import json
import logging
import os
import secrets
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("launcher")
MAX_HEAD = 16 * 1024


@dataclass
class Managed:
    id: str
    port: int
    ctx: object
    tmp: Path
    created: float


class Launcher:
    def __init__(self, token: str, max_browsers: int = 4, max_age: float = 900.0,
                 tmp_root: str | None = None, headless: bool = True):  # fmt: skip
        if len(token) < 24:
            raise ValueError("LAUNCHER_TOKEN must be a long random value")
        self.token = token
        self.max_browsers = max_browsers
        self.max_age = max_age
        self.tmp_root = tmp_root
        self.headless = headless
        self.browsers: dict[str, Managed] = {}
        self._pw = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ browsers

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()

    async def launch(self) -> Managed:
        async with self._lock:
            if len(self.browsers) >= self.max_browsers:
                raise RuntimeError("busy")
            tmp = Path(tempfile.mkdtemp(prefix="b-", dir=self.tmp_root))
            ctx = await self._pw.chromium.launch_persistent_context(
                str(tmp / "profile"),
                headless=self.headless,
                args=[
                    "--remote-debugging-port=0",
                    "--remote-debugging-address=127.0.0.1",
                    "--disable-dev-shm-usage",
                ],
            )
            port = await self._devtools_port(tmp / "profile")
            m = Managed(secrets.token_urlsafe(24), port, ctx, tmp, time.monotonic())
            self.browsers[m.id] = m
            log.info("browser started (%d running)", len(self.browsers))
            return m

    @staticmethod
    async def _devtools_port(profile: Path) -> int:
        f = profile / "DevToolsActivePort"
        for _ in range(200):
            if f.exists() and (text := f.read_text().strip()):
                return int(text.splitlines()[0])
            await asyncio.sleep(0.05)
        raise RuntimeError("no DevTools port")

    async def close(self, bid: str) -> bool:
        m = self.browsers.pop(bid, None)
        if m is None:
            return False
        with contextlib.suppress(Exception):
            await m.ctx.close()
        shutil.rmtree(m.tmp, ignore_errors=True)
        log.info("browser closed (%d running)", len(self.browsers))
        return True

    async def reap_forever(self) -> None:
        while True:
            await asyncio.sleep(15)
            now = time.monotonic()
            for bid in [b for b, m in self.browsers.items() if now - m.created > self.max_age]:
                log.warning("browser exceeded max age, closing")
                await self.close(bid)

    async def shutdown(self) -> None:
        for bid in list(self.browsers):
            await self.close(bid)
        if self._pw is not None:
            await self._pw.stop()

    # ------------------------------------------------------------ HTTP / WS proxy

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            writer.close()
            return
        try:
            await self._route(head, reader, writer)
        except Exception:
            log.exception("request failed")
            with contextlib.suppress(Exception):
                await self._respond(writer, 500, {"error": "internal"})
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _route(self, head: bytes, reader, writer) -> None:
        lines = head.decode("latin-1").split("\r\n")
        method, path, _ = [*lines[0].split(" "), "", "", ""][:3]
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if path == "/healthz":
            await self._respond(writer, 200, {"ok": True, "running": len(self.browsers)})
            return
        if path == "/browsers" or path.startswith("/browsers/"):
            auth = headers.get("authorization", "")
            if not hmac.compare_digest(auth.encode(), f"Bearer {self.token}".encode()):
                log.warning("control API: bad token")
                await self._respond(writer, 401, {"error": "unauthorized"})
                return
            if method == "POST" and path == "/browsers":
                try:
                    m = await self.launch()
                except RuntimeError:
                    await self._respond(writer, 429, {"error": "busy"})
                    return
                await self._respond(writer, 201, {"id": m.id})
                return
            if method == "DELETE":
                ok = await self.close(path.rsplit("/", 1)[1])
                await self._respond(writer, 204 if ok else 404, None)
                return
            await self._respond(writer, 405, {"error": "method"})
            return
        if path.startswith("/b/"):
            parts = path.split("/", 3)  # ['', 'b', id, rest]
            m = self.browsers.get(parts[2]) if len(parts) >= 3 else None
            if m is None:
                await self._respond(writer, 404, {"error": "no such browser"})
                return
            rest = "/" + (parts[3] if len(parts) > 3 else "")
            if rest.startswith("/json"):
                await self._discovery(m, rest, headers, writer)
            else:
                await self._pipe(m, method, rest, lines, head, reader, writer)
            return
        await self._respond(writer, 404, {"error": "not found"})

    async def _discovery(self, m: Managed, rest: str, headers: dict, writer) -> None:
        """GET /json/version|list from Chromium; rewrite its ws URLs to point at this proxy."""
        r, w = await asyncio.open_connection("127.0.0.1", m.port)
        w.write(f"GET {rest} HTTP/1.1\r\nHost: 127.0.0.1:{m.port}\r\nConnection: close\r\n\r\n"
                .encode())  # fmt: skip
        await w.drain()
        # Chromium keeps the connection open: read exactly Content-Length bytes.
        resp_head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
        length = 0
        for line in resp_head.decode("latin-1").split("\r\n"):
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1])
        body = await asyncio.wait_for(r.readexactly(length), 10) if length else b""
        w.close()
        host = headers.get("host", "localhost")
        text = body.decode("utf-8", errors="replace").replace(
            f"ws://127.0.0.1:{m.port}/", f"ws://{host}/b/{m.id}/"
        )
        await self._respond(writer, 200, json.loads(text) if text.strip() else {})

    async def _pipe(self, m: Managed, method, rest, lines, head: bytes, reader, writer) -> None:
        """WebSocket (or any) request: rewrite path + Host, then pipe bytes both ways."""
        up_r, up_w = await asyncio.open_connection("127.0.0.1", m.port)
        new = [f"{method} {rest} HTTP/1.1", f"Host: 127.0.0.1:{m.port}"]
        for line in lines[1:]:
            name = line.split(":", 1)[0].strip().lower()
            if line and name not in ("host", "origin"):
                new.append(line)
        up_w.write(("\r\n".join(new) + "\r\n\r\n").encode("latin-1"))
        await up_w.drain()

        async def copy(src, dst):
            try:
                while chunk := await src.read(65536):
                    dst.write(chunk)
                    await dst.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                with contextlib.suppress(Exception):
                    dst.close()

        await asyncio.gather(copy(reader, up_w), copy(up_r, writer))

    @staticmethod
    async def _respond(writer, status: int, payload) -> None:
        reason = {200: "OK", 201: "Created", 204: "No Content", 401: "Unauthorized",
                  404: "Not Found", 405: "Method Not Allowed", 429: "Too Many Requests",
                  500: "Internal Server Error"}.get(status, "OK")  # fmt: skip
        body = b"" if payload is None else json.dumps(payload).encode()
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()


async def serve(launcher: Launcher, host: str, port: int) -> asyncio.base_events.Server:
    await launcher.start()
    return await asyncio.start_server(launcher.handle, host, port, limit=MAX_HEAD)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    launcher = Launcher(
        os.environ["LAUNCHER_TOKEN"],
        max_browsers=int(os.environ.get("MAX_BROWSERS", "4")),
        max_age=float(os.environ.get("BROWSER_MAX_AGE_SECONDS", "900")),
        # Per-container tmpfs (read-only rootfs).
        tmp_root=os.environ.get("BROWSER_TMP", "/tmp"),  # nosec B108
    )
    # All interfaces of the container, which sits only on the internal network browsernet
    # (no published ports).
    port = int(os.environ.get("LAUNCHER_PORT", "9300"))
    server = await serve(launcher, "0.0.0.0", port)  # nosec B104
    reaper = asyncio.create_task(launcher.reap_forever())
    log.info("launcher ready")
    try:
        async with server:
            await server.serve_forever()
    finally:
        reaper.cancel()
        await launcher.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
