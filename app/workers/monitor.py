"""Periodic slot monitoring (runs inside the Celery worker).

Rules (CLAUDE.md #3): each request is checked at most once per effective
MONITOR_MIN_INTERVAL_SECONDS, plus random jitter (never below the interval), with exponential
backoff on errors. The worker only LOOKS for slots; it never books. When a matching slot appears
it publishes `slot_found` and the bot runs the normal confirm-then-book flow.
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.adapters.base import SessionExpired, SiteAdapter
from app.adapters.session_store import SessionStore
from app.agent.graph import matches, slot_to_dict
from app.agent.requests import MONITORING_STATUSES, BookingRequest, RequestStore

log = logging.getLogger(__name__)

AdapterFactory = Callable[[str, dict | None], SiteAdapter]


@dataclass
class CheckResult:
    kind: Literal["slot_found", "no_slots", "login_needed", "error"]
    slot: dict | None = None
    error: str | None = None


def next_delay(
    interval: float,
    failures: int,
    jitter_ratio: float,
    max_backoff: float,
    rng: random.Random | None = None,
) -> float:
    """interval * 2^failures (capped), plus 0..jitter. Never below `interval`."""
    rng = rng or random
    base = interval * (2**failures) if failures else interval
    base = min(base, max(max_backoff, interval))
    return base * (1 + rng.uniform(0, jitter_ratio))


async def check_request(
    req: BookingRequest, adapter_factory: AdapterFactory, sessions: SessionStore
) -> CheckResult:
    state = sessions.load(req.user_id, req.intent.site)
    if not state:
        return CheckResult("login_needed")
    adapter = adapter_factory(req.intent.site, state)
    try:
        if not await adapter.check_session():
            return CheckResult("login_needed")
        slots = [s for s in await adapter.list_slots(req.intent.service) if matches(s, req.intent)]
        # keep cookies fresh for the next check
        sessions.save(req.user_id, req.intent.site, await adapter.export_state())
        if slots:
            return CheckResult("slot_found", slot=slot_to_dict(slots[0]))
        return CheckResult("no_slots")
    except SessionExpired:
        return CheckResult("login_needed")
    except Exception as e:  # site down, timeout, selector changed...
        log.warning("monitor check for %s failed: %s", req.id, type(e).__name__)
        return CheckResult("error", error=type(e).__name__)
    finally:
        try:
            await adapter.close()
        except Exception:
            log.exception("closing monitor adapter failed")


class MonitorService:
    def __init__(
        self,
        store: RequestStore,
        events,
        adapter_factory: AdapterFactory,
        sessions: SessionStore,
        *,
        interval: float,
        jitter_ratio: float = 0.2,
        max_backoff: float = 3600,
        max_checks: int = 20,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ):
        self.store = store
        self.events = events
        self.adapter_factory = adapter_factory
        self.sessions = sessions
        self.interval = interval
        self.jitter_ratio = jitter_ratio
        self.max_backoff = max_backoff
        self.max_checks = max_checks
        self.clock = clock
        self.rng = rng

    def due(self) -> list[BookingRequest]:
        now = self.clock()
        out = []
        for req in self.store.with_status(*MONITORING_STATUSES):
            if req.status == "monitoring_pending":
                # pending requests start being monitored automatically, checked right away
                req = self.store.update_if(
                    req.id, {"monitoring_pending"}, status="monitoring", next_check_at=now
                )
                if req is None:
                    continue
            if req.next_check_at is None or req.next_check_at <= now:
                out.append(req)
        out.sort(key=lambda r: r.next_check_at or 0)
        return out[: self.max_checks]

    def _delay(self, failures: int) -> float:
        return next_delay(self.interval, failures, self.jitter_ratio, self.max_backoff, self.rng)

    async def run_due(self) -> dict[str, int]:
        counts = {"checked": 0, "slot_found": 0, "login_needed": 0, "error": 0}
        for req in self.due():
            counts["checked"] += 1
            result = await check_request(req, self.adapter_factory, self.sessions)
            now = self.clock()
            if result.kind == "no_slots":
                self.store.update_if(
                    req.id, {"monitoring"}, failures=0, last_checked_at=now,
                    next_check_at=now + self._delay(0),
                )  # fmt: skip
            elif result.kind == "error":
                counts["error"] += 1
                failures = req.failures + 1
                self.store.update_if(
                    req.id, {"monitoring"}, failures=failures, last_checked_at=now,
                    next_check_at=now + self._delay(failures),
                )  # fmt: skip
            else:
                # hand over to the bot; only if the user didn't cancel while we were checking
                new_status = "searching" if result.kind == "slot_found" else "awaiting_login"
                updated = self.store.update_if(
                    req.id, {"monitoring"}, status=new_status, last_checked_at=now,
                    next_check_at=None, failures=0,
                )  # fmt: skip
                if updated is not None:
                    counts[result.kind] += 1
                    event = {"type": result.kind, "request_id": req.id}
                    if result.slot:
                        event["slot"] = result.slot
                    self.events.publish(event)
                    log.info("request %s: %s", req.id, result.kind)
        return counts
