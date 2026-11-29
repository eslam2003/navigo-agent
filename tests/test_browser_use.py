"""Phase 6: browser-use adapter, LLM budget, adapter mode selection.

Offline only. The browser test drives the REAL browser-use agent against mock_site, but with a
scripted pydantic-ai FunctionModel instead of Gemini: zero LLM calls, real CDP attach, real
type_secret, real domain guard.
"""

from datetime import datetime, timedelta

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.adapters.base import (
    AuthError,
    LLMBudgetExceeded,
    LoginStatus,
    PaymentConfirmationRequired,
    SessionExpired,
    SlotInfo,
)
from app.adapters.browser_use_adapter import (
    BookOut,
    BrowserUseAdapter,
    LLMBudget,
    LoginOut,
    SessionOut,
    SlotOut,
    SlotsOut,
    TaskOutcome,
)
from app.adapters.registry import AdapterRegistry
from app.adapters.session_store import SessionStore
from app.agent.prefs import PrefsStore
from app.bot.handlers import mode_label, set_mode
from app.bot.texts import T
from mock_site.state import STATE
from tests.fakes import FakeAdapter, FakeSite
from tests.mock_server import ADMIN, running_mock_site

AR = T["ar"]
COOKIES = {"cookies": [{"name": "s", "value": "v", "domain": "localhost", "path": "/"}]}


class ScriptedRunner:
    """Fake TaskRunner: returns queued outputs and records what the adapter asked for."""

    def __init__(self, *outputs, steps=2):
        self.outputs = list(outputs)
        self.steps = steps
        self.calls: list[dict] = []

    async def __call__(self, task, schema, secrets, max_steps):
        self.calls.append({"task": task, "schema": schema, "secrets": secrets, "max": max_steps})
        out = self.outputs.pop(0)
        if out == "cap":
            return TaskOutcome("max_steps", None, steps=max_steps, requests=max_steps + 1)
        return TaskOutcome("completed", out, steps=self.steps, requests=self.steps, input_tokens=10)


def adapter(runner, state=COOKIES):
    return BrowserUseAdapter(
        "http://localhost:8001",
        state,
        services={"passport": "Passport Renewal"},
        task_runner=runner,
    )


# ---------------------------------------------------------------- budget


def test_budget_allowance_keeps_a_reserve_and_caps():
    b = LLMBudget(max_steps=15, max_calls=18)
    assert b.allowance(6) == 6
    b.charge(TaskOutcome("completed", None, steps=12, requests=14))
    assert b.allowance(6) == 3  # max_calls 18 - 14 - 1 reserve
    b.charge(TaskOutcome("completed", None, steps=3, requests=3))
    assert b.allowance(6) == 0
    assert "llm_calls=17/18" in b.summary()


async def test_budget_exhausted_stops_before_calling_the_model():
    runner = ScriptedRunner(SlotsOut(logged_in=True), SlotsOut(logged_in=True), steps=8)
    a = adapter(runner)
    a.budget = LLMBudget(max_steps=15, max_calls=18)
    await a.list_slots("passport")
    await a.list_slots("passport")  # 16 steps used: over max_steps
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


async def test_payment_stop_is_cached_across_graph_reruns():
    slot = SlotInfo("visa-1", "visa", datetime(2026, 12, 1, 9))
    runner = ScriptedRunner(
        BookOut(state="payment_required", fee_text="I confirm paying 150 EGP"),
        BookOut(state="booked", booking_ref=" MB-1234 "),
    )
    a = adapter(runner)
    for _ in range(2):  # the graph re-runs `book` on resume: no second LLM task
        with pytest.raises(PaymentConfirmationRequired) as e:
            await a.book(slot, "Demo User")
        assert (e.value.amount, e.value.currency) == ("150", "EGP")
    assert len(runner.calls) == 1
    assert "do NOT tick" in runner.calls[0]["task"]
    result = await a.book(slot, "Demo User", payment_confirmed=True)
    assert result.ref == "MB-1234" and result.paid
    assert "APPROVED" in runner.calls[1]["task"]
    assert runner.calls[1]["secrets"] == {"full_name": "Demo User"}


# ---------------------------------------------------------------- mode selection


def test_registry_uses_browser_use_only_when_forced(tmp_path):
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
    import asyncio

    asyncio.run(reg.get("t1", 1, "mock"))
    asyncio.run(reg.get("t2", 2, "mock"))
    assert made == ["playwright", "browser_use"]
    # no mode_for (the monitoring worker): always the deterministic adapter
    AdapterRegistry(SessionStore(tmp_path), det, forced_factory=forced)
    asyncio.run(AdapterRegistry(SessionStore(tmp_path), det).get("t3", 2, "mock"))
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
    from app.adapters.registry import AdapterRegistry as Reg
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
    reg = Reg(sessions, lambda s, st: OverBudget(site, st))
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


class ScriptedModel:
    """pydantic-ai FunctionModel script: per task a list of python cells, then the delivery.

    The delivery is finish_from_repl('out'): the result is the `out` variable the cells built
    from the real page, so nothing is faked on the way back.
    """

    def __init__(self, tasks):
        self.tasks = list(tasks)
        self.cell = 0
        self.seen: list[str] = []  # everything the "model" received

    def __call__(self, messages, info: AgentInfo) -> ModelResponse:
        self.seen.append(repr(messages))
        cells = self.tasks[0]
        if self.cell < len(cells):
            self.cell += 1
            return ModelResponse(parts=[ToolCallPart("python", {"code": cells[self.cell - 1]})])
        self.tasks.pop(0)
        self.cell = 0
        return ModelResponse(parts=[ToolCallPart("finish_from_repl", {"expression": "out"})])


def q(testid: str) -> str:
    return f"document.querySelector('[data-testid={testid}]')"


def fill(testid: str, secret: str) -> str:
    return f'js("{q(testid)}.focus()")\ntype_secret("{secret}")\n'


def click(testid: str) -> str:
    return f'js("{q(testid)}.click()")\nwait_for_load()\n'


def has(testid: str) -> str:
    return f'js("return !!{q(testid)}")'


@pytest.fixture(scope="module")
def site():
    with running_mock_site() as url:
        yield url


LOGIN_CELLS = [
    'goto_url("http://offsite.invalid/")',  # must be refused by the domain guard
    'goto_url(BASE + "/login")\nwait_for_load()\n'
    + fill("username", "username")
    + fill("password", "password")
    + click("login-submit")
    + f'out = {{"state": "otp_required" if {has("otp-input")} else "error"}}',
]
OTP_CELLS = [
    fill("otp-input", "otp")
    + click("otp-submit")
    + f'out = {{"state": "logged_in" if {has("current-user")} else "wrong_otp"}}'
]
SLOTS_CELLS = [
    'goto_url(BASE + "/services/visa/slots")\nwait_for_load()\n'
    "rows = js(\"return [...document.querySelectorAll('[data-testid=slot]')]"
    '.map(r => [r.dataset.slotId, r.dataset.start])")\n'
    f'out = {{"logged_in": {has("current-user")}, '
    '"slots": [{"id": i, "start": st} for i, st in rows]}'
]
FEE_CELLS = [
    'goto_url(BASE + "/book/" + SLOT)\nwait_for_load()\n'
    f"label = js(\"return {q('confirm-payment')}.closest('label').innerText\")\n"
    'out = {"state": "payment_required", "fee_text": label}'
]
BOOK_CELLS = [
    fill("full-name", "full_name")
    + click("confirm-payment")
    + click("book-submit")
    + f'out = {{"state": "booked", "booking_ref": js("return {q("booking-ref")}.innerText")}}'
]


def with_vars(cells: list[str], **v: str) -> list[str]:
    prefix = "".join(f"{k} = {val!r}\n" for k, val in v.items())
    return [prefix + c for c in cells]


@pytest.mark.browser
async def test_real_browser_use_drives_mock_site_without_llm(site, tmp_path):
    STATE.reset()
    STATE.add_slot("visa", datetime.now().replace(microsecond=0) + timedelta(days=2))
    model = ScriptedModel(
        [
            with_vars(LOGIN_CELLS, BASE=site),
            OTP_CELLS,
            with_vars(SLOTS_CELLS, BASE=site),
        ]
    )
    a = BrowserUseAdapter(
        site, None, services={"visa": "Visa Appointment"}, llm=FunctionModel(model)
    )
    store = SessionStore(tmp_path)
    try:
        assert await a.login("demo", "demo123") is LoginStatus.OTP_REQUIRED
        assert "not in allowed_domains" in model.seen[1]  # refused by the domain guard
        code = httpx.get(f"{site}/admin/otp/demo", headers=ADMIN).json()["otp"]
        await a.submit_otp(code)
        assert await a.check_session()

        slots = await a.list_slots("visa")
        assert [s.id for s in slots] == [s.id for s in STATE.free_slots("visa")]
        slot = slots[0]

        # paid service: the agent reports the fee and does NOT submit
        model.tasks.append(with_vars(FEE_CELLS, BASE=site, SLOT=slot.id))
        with pytest.raises(PaymentConfirmationRequired) as e:
            await a.book(slot, "Demo User")
        assert (e.value.amount, e.value.currency) == ("150", "EGP")
        assert not STATE.bookings

        # the user pressed [Pay]
        model.tasks.append(BOOK_CELLS)
        result = await a.book(slot, "Demo User", payment_confirmed=True)
        booking = next(iter(STATE.bookings.values()))
        assert len(STATE.bookings) == 1 and booking.paid and result.paid
        assert result.ref == booking.ref and booking.full_name == "Demo User"

        store.save(7, "mock", await a.export_state())  # stored encrypted, like Playwright's
        assert store.load(7, "mock")["cookies"]
        assert a.budget.tasks == 5 and a.budget.calls == len(model.seen)
    finally:
        await a.close()

    everything = "\n".join(model.seen)
    for secret in ("demo123", code, "Demo User"):
        assert secret not in everything  # secrets never reached the model
