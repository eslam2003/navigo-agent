"""Reply-language rules: manual /lang > just written > last written (persisted) > Telegram code."""

import fakeredis
import pytest

from app.agent.prefs import PrefsStore, RedisPrefsStore, resolve_language
from app.bot.texts import T


def test_first_contact_uses_telegram_code():
    p = PrefsStore()
    assert resolve_language(p, 1, "en") == "en"
    assert resolve_language(p, 2, "ar") == "ar"
    assert resolve_language(p, 3, None) == "ar"


def test_written_arabic_beats_english_telegram_even_after_restart():
    server = fakeredis.FakeServer()
    before = RedisPrefsStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    assert resolve_language(before, 1, "en", "احجزلي ميعاد") == "ar"
    # bot restarts: new process, same Redis
    after = RedisPrefsStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    assert resolve_language(after, 1, "en", "/cancel") == "ar"  # command, no text to detect
    assert resolve_language(after, 1, "en") == "ar"  # button press


def test_follows_latest_written_language():
    p = PrefsStore()
    resolve_language(p, 1, "en", "احجز")
    assert resolve_language(p, 1, "en", "book a dental slot") == "en"
    assert resolve_language(p, 1, "ar") == "en"
    assert resolve_language(p, 1, "ar", "👍") == "en"  # neutral text keeps the last language


def test_manual_choice_wins_until_auto():
    p = PrefsStore()
    p.set_lang(1, "en", "manual")
    assert resolve_language(p, 1, "ar", "احجزلي ميعاد") == "en"
    assert p.get(1).lang_source == "manual"
    p.set_lang(1, None, None)  # /lang auto
    assert resolve_language(p, 1, "en", "احجزلي ميعاد") == "ar"


@pytest.fixture
def coord():
    from app.adapters.registry import AdapterRegistry
    from app.adapters.session_store import SessionStore
    from app.agent.conversation import ConversationStore
    from app.agent.graph import GraphDeps
    from app.agent.requests import BookingLedger, RequestStore
    from app.agent.runner import BookingRunner
    from app.bot.booking import BookingCoordinator
    from tests.test_booking_flow import FakeNotifier

    reg = AdapterRegistry(SessionStore("unused"))
    return BookingCoordinator(
        BookingRunner(GraphDeps(reg, BookingLedger())), reg, RequestStore(),
        ConversationStore(), FakeNotifier(),
    )  # fmt: skip


class Msg:
    def __init__(self, text, code="en"):
        class U:
            id = 5
            language_code = code
            full_name = "X"

        class C:
            id = 5

        self.text, self.from_user, self.chat, self.message_id = text, U(), C(), 1
        self.answers: list[str] = []

    async def answer(self, text, **kw):
        self.answers.append(text)


class _Flow:
    """Minimal flight/restaurant stub: only the reset_flow hook /cancel calls."""

    def reset_flow(self, uid):
        pass


async def test_cancel_after_writing_arabic_replies_in_arabic(coord):
    from app.bot import handlers

    resolve_language(coord.prefs, 5, "en", "عايز احجز")  # user wrote Arabic earlier
    m = Msg("/cancel", code="en")
    await handlers.cmd_cancel(m, coord, _Flow(), _Flow())
    assert m.answers == [T["ar"]["nothing_to_cancel"]]


async def test_start_sends_only_welcome_and_clears_flows(coord):
    from app.bot import handlers

    calls = {"flight": 0, "rest": 0}

    class Flow:
        def __init__(self, key):
            self.key = key

        def reset_flow(self, uid):
            calls[self.key] += 1

    coord.notifier.sent.clear()
    m = Msg("/start", code="ar")
    await handlers.cmd_start(m, coord, Flow("flight"), Flow("rest"))
    # both in-progress flows are cleared, and EXACTLY one message (the welcome) is sent
    assert calls == {"flight": 1, "rest": 1}
    assert len(coord.notifier.sent) == 1
    assert coord.notifier.sent[0]["text"] == T["ar"]["welcome"]
    assert coord.notifier.sent[0]["buttons"]  # the inline menu


async def test_lang_command(coord):
    from app.bot import handlers

    m = Msg("/lang en", code="ar")
    await handlers.cmd_lang(m, coord)
    assert m.answers == [T["en"]["lang_set"]]
    m2 = Msg("/help", code="ar")
    await handlers.cmd_help(m2, coord)
    assert m2.answers[0].startswith("Hi! I'm NaviGo")
    m3 = Msg("/lang auto", code="ar")
    await handlers.cmd_lang(m3, coord)
    assert coord.prefs.get(5).lang_source is None


async def test_dialogue_respects_forced_language():
    from app.agent.conversation import ConversationContext
    from app.bot.dialogue import respond

    class Down:
        async def generate_json(self, *a):
            from app.agent.llm import LLMError

            raise LLMError("x")

    r = await respond(ConversationContext(), "مرحبا", Down(), force_lang="en")
    assert r == [T["en"]["unknown"]]
