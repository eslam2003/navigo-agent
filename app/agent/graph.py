"""LangGraph booking state machine.

parse_intent -> select_adapter -> ensure_session -> search_slots
  -> slots found ? ask_confirmation -> book -> notify
                 : (monitor_if_none ? schedule_monitoring : notify)

Every user decision is an `interrupt()`; the chat layer resumes with the user's button press.
Nodes re-run from the top when resumed, so each one is safe to repeat:
- ensure_session only re-checks the session (login itself happens OUTSIDE the graph, via a
  CredentialProvider, so passwords never enter graph state or the checkpointer).
- book checks the idempotency ledger first and stops for payment BEFORE submitting the form.
LLM-driven adapters (browser-use) may raise LLMBudgetExceeded in any adapter call: the run stops
with status "failed", error "llm_budget", and the chat tells the user.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.adapters.base import (
    AdapterError,
    LLMBudgetExceeded,
    PaymentConfirmationRequired,
    SessionExpired,
    SlotInfo,
    SlotUnavailable,
    ensure_allowed,
)
from app.adapters.registry import AdapterRegistry
from app.agent.catalog import SITES
from app.agent.intent import BookingIntent
from app.agent.requests import Ledger, booking_key

log = logging.getLogger(__name__)

MAX_SESSION_RETRIES = 2
TIME_WINDOWS = {"morning": (0, 12), "afternoon": (12, 17), "evening": (17, 24)}


class BookingState(TypedDict, total=False):
    task_id: str
    user_id: int
    full_name: str
    intent: dict
    adapter_kind: str
    slots: list[dict]
    excluded: list[str]
    offered: dict | None
    decision: str | None
    booking: dict | None
    status: str
    error: str | None
    session_retries: int


@dataclass
class GraphDeps:
    adapters: AdapterRegistry
    ledger: Ledger


def slot_to_dict(s: SlotInfo) -> dict:
    return {"id": s.id, "service": s.service, "start": s.start.isoformat()}


def slot_from_dict(d: dict) -> SlotInfo:
    return SlotInfo(id=d["id"], service=d["service"], start=datetime.fromisoformat(d["start"]))


def matches(slot: SlotInfo, i: BookingIntent) -> bool:
    day = slot.start.date()
    if i.earliest and day < i.earliest:
        return False
    if i.latest and day > i.latest:
        return False
    if i.time_of_day != "any":
        lo, hi = TIME_WINDOWS[i.time_of_day]
        if not lo <= slot.start.hour < hi:
            return False
    return True


def budget_failure(e: LLMBudgetExceeded) -> dict[str, Any]:
    log.warning("stopping booking run: LLM budget reached (%s)", e)
    return {"status": "failed", "error": "llm_budget"}


def build_graph(deps: GraphDeps) -> StateGraph:
    def intent_of(s: BookingState) -> BookingIntent:
        return BookingIntent.model_validate(s["intent"])

    async def adapter_of(s: BookingState):
        return await deps.adapters.get(s["task_id"], s["user_id"], intent_of(s).site)

    # ------------------------------------------------------------------ nodes

    async def parse_intent(s: BookingState) -> dict[str, Any]:
        i = intent_of(s)
        if not i.service:
            return {"status": "failed", "error": "missing_service"}
        return {"intent": i.model_dump(mode="json"), "status": "searching", "excluded": []}

    async def select_adapter(s: BookingState) -> dict[str, Any]:
        site = SITES.get(intent_of(s).site)
        if site is None:
            return {"status": "failed", "error": "unknown_site"}
        if site.adapter == "playwright:mock":
            from app.core.config import get_settings

            ensure_allowed(get_settings().mock_site_url)
        return {"adapter_kind": site.adapter}

    async def ensure_session(s: BookingState) -> dict[str, Any]:
        adapter = await adapter_of(s)
        try:
            while not await adapter.check_session():
                answer = interrupt({"type": "login_required", "site": intent_of(s).site})
                if answer != "session_ready":
                    return {"status": "cancelled", "error": "login_cancelled"}
        except LLMBudgetExceeded as e:
            return budget_failure(e)
        return {"status": "searching"}

    async def search_slots(s: BookingState) -> dict[str, Any]:
        i = intent_of(s)
        adapter = await adapter_of(s)
        try:
            found = await adapter.list_slots(i.service)
        except SessionExpired:
            return {"status": "session_expired", "session_retries": s.get("session_retries", 0) + 1}
        except LLMBudgetExceeded as e:
            return budget_failure(e)
        excluded = set(s.get("excluded", []))
        slots = [slot_to_dict(x) for x in found if x.id not in excluded and matches(x, i)]
        return {"slots": slots, "status": "searching"}

    async def ask_confirmation(s: BookingState) -> dict[str, Any]:
        slot = s["slots"][0]
        decision = interrupt({"type": "confirm_slot", "slot": slot, "more": len(s["slots"]) - 1})
        return {"offered": slot, "decision": decision}

    async def book(s: BookingState) -> dict[str, Any]:
        i = intent_of(s)
        slot = slot_from_dict(s["offered"])
        key = booking_key(s["user_id"], i.service, slot.id)
        existing = await deps.ledger.get(key)
        if existing:
            return {"booking": {**existing, "duplicate": True}, "status": "booked"}
        if not await deps.ledger.claim(key):  # someone else is booking this exact slot right now
            return {"status": "failed", "error": "booking_in_progress"}
        adapter = await adapter_of(s)
        name = s.get("full_name") or "Customer"
        try:
            try:
                result = await adapter.book(slot, name)
            except PaymentConfirmationRequired as e:
                # Nothing was submitted. Release while we wait for the user's decision; the node
                # re-runs from the top on resume and claims again.
                await deps.ledger.release(key)
                answer = interrupt(
                    {
                        "type": "confirm_payment",
                        "amount": e.amount,
                        "currency": e.currency,
                        "slot": s["offered"],
                    }
                )
                if answer != "confirm":
                    return {"status": "cancelled", "error": "payment_declined"}
                if not await deps.ledger.claim(key):
                    return {"status": "failed", "error": "booking_in_progress"}
                result = await adapter.book(slot, name, payment_confirmed=True)
        except SlotUnavailable:
            await deps.ledger.release(key)
            return {
                "status": "slot_taken",
                "excluded": [*s.get("excluded", []), slot.id],
                "offered": None,
            }
        except SessionExpired:
            await deps.ledger.release(key)
            return {"status": "session_expired", "session_retries": s.get("session_retries", 0) + 1}
        except LLMBudgetExceeded as e:
            await deps.ledger.release(key)
            return budget_failure(e)
        except AdapterError as e:
            await deps.ledger.release(key)
            return {"status": "failed", "error": str(e)}
        booking = {"ref": result.ref, "slot": slot_to_dict(result.slot), "paid": result.paid}
        await deps.ledger.complete(key, booking)
        return {"booking": booking, "status": "booked"}

    async def schedule_monitoring(s: BookingState) -> dict[str, Any]:
        # Phase 5 picks up requests in this status and starts periodic checks.
        return {"status": "monitoring_pending"}

    async def notify(s: BookingState) -> dict[str, Any]:
        status = s.get("status")
        if s.get("decision") == "reject" and status != "booked":
            status = "rejected"
        elif status == "searching":  # reached with no slots and no monitoring wanted
            status = "no_slots"
        try:
            if deps.adapters.peek(s["task_id"]) is not None:
                await deps.adapters.save_session(s["task_id"], s["user_id"], intent_of(s).site)
        except Exception:
            log.exception("saving session failed")
        await deps.adapters.close(s["task_id"])
        return {"status": status}

    # ------------------------------------------------------------------ routing

    def after_parse(s: BookingState) -> str:
        return "notify" if s.get("status") == "failed" else "select_adapter"

    def after_select(s: BookingState) -> str:
        return "notify" if s.get("status") == "failed" else "ensure_session"

    def after_session(s: BookingState) -> str:
        return "notify" if s.get("status") in ("cancelled", "failed") else "search_slots"

    def after_search(s: BookingState) -> str:
        if s.get("status") == "failed":
            return "notify"
        if s.get("status") == "session_expired":
            return (
                "ensure_session" if s.get("session_retries", 0) <= MAX_SESSION_RETRIES else "notify"
            )
        if s.get("slots"):
            return "ask_confirmation"
        return "schedule_monitoring" if intent_of(s).monitor_if_none else "notify"

    def after_confirmation(s: BookingState) -> str:
        return {"confirm": "book", "keep_searching": "keep_searching"}.get(
            s.get("decision") or "", "notify"
        )

    async def keep_searching(s: BookingState) -> dict[str, Any]:
        i = intent_of(s)
        i.monitor_if_none = True  # "keep searching" = watch for a different slot
        return {
            "intent": i.model_dump(mode="json"),
            "excluded": [*s.get("excluded", []), s["offered"]["id"]],
            "offered": None,
            "decision": None,
        }

    def after_book(s: BookingState) -> str:
        status = s.get("status")
        if status == "slot_taken":
            return "search_slots"
        if status == "session_expired":
            return (
                "ensure_session" if s.get("session_retries", 0) <= MAX_SESSION_RETRIES else "notify"
            )
        return "notify"

    g = StateGraph(BookingState)
    for name, fn in [
        ("parse_intent", parse_intent),
        ("select_adapter", select_adapter),
        ("ensure_session", ensure_session),
        ("search_slots", search_slots),
        ("ask_confirmation", ask_confirmation),
        ("keep_searching", keep_searching),
        ("book", book),
        ("schedule_monitoring", schedule_monitoring),
        ("notify", notify),
    ]:
        g.add_node(name, fn)
    g.add_edge(START, "parse_intent")
    g.add_conditional_edges("parse_intent", after_parse, ["select_adapter", "notify"])
    g.add_conditional_edges("select_adapter", after_select, ["ensure_session", "notify"])
    g.add_conditional_edges("ensure_session", after_session, ["search_slots", "notify"])
    g.add_conditional_edges(
        "search_slots",
        after_search,
        ["ask_confirmation", "schedule_monitoring", "notify", "ensure_session"],
    )
    g.add_conditional_edges(
        "ask_confirmation", after_confirmation, ["book", "keep_searching", "notify"]
    )
    g.add_edge("keep_searching", "search_slots")
    g.add_conditional_edges("book", after_book, ["search_slots", "ensure_session", "notify"])
    g.add_edge("schedule_monitoring", "notify")
    g.add_edge("notify", END)
    return g
