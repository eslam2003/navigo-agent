"""Phase 6: browser-use adapter (0.13, action allowlist), LLM budget, rate limit, mode selection.

Offline only. The browser test drives the REAL browser-use agent against mock_site with a
scripted chat model instead of Gemini: zero LLM calls, real CDP attach, real secret
placeholders, real domain guards.
"""

import asyncio
import re
from datetime import datetime, timedelta

import pytest
from browser_use.llm.exceptions import ModelProviderError
from browser_use.llm.views import ChatInvokeCompletion, ChatInvokeUsage

from app.adapters.base import (
    AuthError,
    LLMBudgetExceeded,
    LoginStatus,
    PaymentConfirmationRequired,
    SessionExpired,
    SlotInfo,
)
from app.adapters.browser_use_adapter import (
    ALLOWED_ACTIONS,
    FORBIDDEN_ACTIONS,
    BookOut,
    BrowserUseAdapter,
    LimitedChatModel,
    LLMBudget,
    LoginOut,
    SessionOut,
    SlotOut,
    SlotsOut,
    TaskOutcome,
    build_tools,
)
from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.prefs import PrefsStore
from app.bot.handlers import mode_label, set_mode
from app.bot.texts import T
from app.core.ratelimit import AsyncRateLimiter
from mock_site.state import STATE
from tests.fakes import FakeAdapter, FakeSite
from tests.mock_server import running_mock_site

AR = T["ar"]
COOKIES = {"cookies": [{"name": "s", "value": "v", "domain": "localhost", "path": "/"}]}


# ---------------------------------------------------------------- no code execution


def test_code_execution_and_file_actions_are_not_available():
    registered = set(build_tools().registry.registry.actions)
    assert registered <= ALLOWED_ACTIONS
    assert not registered & FORBIDDEN_ACTIONS
    for name in ("evaluate", "write_file", "read_file", "replace_file", "upload_file", "search"):
        assert name not in registered
    assert {"navigate", "click", "input", "done"} <= registered


def test_no_python_or_eval_tool_exists_in_the_installed_browser_use():
    """browser-use 1.x's model-written `python` tool must never come back via an upgrade."""
    import importlib.metadata as md

    assert md.version("browser-use").startswith("0.13."), "1.x runs model-written Python"
    from browser_use import Tools

    every = set(Tools().registry.registry.actions)
    assert "python" not in every and "run_python" not in every


# ---------------------------------------------------------------- fake runner


class ScriptedRunner:
    """Fake TaskRunner: returns queued outputs and charges one call per step to the budget."""

    def __init__(self, *outputs, steps=2):
        self.outputs = list(outputs)
        self.steps = steps
        self.calls: list[dict] = []

    async def __call__(self, task, schema, secrets, max_steps, budget):
        self.calls.append({"task": task, "schema": schema, "secrets": secrets, "max": max_steps})
        out = self.outputs.pop(0)
        if out == "cap":
            for _ in range(max_steps):
                budget.take_call()
            return TaskOutcome("max_steps", None, steps=max_steps)
        for _ in range(self.steps):
            budget.take_call()
        return TaskOutcome("completed", out, steps=self.steps)


def adapter(runner, state=COOKIES, page="p-1 p-2 bad MB-1 MB-1234"):
    """Adapter with a fake runner; `page` is what the deterministic cross-checks see."""
    a = BrowserUseAdapter(
        "http://localhost:8001",
        state,
        services={"passport": "Passport Renewal"},
        task_runner=runner,
    )

    async def page_content():
        return page

    a._page_html = a._page_text = page_content
    return a


# ---------------------------------------------------------------- budget


def test_budget_allowance_and_hard_call_cap():
    b = LLMBudget(max_steps=15, max_calls=18)
    assert b.allowance(6) == 6
    for _ in range(14):
        b.take_call()
    b.finish_task(12)
    assert b.allowance(6) == 3  # only 3 steps left
    for _ in range(4):
        b.take_call()
    with pytest.raises(LLMBudgetExceeded):
        b.take_call()  # refused BEFORE a request is sent
    assert b.calls == 18 and b.exhausted and "llm_calls=18/18" in b.summary()


async def test_budget_exhausted_stops_before_calling_the_model():
    runner = ScriptedRunner(SlotsOut(logged_in=True), SlotsOut(logged_in=True), steps=6)
    a = adapter(runner)
    a.budget = LLMBudget(max_steps=12, max_calls=18)
    await a.list_slots("passport")
    await a.list_slots("passport")  # 12 steps used
    with pytest.raises(LLMBudgetExceeded):
        await a.list_slots("passport")
    assert len(runner.calls) == 2


async def test_task_hitting_its_step_cap_is_a_budget_stop():
    a = adapter(ScriptedRunner("cap"))
    with pytest.raises(LLMBudgetExceeded):
        await a.list_slots("passport")


async def test_task_gets_at_most_the_per_task_cap():
    runner = ScriptedRunner(SlotsOut(logged_in=True))
    await adapter(runner).list_slots("passport")
    assert runner.calls[0]["max"] == 6


def test_invalid_llm_output_is_rejected_by_the_schema():
    import pydantic

    with pytest.raises(pydantic.ValidationError):
        BookOut.model_validate({"state": "booked_and_paid_everything", "booking_ref": "x"})
    with pytest.raises(pydantic.ValidationError):
        SlotsOut.model_validate({"logged_in": "maybe", "slots": "all of them"})


# ---------------------------------------------------------------- rate limit (429 -> wait)


def completion():
    usage = ChatInvokeUsage(
        prompt_tokens=100, prompt_cached_tokens=0, prompt_cache_creation_tokens=0,
        prompt_image_tokens=0, completion_tokens=7, total_tokens=107,
    )  # fmt: skip
    return ChatInvokeCompletion(completion="ok", usage=usage)


class FlakyModel:
    model = "fake"

    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.calls = 0

    async def ainvoke(self, messages, output_format=None, **kw):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ModelProviderError("quota", status_code=429)
        return completion()


async def test_429_waits_through_the_limiter_instead_of_failing(monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    budget = LLMBudget(15, 18)
    limiter = AsyncRateLimiter(1, 0.0)
    m = LimitedChatModel(FlakyModel(fail_times=1), budget, limiter, retries=2)
    out = await m.ainvoke([])
    assert out.completion == "ok"
    assert slept and max(slept) >= 30  # waited (429 cool-down), did not fail
    assert limiter._cooldown_until > 0  # every other caller waits too
    assert budget.calls == 2 and budget.input_tokens == 100 and budget.output_tokens == 7


async def test_call_cap_is_enforced_before_the_request():
    budget = LLMBudget(15, 1)
    inner = FlakyModel(fail_times=0)
    m = LimitedChatModel(inner, budget, AsyncRateLimiter(1, 0.0), retries=0)
    await m.ainvoke([])
    with pytest.raises(LLMBudgetExceeded):
        await m.ainvoke([])
    assert inner.calls == 1  # the second request was never sent


def test_browser_use_and_intent_parsing_share_one_limiter():
    from app.adapters.browser_use_adapter import default_limiter
    from app.agent.llm import get_limiter, get_llm

    assert default_limiter() is get_limiter() is get_llm()._limiter


# ---------------------------------------------------------------- adapter logic (no browser)


async def test_no_saved_session_means_logged_out_without_llm():
    runner = ScriptedRunner()
    assert await adapter(runner, state=None).check_session() is False
    assert runner.calls == []


async def test_check_session_result_is_reused():
    runner = ScriptedRunner(SessionOut(logged_in=True))
    a = adapter(runner)
    assert await a.check_session() and await a.check_session()
    assert len(runner.calls) == 1


async def test_secrets_go_through_sensitive_data_never_the_task_text():
    runner = ScriptedRunner(LoginOut(state="otp_required"), LoginOut(state="logged_in"))
    a = adapter(runner, state=None)
    assert await a.login("demo", "s3cret-pass") is LoginStatus.OTP_REQUIRED
    await a.submit_otp("123456")
    assert await a.check_session()  # known after OTP, no extra call
    login, otp = runner.calls
    assert login["secrets"] == {"username": "demo", "password": "s3cret-pass"}
    assert "s3cret-pass" not in login["task"] and "demo" not in login["task"]
    assert otp["secrets"] == {"otp": "123456"} and "123456" not in otp["task"]
    assert len(runner.calls) == 2


async def test_wrong_credentials_and_wrong_otp(monkeypatch):
    a = adapter(ScriptedRunner(LoginOut(state="bad_credentials"), LoginOut(state="wrong_otp")))

    async def no_captcha():
        return None

    monkeypatch.setattr(a, "_captcha_check", no_captcha)
    with pytest.raises(AuthError):
        await a.login("demo", "nope")
    with pytest.raises(AuthError):
        await a.submit_otp("000000")


async def test_list_slots_parses_sorts_and_detects_logout():
    runner = ScriptedRunner(
        SlotsOut(
            logged_in=True,
            slots=[
                SlotOut(id="p-2", start="2026-12-02T10:00"),
                SlotOut(id="p-1", start="2026-12-01T09:00"),
                SlotOut(id="bad", start="tomorrow-ish"),
            ],
        ),
        SlotsOut(logged_in=False),
    )
    a = adapter(runner)
    slots = await a.list_slots("passport")
    assert [s.id for s in slots] == ["p-1", "p-2"]
    assert "'Passport Renewal' (code 'passport')" in runner.calls[0]["task"]
    with pytest.raises(SessionExpired):
        await a.list_slots("passport")


async def test_payment_stop_is_cached_across_graph_reruns(monkeypatch):
    """LLM path (when the deterministic fee check finds nothing)."""
    slot = SlotInfo("visa-1", "visa", datetime(2026, 12, 1, 9))
    runner = ScriptedRunner(
        BookOut(state="payment_required", fee_text="I confirm paying 150 EGP"),
        BookOut(state="booked", booking_ref=" MB-1234 "),
    )
    a = adapter(runner)

    async def no_fee_found(slot):
        return None

    monkeypatch.setattr(a, "_detect_fee", no_fee_found)
    for _ in range(2):  # the graph re-runs `book` on resume: no second LLM task
        with pytest.raises(PaymentConfirmationRequired) as e:
            await a.book(slot, "Demo User")
        assert (e.value.amount, e.value.currency) == ("150", "EGP")
    assert len(runner.calls) == 1 and a.budget.calls == 2
    assert "do NOT tick" in runner.calls[0]["task"]
    result = await a.book(slot, "Demo User", payment_confirmed=True)
    assert result.ref == "MB-1234" and result.paid
    assert "APPROVED" in runner.calls[1]["task"]
    assert runner.calls[1]["secrets"] == {"full_name": "Demo User"}


# ---------------------------------------------------------------- mode selection


async def test_registry_uses_browser_use_only_when_forced(tmp_path):
    site = FakeSite({"passport": [1]})
    made = []

    def det(s, st):
        made.append("playwright")
        return FakeAdapter(site, st)

    def forced(s, st):
        made.append("browser_use")
        return FakeAdapter(site, st)

    modes = {1: "playwright", 2: "browser_use"}
    reg = AdapterRegistry(
        SessionStore(tmp_path), det, mode_for=modes.__getitem__, forced_factory=forced
    )
    await reg.get("t1", 1, "mock")
    await reg.get("t2", 2, "mock")
    assert made == ["playwright", "browser_use"]
    # no mode_for (the monitoring worker): always the deterministic adapter
    await AdapterRegistry(SessionStore(tmp_path), det, forced_factory=forced).get("t3", 2, "mock")
    assert made[-1] == "playwright"


def test_mode_set_and_label():
    class C:
        prefs = PrefsStore()

    c = C()
    assert mode_label(c, 1, "ar") == AR["mode_default"].format(mode=AR["mode_playwright"])
    assert set_mode(c, 1, "browser_use", "ar") == AR["mode_set"].format(mode=AR["mode_browser_use"])
    assert c.prefs.get(1).adapter_mode == "browser_use"
    set_mode(c, 1, "default", "en")
    assert c.prefs.get(1).adapter_mode is None


# ---------------------------------------------------------------- graph: budget stop


async def test_budget_stop_tells_the_user(tmp_path):
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.intent import BookingIntent
    from app.agent.requests import BookingLedger, RequestStore
    from app.agent.runner import BookingRunner
    from app.bot.booking import BookingCoordinator
    from tests.test_booking_flow import FakeNotifier

    site = FakeSite({"passport": [2]})

    class OverBudget(FakeAdapter):
        async def list_slots(self, service):
            raise LLMBudgetExceeded("cap")

    sessions = SessionStore(tmp_path)
    sessions.save(1, "mock", {"ok": True})
    reg = AdapterRegistry(sessions, lambda s, st: OverBudget(site, st))
    notifier = FakeNotifier()
    coord = BookingCoordinator(
        BookingRunner(GraphDeps(reg, BookingLedger())), reg, RequestStore(),
        ConversationStore(), notifier,
    )  # fmt: skip
    intent = BookingIntent(action="book", service="passport", date_flexible=True,
                           monitor_if_none=True, language="ar")  # fmt: skip
    req = await coord.start_request(1, 1, intent, "D", "ar")
    assert notifier.last()["text"] == AR["llm_budget_reached"]
    assert coord.requests.get(req.id).status == "failed"  # not silently sent to monitoring
    assert site.book_calls == 0


# ---------------------------------------------------------------- real browser-use, fake model


def idx(state: str, pattern: str) -> int:
    """Index of the first interactive element whose line matches `pattern`."""
    m = re.search(rf"\[(\d+)\]<[^\n]*{pattern}", state)
    assert m, f"no element matching {pattern!r} in:\n{state[-1500:]}"
    return int(m.group(1))


def typed(state: str, pattern: str, secret: str) -> dict:
    """Type a secret placeholder: the real value is substituted by browser-use, unseen."""
    return {"input": {"index": idx(state, pattern), "text": f"<secret>{secret}</secret>"}}


def done(data: dict) -> list[dict]:
    return [{"done": {"success": True, "data": data}}]


class ScriptedChat:
    """A chat model that plays the agent: per task a list of step functions(state) -> actions.

    It sees exactly what Gemini would see (the browser_use messages), so the test can assert
    that secrets never appear there.
    """

    model = "scripted"

    def __init__(self):
        self.tasks: list[list] = []
        self.step = 0
        self.seen: list[str] = []

    async def ainvoke(self, messages, output_format=None, **kw):
        text = "\n".join(str(getattr(m, "content", "")) for m in messages)
        self.seen.append(text)
        state = text[text.rfind("<browser_state>") :]
        actions = self.tasks[0][self.step](state)
        self.step += 1
        if self.step == len(self.tasks[0]):
            self.tasks.pop(0)
            self.step = 0
        out = output_format.model_validate({"memory": "scripted", "action": actions})
        usage = ChatInvokeUsage(
            prompt_tokens=len(text) // 4, prompt_cached_tokens=0, prompt_cache_creation_tokens=0,
            prompt_image_tokens=0, completion_tokens=20, total_tokens=len(text) // 4 + 20,
        )  # fmt: skip
        return ChatInvokeCompletion(completion=out, usage=usage)


@pytest.fixture(scope="module")
def site():
    with running_mock_site() as url:
        yield url


@pytest.mark.browser
async def test_real_browser_use_drives_mock_site_without_llm(site):
    STATE.reset()
    STATE.add_slot("visa", datetime.now().replace(microsecond=0) + timedelta(days=2))
    chat = ScriptedChat()
    a = BrowserUseAdapter(site, None, services={"visa": "Visa Appointment"}, llm=chat)
    try:
        # login (the task URL /login is opened without a model call)
        chat.tasks.append(
            [
                lambda s: [{"navigate": {"url": "http://offsite.invalid/"}}],  # refused
                lambda s: [{"navigate": {"url": f"{site}/login"}}],
                lambda s: [
                    typed(s, "name=username", "username"),
                    typed(s, "type=password", "password"),
                    {"click": {"index": idx(s, "type=submit")}},
                ],
                lambda s: done({"state": "otp_required" if "name=code" in s else "error"}),
            ]
        )  # fmt: skip
        assert await a.login("demo", "demo123") is LoginStatus.OTP_REQUIRED
        assert "offsite.invalid" in a.blocked_requests  # aborted at the network level
        code = STATE.last_otp["demo"]

        chat.tasks.append(
            [
                lambda s: [
                    typed(s, "name=code", "otp"),
                    {"click": {"index": idx(s, "type=submit")}},
                ],
                lambda s: done({"state": "wrong_otp" if "/login" in s else "logged_in"}),
            ]
        )
        await a.submit_otp(code)
        assert await a.check_session()

        free = STATE.free_slots("visa")

        def read_slots(s):
            assert all(f"/book/{x.id}" in s for x in free)  # visible to the model via href
            return done(
                {
                    "logged_in": True,
                    "slots": [{"id": x.id, "start": x.start.isoformat()} for x in free],
                }
            )

        chat.tasks.append(
            [lambda s: [{"navigate": {"url": f"{site}/services/visa/slots"}}], read_slots]
        )
        slots = await a.list_slots("visa")
        assert [x.id for x in slots] == [x.id for x in free]
        slot = slots[0]

        # paid service: the fee is detected deterministically -> 0 LLM calls, nothing submitted
        calls_before = a.budget.calls
        for _ in range(2):  # the graph re-runs `book` on resume
            with pytest.raises(PaymentConfirmationRequired) as e:
                await a.book(slot, "Demo User")
            assert (e.value.amount, e.value.currency) == ("150", "EGP")
        assert a.budget.calls == calls_before and not STATE.bookings

        # the user pressed [Pay]
        chat.tasks.append(
            [
                lambda s: [
                    typed(s, "name=full_name", "full_name"),
                    {"click": {"index": idx(s, "type=checkbox")}},
                    {"click": {"index": idx(s, "type=submit")}},
                ],
                lambda s: done(
                    {"state": "booked", "booking_ref": re.search(r"MB-\w+", s).group(0)}
                ),
            ]
        )  # fmt: skip
        result = await a.book(slot, "Demo User", payment_confirmed=True)
        booking = next(iter(STATE.bookings.values()))
        assert len(STATE.bookings) == 1 and booking.paid and result.paid
        assert result.ref == booking.ref and booking.full_name == "Demo User"

        state = await a.export_state()  # stored encrypted by SessionStore, like Playwright's
        assert state["cookies"]
        assert a.budget.calls == len(chat.seen) and a.budget.tasks == 4, a.budget.summary()
        assert a.budget.input_tokens > 0
    finally:
        await a.close()

    everything = "\n".join(chat.seen)
    for secret in ("demo123", code, "Demo User"):
        assert secret not in everything  # secrets never reached the model


@pytest.mark.browser
async def test_network_guard_blocks_requests_to_other_hosts(site):
    a = BrowserUseAdapter(site, None, task_runner=ScriptedRunner())
    try:
        page = await a._page()
        await page.goto(site + "/login")
        await page.evaluate(
            "fetch('http://example.invalid/x').catch(() => null)"  # page-initiated request
        )
        await page.wait_for_timeout(300)
        assert "example.invalid" in a.blocked_requests
    finally:
        await a.close()


async def test_free_form_tells_the_agent_there_is_no_fee(monkeypatch):
    from app.adapters.browser_use_adapter import NO_FEE

    runner = ScriptedRunner(BookOut(state="booked", booking_ref="MB-1"))
    a = adapter(runner)

    async def no_fee(slot):
        return NO_FEE

    monkeypatch.setattr(a, "_detect_fee", no_fee)
    slot = SlotInfo("p-1", "passport", datetime(2026, 12, 1, 9))
    assert (await a.book(slot, "Demo User")).ref == "MB-1"
    assert "no fee (checked)" in runner.calls[0]["task"]


async def test_unverified_payment_claim_is_never_trusted(monkeypatch):
    """Live run 2026-11-29: the model claimed payment_required on a free form, no amount."""
    from app.adapters.base import AdapterError
    from app.adapters.browser_use_adapter import NO_FEE

    slot = SlotInfo("p-1", "passport", datetime(2026, 12, 1, 9))
    for found, claim in ((NO_FEE, "I confirm paying 150 EGP"), (None, None)):
        a = adapter(ScriptedRunner(BookOut(state="payment_required", fee_text=claim)))

        async def detect(slot, found=found):
            return found

        monkeypatch.setattr(a, "_detect_fee", detect)
        with pytest.raises(AdapterError) as e:
            await a.book(slot, "Demo User")
        assert not isinstance(e.value, PaymentConfirmationRequired)


@pytest.mark.browser
async def test_deterministic_fee_check_on_real_forms(site):
    from app.adapters.browser_use_adapter import NO_FEE

    STATE.reset()
    paid = STATE.add_slot("visa", datetime.now() + timedelta(days=2))
    free = STATE.free_slots("passport")[0]
    a = BrowserUseAdapter(site, None, task_runner=ScriptedRunner())
    try:
        # logged out: the site redirects to its login form -> inconclusive, never "no fee"
        assert await a._detect_fee(SlotInfo(free.id, "passport", free.start)) is None
        await (await a._page()).context.add_cookies(
            [{"name": "mb_session", "value": STATE.new_session("demo"), "url": site}]
        )
        assert await a._detect_fee(SlotInfo(paid.id, "visa", paid.start)) == ("150", "EGP")
        assert await a._detect_fee(SlotInfo(free.id, "passport", free.start)) == NO_FEE
    finally:
        await a.close()


async def test_invented_slots_are_rejected():
    from app.adapters.base import AdapterError

    runner = ScriptedRunner(
        SlotsOut(logged_in=True, slots=[SlotOut(id="p-1", start="2026-12-01T09:00"),
                                        SlotOut(id="ghost-9", start="2026-12-01T10:00")])
    )  # fmt: skip
    with pytest.raises(AdapterError):
        await adapter(runner).list_slots("passport")


async def test_booking_claim_must_show_the_reference(monkeypatch):
    from app.adapters.base import AdapterError
    from app.adapters.browser_use_adapter import NO_FEE

    a = adapter(ScriptedRunner(BookOut(state="booked", booking_ref="MB-FAKE")), page="Thanks!")

    async def no_fee(slot):
        return NO_FEE

    monkeypatch.setattr(a, "_detect_fee", no_fee)
    with pytest.raises(AdapterError) as e:
        await a.book(SlotInfo("p-1", "passport", datetime(2026, 12, 1, 9)), "Demo User")
    assert "unverified booking claim" in str(e.value)
