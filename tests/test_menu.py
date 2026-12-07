"""/start welcome menu: the inline keyboard and the button -> flow routing (route_menu).

route_menu is pure (no aiogram types), so we test it directly with fakes. Typing still works as a
shortcut for every one of these (covered by test_dialogue); here we only check the menu wiring.
"""

from app.bot.handlers import route_menu, welcome_keyboard
from app.bot.texts import t


class FakeNotifier:
    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []

    async def send(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text, buttons))
        return len(self.sent)


class FakeFlight:
    def __init__(self):
        self.started: list[tuple] = []

    async def start(self, uid, chat_id, lang, text):
        self.started.append((uid, chat_id, lang, text))


class FakeRestaurants:
    def __init__(self):
        self.prompted = 0

    async def show_prompt(self, chat_id, lang):
        self.prompted += 1


class FakeRawdah:
    def __init__(self):
        self.info = 0

    async def show_info(self, chat_id, lang):
        self.info += 1


class _Prefs:
    def get(self, uid):
        class P:
            adapter_mode = None

        return P()


class FakeCoordinator:
    def __init__(self, notifier):
        self.notifier = notifier
        self.prefs = _Prefs()

    def status_text(self, uid, lang):
        return "STATUS: nothing active"


def _deps():
    n = FakeNotifier()
    return n, FakeCoordinator(n), FakeFlight(), FakeRestaurants(), FakeRawdah()


async def _run(action, coord, flight, restaurants, rawdah):
    await route_menu(
        action, 7, 70, "ar",
        coordinator=coord, flight=flight, restaurants=restaurants, rawdah=rawdah,
    )  # fmt: skip


def _callbacks(buttons):
    return [d for row in (buttons or []) for (_, d) in row]


# ----------------------------------------------------------------- keyboard
def test_welcome_keyboard_has_all_services():
    kb = welcome_keyboard("ar")
    cbs = _callbacks(kb)
    assert cbs == [
        "menu:flight", "menu:restaurants", "menu:rawdah", "menu:mock",
        "menu:requests", "menu:settings", "menu:help",
    ]  # fmt: skip
    labels = [lbl for row in kb for (lbl, _) in row]
    assert t("ar", "btn_menu_flight") in labels and t("ar", "btn_menu_mock") in labels


# ----------------------------------------------------------------- routing
async def test_menu_flight_starts_flight():
    n, coord, flight, rst, rwd = _deps()
    await _run("flight", coord, flight, rst, rwd)
    assert flight.started == [(7, 70, "ar", "")]  # starts the flow with no pre-typed query


async def test_menu_restaurants_shows_prompt():
    n, coord, flight, rst, rwd = _deps()
    await _run("restaurants", coord, flight, rst, rwd)
    assert rst.prompted == 1


async def test_menu_rawdah_shows_info():
    n, coord, flight, rst, rwd = _deps()
    await _run("rawdah", coord, flight, rst, rwd)
    assert rwd.info == 1


async def test_menu_mock_is_labelled_demo():
    n, coord, flight, rst, rwd = _deps()
    await _run("mock", coord, flight, rst, rwd)
    assert n.sent[-1][1] == t("ar", "menu_mock")
    assert "تجريبي" in n.sent[-1][1]  # mock appointments clearly marked as a demo


async def test_menu_requests_shows_status():
    n, coord, flight, rst, rwd = _deps()
    await _run("requests", coord, flight, rst, rwd)
    assert n.sent[-1][1] == "STATUS: nothing active"


async def test_menu_settings_offers_lang_and_mode():
    n, coord, flight, rst, rwd = _deps()
    await _run("settings", coord, flight, rst, rwd)
    assert _callbacks(n.sent[-1][2]) == ["menu:lang", "menu:mode"]


async def test_menu_lang_shows_language_options():
    n, coord, flight, rst, rwd = _deps()
    await _run("lang", coord, flight, rst, rwd)
    assert "lang:ar" in _callbacks(n.sent[-1][2])


async def test_menu_mode_shows_mode_options():
    n, coord, flight, rst, rwd = _deps()
    await _run("mode", coord, flight, rst, rwd)
    assert "mode:playwright" in _callbacks(n.sent[-1][2])


async def test_menu_help_shows_help():
    n, coord, flight, rst, rwd = _deps()
    await _run("help", coord, flight, rst, rwd)
    assert n.sent[-1][1].startswith(t("ar", "help", services="").split("\n")[0])
