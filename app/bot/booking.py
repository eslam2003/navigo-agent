"""BookingCoordinator: glue between the chat, the LangGraph flow and the credential providers.

Telegram-agnostic (talks to a `Notifier`), so the whole flow is testable without Telegram.

Password handling (ChatCredentialProvider, testing only):
- the password message never reaches the dialogue/LLM/history; it goes straight here,
- the user's message and our prompt are deleted BEFORE the login call; failure is reported,
- the value is passed to the provider for one login call and the reference is dropped,
- only the encrypted storage_state is persisted (SessionStore).
"""

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from app.adapters.base import LLMBudgetExceeded
from app.adapters.registry import AdapterRegistry
from app.agent.catalog import SITES
from app.agent.conversation import ConversationStore
from app.agent.credentials import (
    CredentialProvider,
    LoginContext,
    LoginStep,
    ProviderNotAllowed,
    provider_for,
)
from app.agent.intent import BookingIntent
from app.agent.prefs import PrefsStore
from app.agent.requests import BookingRequest, RequestStore
from app.agent.runner import BookingRunner, Outcome
from app.bot.access import valid_login_value
from app.bot.texts import (
    date_text,
    fmt_slot,
    payment_question,
    service_text,
    summary,
    t,
    time_text,
)
from app.core.audit import audit
from app.core.config import get_settings

log = logging.getLogger(__name__)

Buttons = list[list[tuple[str, str]]]  # rows of (label, callback_data)

RECENT_BOOKED_SECONDS = 24 * 3600  # /status lists bookings made in the last day


class Notifier(Protocol):
    async def send(self, chat_id: int, text: str, buttons: Buttons | None = None) -> int: ...
    async def send_photo(self, chat_id: int, photo: bytes, caption: str) -> int: ...
    async def delete(self, chat_id: int, message_id: int) -> bool: ...
    async def chat_action(self, chat_id: int, action: str = "typing") -> None: ...


# button action -> (interrupt type it answers, value to resume with)
BUTTONS = {
    "confirm": ("confirm_slot", "confirm"),
    "reject": ("confirm_slot", "reject"),
    "keep": ("confirm_slot", "keep_searching"),
    "pay": ("confirm_payment", "confirm"),
    "nopay": ("confirm_payment", "decline"),
}


def callback_data(request_id: str, action: str) -> str:
    return f"bk:{request_id}:{action}"


def parse_callback(data: str) -> tuple[str, str] | None:
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "bk" or parts[2] not in BUTTONS:
        return None
    return parts[1], parts[2]


@dataclass
class LoginSession:
    request_id: str
    chat_id: int
    lang: str
    provider: CredentialProvider
    ctx: LoginContext
    prompt_ids: list[int] = field(default_factory=list)


class BookingCoordinator:
    def __init__(
        self,
        runner: BookingRunner,
        registry: AdapterRegistry,
        requests: RequestStore,
        conversations: ConversationStore,
        notifier: Notifier,
        provider_factory: Callable[[str], CredentialProvider] = provider_for,
        prefs: PrefsStore | None = None,
    ):
        self.prefs = prefs or PrefsStore()
        self.runner = runner
        self.registry = registry
        self.requests = requests
        self.conversations = conversations
        self.notifier = notifier
        self.provider_factory = provider_factory
        self.logins: dict[int, LoginSession] = {}
        self._warned: set[int] = set()
        self._user_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    def user_lock(self, user_id: int) -> asyncio.Lock:
        """One lock per user, shared by chat handlers and monitoring events: keeps order."""
        return self._user_locks[user_id]

    # ------------------------------------------------------------------ entry points

    async def start_request(
        self, user_id: int, chat_id: int, intent: BookingIntent, full_name: str, lang: str
    ) -> BookingRequest | None:
        limit = get_settings().max_active_requests_per_user
        active = self.requests.active(user_id)
        if len(active) >= limit and self.requests.find_active(user_id, intent) is None:
            audit("request_refused", user=user_id, reason="max_active", active=len(active))
            await self.notifier.send(chat_id, t(lang, "too_many_active", n=len(active)))
            return None
        req, created = self.requests.create_or_get(
            user_id, intent, chat_id=chat_id, lang=lang, full_name=full_name
        )
        self.conversations.get(user_id).request_id = req.id
        if not created:
            await self.notifier.send(
                chat_id, t(lang, "already_active", status=self.status_text(user_id, lang))
            )
            return req
        await self._run_flow(req, chat_id, lang)
        return req

    async def _run_flow(self, req: BookingRequest, chat_id: int, lang: str) -> None:
        try:
            out = await self.runner.start(req.task_id, req.user_id, req.intent, req.full_name)
        except Exception:
            log.exception("booking flow crashed for request %s", req.id)
            await self._fail(req, chat_id, lang)
            return
        await self._render(req, chat_id, lang, out)

    async def handle_event(self, event: dict) -> None:
        """Entry point for the event consumer: serialize with the user's chat messages."""
        req = self.requests.get(event.get("request_id", ""))
        if req is None:
            return
        async with self.user_lock(req.user_id):
            await self.on_monitor_event(event)

    async def on_monitor_event(self, event: dict) -> None:
        """Events published by the monitoring worker (slot_found / login_needed)."""
        req = self.requests.get(event.get("request_id", ""))
        if req is None or req.chat_id is None:
            return
        lang, chat_id = req.lang, req.chat_id
        kind = event.get("type")
        # Only act if the worker's view still holds (the user may have cancelled meanwhile).
        req = self.requests.update_if(
            req.id, {"searching", "awaiting_login"}, run=req.run + 1, status="searching"
        )
        if req is None:
            return
        if kind == "slot_found":
            await self.notifier.send(
                chat_id, t(lang, "slot_found_notice", service=service_text(req.intent, lang))
            )
        elif kind == "login_needed":
            await self.notifier.send(
                chat_id, t(lang, "login_needed_notice", site=SITES[req.intent.site].name)
            )
        else:
            return
        await self._run_flow(req, chat_id, lang)

    async def on_button(self, user_id: int, chat_id: int, data: str, lang: str) -> str:
        """Handle an inline button press; returns the short callback answer text."""
        parsed = parse_callback(data)
        req = self.requests.get(parsed[0]) if parsed else None
        if not parsed or req is None or req.user_id != user_id or not req.active:
            return t(lang, "btn_expired")
        expect, value = BUTTONS[parsed[1]]
        if parsed[1] in ("pay", "nopay"):
            audit("payment_confirmed" if parsed[1] == "pay" else "payment_declined",
                  user=user_id, request=req.id)  # fmt: skip
        try:
            out = await self.runner.resume(req.task_id, value, expect=expect)
        except Exception:
            log.exception("resume failed for request %s", req.id)
            await self._fail(req, chat_id, lang)
            return t(lang, "btn_done")
        if out is None:  # pressed twice, or the flow already moved on
            return t(lang, "btn_expired")
        await self._render(req, chat_id, lang, out)
        return t(lang, "btn_done")

    async def button_is_current(self, user_id: int, data: str) -> bool:
        parsed = parse_callback(data)
        req = self.requests.get(parsed[0]) if parsed else None
        if not parsed or req is None or req.user_id != user_id or not req.active:
            return False
        waiting = await self.runner.waiting_for(req.task_id)
        return waiting is not None and waiting.get("type") == BUTTONS[parsed[1]][0]

    def is_duplicate(self, user_id: int, intent: BookingIntent | None) -> bool:
        return intent is not None and self.requests.find_active(user_id, intent) is not None

    def has_login(self, user_id: int) -> bool:
        return user_id in self.logins

    async def handle_login_input(
        self, user_id: int, chat_id: int, message_id: int, value: str
    ) -> None:
        s = self.logins[user_id]
        if s.ctx.awaiting == "password":
            # Delete before using it; tell the user if we couldn't.
            user_deleted = await self.notifier.delete(chat_id, message_id)
            for pid in s.prompt_ids:
                await self.notifier.delete(chat_id, pid)
            s.prompt_ids.clear()
            if not user_deleted:
                await self.notifier.send(chat_id, t(s.lang, "delete_failed"))
        if not valid_login_value(s.ctx.awaiting, value):
            # Never sent to the site; the user is asked again for the same field.
            value = ""
            key = "invalid_otp" if s.ctx.awaiting == "otp" else "invalid_login_input"
            mid = await self.notifier.send(chat_id, t(s.lang, key))
            s.prompt_ids.append(mid)
            return
        try:
            step = await s.provider.submit(s.ctx, value)
        except LLMBudgetExceeded:
            step = LoginStep("failed", error="llm_budget")
        except Exception:
            log.exception("login step failed for user %s", user_id)  # no value in the log
            step = LoginStep("failed", error="error")
        finally:
            value = ""  # drop our reference to the (possibly secret) input
        await self._show_login_step(user_id, s, step)

    async def mark_monitoring(self, user_id: int) -> None:
        ctx = self.conversations.get(user_id)
        req = self.requests.get(ctx.request_id) if ctx.request_id else None
        if req is None and ctx.intent is not None:
            req, _ = self.requests.create_or_get(user_id, ctx.intent)
        if req is not None:
            intent = req.intent.model_copy(update={"monitor_if_none": True})
            self.requests.update(
                req.id, intent=intent, status="monitoring_pending", next_check_at=None, failures=0
            )

    async def delete_user_data(self, user_id: int) -> dict[str, int]:
        """/deletemydata: cancel everything, then wipe the user's requests, prefs,
        conversation, browser sessions, graph checkpoints and ledger entries. Only an audit
        line with the id and counts remains."""
        mine = [r for r in self.requests.all() if r.user_id == user_id]
        task_ids = [f"{r.id}-{n}" for r in mine for n in range(r.run + 1)]
        cancelled = await self.cancel_all(user_id)
        for tid in task_ids:
            await self.registry.close(tid)
        await self.runner.forget(user_id, task_ids)
        deleted = self.requests.delete_user(user_id)
        self.conversations.reset(user_id)
        if self.prefs is not None:
            self.prefs.delete(user_id)
        sessions = 0
        for site in SITES:
            if self.registry.sessions.load(user_id, site) is not None:
                sessions += 1
            self.registry.sessions.delete(user_id, site)
        self.logins.pop(user_id, None)
        self._warned.discard(user_id)
        counts = {"requests": deleted, "cancelled": cancelled, "sessions": sessions}
        audit("data_deleted", user=user_id, **counts)
        return counts

    async def cancel_all(self, user_id: int) -> int:
        n = 0
        for req in self.requests.active(user_id):
            self.requests.update(req.id, status="cancelled")
            await self.registry.close(req.task_id)
            n += 1
        self.logins.pop(user_id, None)
        return n

    def status_text(self, user_id: int, lang: str) -> str:
        active = self.requests.active(user_id)
        ctx = self.conversations.get(user_id)
        lines = []
        if active:
            lines.append(t(lang, "status_head"))
            for n, r in enumerate(active, 1):
                i = r.intent
                monitor = (
                    t(lang, "mon_on")
                    if r.status == "monitoring"
                    else t(lang, "mon_pending")
                    if i.monitor_if_none or r.status == "monitoring_pending"
                    else t(lang, "mon_off")
                )
                tt = time_text(i.model_copy(update={"language": lang}))
                lines.append(
                    t(
                        lang,
                        "status_item",
                        n=n,
                        service=service_text(i, lang),
                        date=date_text(i.model_copy(update={"language": lang})),
                        time=f" ({tt})" if tt else "",
                        monitor=monitor,
                        state=t(lang, f"st_{r.status}"),
                    )
                )
        booked = self.requests.recent_booked(user_id, since=time.time() - RECENT_BOOKED_SECONDS)
        if booked:
            items = [
                t(
                    lang,
                    "status_booked_item",
                    service=service_text(r.intent, lang),
                    when=fmt_slot(datetime.fromisoformat(r.booked_slot), lang)
                    if r.booked_slot
                    else "—",
                    ref=r.booking_ref or "—",
                )
                for r in booked
            ]
            lines.append("\n".join([t(lang, "status_booked_head"), *items]))
        if ctx.intent is not None and not ctx.finalized and ctx.intent.service:
            draft = ctx.intent.model_copy(update={"language": lang})
            lines.append(t(lang, "status_draft", summary=summary(draft)))
        return "\n\n".join(lines) if lines else t(lang, "status_empty")

    # ------------------------------------------------------------------ rendering

    async def _render(self, req: BookingRequest, chat_id: int, lang: str, out: Outcome) -> None:
        w = out.waiting_for
        if w is not None:
            kind = w["type"]
            if kind == "login_required":
                self.requests.update(req.id, status="awaiting_login")
                await self._begin_login(req, chat_id, lang)
            elif kind == "confirm_slot":
                self.requests.update(req.id, status="awaiting_confirmation")
                await self._offer_slot(req, chat_id, lang, w["slot"])
            elif kind == "confirm_payment":
                self.requests.update(req.id, status="awaiting_payment")
                await self.notifier.send(
                    chat_id,
                    payment_question(w.get("amount"), w.get("currency"), lang),
                    [[
                        (t(lang, "btn_pay"), callback_data(req.id, "pay")),
                        (t(lang, "btn_nopay"), callback_data(req.id, "nopay")),
                    ]],
                )  # fmt: skip
            return

        status, state = out.state.get("status"), out.state
        if status == "booked":
            b = state["booking"]
            booked = self.requests.update(
                req.id,
                status="booked",
                booking_ref=b["ref"],
                booked_at=time.time(),
                booked_slot=(b.get("slot") or {}).get("start"),
            )
            stopped = self.requests.supersede_monitoring(booked) if booked else []
            audit("booking_done", user=req.user_id, request=req.id, ref=b["ref"],
                  paid=bool(b.get("paid")), duplicate=bool(b.get("duplicate")))  # fmt: skip
            if b.get("duplicate"):
                await self.notifier.send(chat_id, t(lang, "booked_dup", ref=b["ref"]))
            else:
                when = fmt_slot(datetime.fromisoformat(b["slot"]["start"]), lang)
                await self.notifier.send(
                    chat_id,
                    t(
                        lang,
                        "booked",
                        ref=b["ref"],
                        service=service_text(req.intent, lang),
                        when=when,
                    ),
                )
            if stopped:
                await self.notifier.send(
                    chat_id,
                    t(lang, "monitor_superseded", service=service_text(req.intent, lang)),
                )
        elif status == "monitoring_pending":
            # the monitoring worker picks this up automatically
            self.requests.update(
                req.id, status="monitoring_pending", next_check_at=None, failures=0
            )
            await self.notifier.send(chat_id, t(lang, "monitoring_saved_auto"))
        elif status == "no_slots":
            self.requests.update(req.id, status="no_slots")
            ctx = self.conversations.get(req.user_id)
            ctx.request_id, ctx.pending = req.id, "offer_monitor"
            ctx.intent = req.intent.model_copy()
            await self.notifier.send(chat_id, t(lang, "no_slots_offer"))
        elif status == "rejected":
            self.requests.update(req.id, status="cancelled")
            await self.notifier.send(chat_id, t(lang, "rejected"))
        elif status == "cancelled":
            self.requests.update(req.id, status="cancelled")
            err = state.get("error")
            key = "payment_declined" if err == "payment_declined" else "login_cancelled"
            await self.notifier.send(chat_id, t(lang, key))
        else:
            log.warning(
                "request %s ended with status=%s error=%s", req.id, status, state.get("error")
            )
            key = "llm_budget_reached" if state.get("error") == "llm_budget" else "failed"
            await self._fail(req, chat_id, lang, key)

    async def _offer_slot(self, req: BookingRequest, chat_id: int, lang: str, slot: dict) -> None:
        when = fmt_slot(datetime.fromisoformat(slot["start"]), lang)
        await self.notifier.send(
            chat_id,
            t(lang, "slot_offer", service=service_text(req.intent, lang), when=when),
            [
                [
                    (t(lang, "btn_confirm"), callback_data(req.id, "confirm")),
                    (t(lang, "btn_reject"), callback_data(req.id, "reject")),
                ],
                [(t(lang, "btn_keep"), callback_data(req.id, "keep"))],
            ],
        )

    async def _fail(
        self, req: BookingRequest, chat_id: int, lang: str, key: str = "failed"
    ) -> None:
        self.requests.update(req.id, status="failed")
        self.logins.pop(req.user_id, None)
        await self.registry.close(req.task_id)
        await self.notifier.send(chat_id, t(lang, key))

    # ------------------------------------------------------------------ login

    async def _begin_login(self, req: BookingRequest, chat_id: int, lang: str) -> None:
        site = req.intent.site
        provider = self.provider_factory(site)
        adapter = await self.registry.get(req.task_id, req.user_id, site)
        lctx = LoginContext(user_id=req.user_id, site=site, adapter=adapter)
        try:
            step = await provider.start(lctx)
        except (ProviderNotAllowed, NotImplementedError):
            await self.notifier.send(chat_id, t(lang, "provider_not_allowed"))
            await self.runner.resume(req.task_id, "cancel", expect="login_required")
            self.requests.update(req.id, status="failed")
            return
        if provider.name == "chat" and req.user_id not in self._warned:
            self._warned.add(req.user_id)
            await self.notifier.send(chat_id, t(lang, "test_mode_warning"))
        session = LoginSession(req.id, chat_id, lang, provider, lctx)
        self.logins[req.user_id] = session
        await self._show_login_step(req.user_id, session, step)

    async def _show_login_step(self, user_id: int, s: LoginSession, step: LoginStep) -> None:
        req = self.requests.get(s.request_id)
        if req is None or not req.active:
            self.logins.pop(user_id, None)
            return
        lang = s.lang
        if step.kind == "ask":
            if step.error in ("bad_credentials", "wrong_otp"):
                text = t(lang, step.error)
            elif step.field == "username":
                text = t(lang, "ask_username", site=SITES[req.intent.site].name)
            elif step.field == "password":
                again = s.ctx.captcha_answer is not None  # password re-asked after a CAPTCHA
                text = t(lang, "ask_password_again" if again else "ask_password")
            elif step.field == "otp":
                text = t(lang, "ask_otp")
            else:
                text = t(lang, "ask_captcha")
            if step.photo:
                mid = await self.notifier.send_photo(s.chat_id, step.photo, text)
            else:
                mid = await self.notifier.send(s.chat_id, text)
            s.prompt_ids = [mid]
            return

        self.logins.pop(user_id, None)
        if step.kind == "failed":
            audit("login_failed", user=user_id, site=req.intent.site, reason=step.error or "")
            key = "llm_budget_reached" if step.error == "llm_budget" else "login_failed"
            await self.notifier.send(s.chat_id, t(lang, key))
            await self.runner.resume(req.task_id, "cancel", expect="login_required")
            self.requests.update(req.id, status="failed")
            await self.registry.close(req.task_id)
            return

        # done: persist ONLY the encrypted browser session, then continue the flow
        await self.registry.save_session(req.task_id, user_id, req.intent.site)
        audit("login_ok", user=user_id, site=req.intent.site)
        await self.notifier.send(s.chat_id, t(lang, "login_ok"))
        self.requests.update(req.id, status="searching")
        try:
            out = await self.runner.resume(req.task_id, "session_ready", expect="login_required")
        except Exception:
            log.exception("resume after login failed for request %s", req.id)
            await self._fail(req, s.chat_id, lang)
            return
        if out is not None:
            await self._render(req, s.chat_id, lang, out)
