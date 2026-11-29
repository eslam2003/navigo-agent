"""Security part 2: allowlist, admin approval, rate limit, input validation, request cap."""

import pytest

from app.bot import access as acc
from app.bot.access import (
    AccessMiddleware,
    AccessStore,
    TokenBucket,
    clean_text,
    valid_login_value,
)
from app.bot.texts import T
from app.core.config import Settings, get_settings

AR, EN = T["ar"], T["en"]
ADMIN, FRIEND, STRANGER = 100, 200, 666


@pytest.fixture(autouse=True)
def ids(monkeypatch):
    monkeypatch.setenv("ADMIN_USER_IDS", str(ADMIN))
    monkeypatch.setenv("ALLOWED_USER_IDS", f"{FRIEND}")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- fakes for aiogram events


class FakeUser:
    def __init__(self, uid, lang="ar"):
        self.id, self.language_code, self.full_name = uid, lang, "Someone"


class FakeMessage:
    def __init__(self, uid, text="hi", lang="ar"):
        self.from_user, self.text, self.answers = FakeUser(uid, lang), text, []

    async def answer(self, text, **kw):
        self.answers.append(text)


class FakeCallback:
    def __init__(self, uid, data="bk:x:confirm"):
        self.from_user, self.data, self.answers = FakeUser(uid), data, []

    async def answer(self, text=None, **kw):
        self.answers.append(text)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((chat_id, text, reply_markup))


@pytest.fixture
def mw(monkeypatch):
    monkeypatch.setattr(acc, "Message", FakeMessage)
    monkeypatch.setattr(acc, "CallbackQuery", FakeCallback)
    clock = Clock()
    m = AccessMiddleware(AccessStore(), clock=clock)
    m.clock_ref = clock
    return m


async def run(mw, event, bot=None):
    called = []

    async def handler(e, data):
        called.append(e)
        return "handled"

    await mw(handler, event, {"bot": bot or FakeBot()})
    return bool(called)


# ---------------------------------------------------------------- settings / store


def test_id_lists_accept_commas_or_json(monkeypatch):
    assert Settings(allowed_user_ids="1, 2,3").allowed_user_ids == [1, 2, 3]
    assert Settings(admin_user_ids="[7, 8]").admin_user_ids == [7, 8]
    assert Settings(allowed_user_ids="").allowed_user_ids == []


def test_store_allowlist_approve_revoke():
    s = AccessStore()
    assert s.is_allowed(ADMIN) and s.is_admin(ADMIN)
    assert s.is_allowed(FRIEND) and not s.is_admin(FRIEND)
    assert not s.is_allowed(STRANGER)
    s.approve(STRANGER)
    assert s.is_allowed(STRANGER) and STRANGER in s.users()
    assert s.revoke(STRANGER) and not s.is_allowed(STRANGER)
    assert s.revoke(FRIEND) is False  # allowed by .env: must be removed there


def test_redis_store_persists_approvals():
    import fakeredis

    r = fakeredis.FakeRedis(decode_responses=True)
    acc.RedisAccessStore(r).approve(STRANGER)
    assert acc.RedisAccessStore(r).is_allowed(STRANGER)  # survives a restart


# ---------------------------------------------------------------- middleware


async def test_stranger_is_refused_politely_logged_and_admin_pinged(mw, caplog):
    caplog.set_level("INFO", logger="navigo.audit")
    bot = FakeBot()
    msg = FakeMessage(STRANGER, "book me something", lang="en")
    assert not await run(mw, msg, bot)
    assert msg.answers == [EN["access_denied"]]
    assert bot.sent and bot.sent[0][0] == ADMIN and str(STRANGER) in bot.sent[0][1]
    assert bot.sent[0][2].inline_keyboard[0][0].callback_data == f"acc:ok:{STRANGER}"
    assert f'"event":"access_denied","user":{STRANGER}' in caplog.text
    assert "book me something" not in caplog.text  # a stranger's text is not kept

    again = FakeMessage(STRANGER)
    assert not await run(mw, again, bot)
    assert again.answers == [] and len(bot.sent) == 1  # throttled refusal and admin ping
    mw.clock_ref.t += acc.REFUSAL_EVERY + 1
    third = FakeMessage(STRANGER)
    await run(mw, third, bot)
    assert third.answers == [AR["access_denied"]] and len(bot.sent) == 1


async def test_stranger_buttons_are_refused(mw):
    cb = FakeCallback(STRANGER)
    assert not await run(mw, cb)
    assert cb.answers == [AR["access_denied_short"]]


async def test_allowed_users_pass(mw):
    assert await run(mw, FakeMessage(FRIEND))
    assert await run(mw, FakeMessage(ADMIN))
    assert await run(mw, FakeCallback(FRIEND))


async def test_rate_limit_per_user(mw):
    s = get_settings()
    results = [await run(mw, FakeMessage(FRIEND)) for _ in range(s.user_rate_burst + 2)]
    assert results[: s.user_rate_burst] == [True] * s.user_rate_burst
    assert results[-1] is False
    assert await run(mw, FakeMessage(ADMIN))  # other users unaffected
    mw.clock_ref.t += 10  # refills (20/min -> ~3 tokens in 10 s)
    assert await run(mw, FakeMessage(FRIEND))


def test_token_bucket_refill():
    clock = Clock()
    b = TokenBucket(rate_per_minute=60, burst=2, clock=clock)
    assert b.allow(1) and b.allow(1) and not b.allow(1)
    clock.t += 1.0
    assert b.allow(1) and not b.allow(1)


async def test_too_long_message_never_reaches_a_handler(mw):
    msg = FakeMessage(FRIEND, "x" * (get_settings().max_message_chars + 1))
    assert not await run(mw, msg)
    assert msg.answers == [AR["too_long"].format(max=get_settings().max_message_chars)]


# ---------------------------------------------------------------- input validation


def test_clean_text_strips_control_and_bidi_characters():
    raw = "احجز‮​ ميعاد\x00\x07 \tpassport\nغداً\x1b[31m "
    out = clean_text(raw)
    assert "‮" not in out and "​" not in out and "\x00" not in out and "\x1b" not in out
    assert "\n" in out and "\t" in out and out.startswith("احجز")


@pytest.mark.parametrize(
    ("field", "value", "ok"),
    [
        ("otp", "123456", True),
        ("otp", " 1234 ", True),
        ("otp", "12ab56", False),
        ("otp", "123", False),
        ("username", "demo", True),
        ("username", "x" * 129, False),
        ("username", "de\nmo", False),
        ("password", "p@ss w0rd!", True),
        ("password", "", False),
        ("captcha", "7", True),
    ],
)
def test_login_values_are_format_checked(field, value, ok):
    assert valid_login_value(field, value) is ok


async def test_invalid_otp_is_never_sent_to_the_site(tmp_path):
    from app.adapters.registry import AdapterRegistry
    from app.adapters.session_store import SessionStore
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.requests import BookingLedger, RequestStore
    from app.agent.runner import BookingRunner
    from app.bot.booking import BookingCoordinator
    from tests.fakes import FakeAdapter, FakeSite
    from tests.test_booking_flow import FakeNotifier, do_login, intent, make  # noqa: F401

    site = FakeSite({"passport": [2]})
    adapters = []

    def factory(s, st):
        a = FakeAdapter(site, st)
        adapters.append(a)
        return a

    reg = AdapterRegistry(SessionStore(tmp_path), factory)
    notifier = FakeNotifier()
    coord = BookingCoordinator(
        BookingRunner(GraphDeps(reg, BookingLedger())), reg, RequestStore(),
        ConversationStore(), notifier,
    )  # fmt: skip
    await coord.start_request(FRIEND, 1, intent(), "D", "ar")
    await do_login(coord, notifier, user=FRIEND)
    assert notifier.last()["text"] == AR["ask_otp"]
    await coord.handle_login_input(FRIEND, 1, 60, "12ab")  # not digits
    assert notifier.last()["text"] == AR["invalid_otp"]
    assert coord.logins[FRIEND].ctx.awaiting == "otp"  # still waiting, nothing submitted


# ---------------------------------------------------------------- max active requests


async def test_max_active_requests_per_user(monkeypatch, tmp_path):
    from app.adapters.registry import AdapterRegistry
    from app.adapters.session_store import SessionStore
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.requests import BookingLedger, RequestStore
    from app.agent.runner import BookingRunner
    from app.bot.booking import BookingCoordinator
    from tests.fakes import FakeAdapter, FakeSite
    from tests.test_booking_flow import FakeNotifier, intent

    monkeypatch.setenv("MAX_ACTIVE_REQUESTS_PER_USER", "2")
    get_settings.cache_clear()
    site = FakeSite({"passport": [], "visa": [], "dental": []})
    sessions = SessionStore(tmp_path)
    sessions.save(FRIEND, "mock", {"ok": True})
    reg = AdapterRegistry(sessions, lambda s, st: FakeAdapter(site, st))
    notifier = FakeNotifier()
    coord = BookingCoordinator(
        BookingRunner(GraphDeps(reg, BookingLedger())), reg, RequestStore(),
        ConversationStore(), notifier,
    )  # fmt: skip
    for svc in ("passport", "visa"):
        assert await coord.start_request(FRIEND, 1, intent(service=svc, monitor_if_none=True),
                                         "D", "ar")  # fmt: skip
    assert len(coord.requests.active(FRIEND)) == 2
    third = await coord.start_request(FRIEND, 1, intent(service="dental"), "D", "ar")
    assert third is None
    assert notifier.last()["text"] == AR["too_many_active"].format(n=2)
    # the same request again is not "new": it is reported as already active, not refused
    same = await coord.start_request(
        FRIEND, 1, intent(service="passport", monitor_if_none=True), "D", "ar"
    )
    assert same is not None


# ---------------------------------------------------------------- admin commands


class StubCoordinator:
    def __init__(self):
        import asyncio

        from app.agent.prefs import PrefsStore

        self.prefs = PrefsStore()
        self.cancelled = []
        self._lock = asyncio.Lock()

    def user_lock(self, uid):
        return self._lock

    async def cancel_all(self, uid):
        self.cancelled.append(uid)
        return 2


async def test_admin_commands(caplog):
    from app.bot.handlers import cmd_admin

    caplog.set_level("INFO", logger="navigo.audit")
    store, bot, coord = AccessStore(), FakeBot(), StubCoordinator()

    m = FakeMessage(FRIEND, f"/approve {STRANGER}")
    await cmd_admin(m, bot, coord, store)
    assert m.answers == [AR["admin_only"]] and not store.is_allowed(STRANGER)
    assert f'"event":"admin_denied","user":{FRIEND}' in caplog.text

    m = FakeMessage(ADMIN, f"/approve {STRANGER}")
    await cmd_admin(m, bot, coord, store)
    assert store.is_allowed(STRANGER)
    assert bot.sent[-1] == (STRANGER, AR["access_approved_user"], None)
    assert f'"event":"access_approved","user":{STRANGER},"by":{ADMIN}' in caplog.text

    m = FakeMessage(ADMIN, f"/revoke {STRANGER}")
    await cmd_admin(m, bot, coord, store)
    assert not store.is_allowed(STRANGER) and coord.cancelled == [STRANGER]
    assert m.answers == [AR["access_revoked_admin"].format(uid=STRANGER, n=2)]

    m = FakeMessage(ADMIN, f"/revoke {FRIEND}")
    await cmd_admin(m, bot, coord, store)
    assert m.answers == [AR["access_env_user"].format(uid=FRIEND)]

    m = FakeMessage(ADMIN, "/approve someone")
    await cmd_admin(m, bot, coord, store)
    assert m.answers == [AR["admin_usage"].format(cmd="approve")]
