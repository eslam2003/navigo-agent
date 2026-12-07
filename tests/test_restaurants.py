"""Restaurant discovery (OpenStreetMap — Overpass + Nominatim). Offline with a mocked httpx
transport, plus one opt-in live test (RUN_PLACES_LIVE=1). Keyless provider — no API key needed.
Discovery only — no booking is ever exercised.
"""

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.adapters.osm_adapter import (
    OsmAdapter,
    OsmError,
    OsmGeocodeError,
    OsmQuery,
    OsmRateLimited,
    OsmUnreachable,
    Restaurant,
    parse_restaurants,
)
from app.agent.reminders import ReminderStore
from app.bot.restaurants import (
    RestaurantAssistant,
    _cuisine,
    _extract_area,
    is_restaurant,
)
from app.bot.texts import t


# ----------------------------------------------------------------- parsing
def test_parse_restaurants_node_and_way():
    data = {
        "elements": [
            {
                "type": "node",
                "id": 1,
                "lat": 25.1,
                "lon": 55.2,
                "tags": {
                    "name": "Trattoria",
                    "cuisine": "italian;pizza",
                    "opening_hours": "Mo-Su 12:00-23:00",
                    "addr:street": "Marina Walk",
                    "addr:housenumber": "5",
                    "addr:city": "Dubai",
                    "website": "https://trattoria.example",
                },
            },
            {  # a way carries its point under "center"
                "type": "way",
                "id": 2,
                "center": {"lat": 30.0, "lon": 31.2},
                "tags": {"name": "Koshary House", "cuisine": "egyptian"},
            },
            {"type": "node", "id": 3, "lat": 1.0, "lon": 2.0, "tags": {"amenity": "restaurant"}},
        ]  # no name -> skipped
    }
    out = parse_restaurants(data)
    assert len(out) == 2
    r = out[0]
    assert r.name == "Trattoria" and r.cuisine == "italian, pizza"
    assert r.hours == "Mo-Su 12:00-23:00"
    assert "Marina Walk 5" in r.address and "Dubai" in r.address
    assert "google.com/maps/search" in r.maps_url and "25.1" in r.maps_url
    assert r.website == "https://trattoria.example"
    assert out[1].name == "Koshary House" and out[1].cuisine == "egyptian"


def test_parse_restaurants_empty():
    assert parse_restaurants({}) == []
    assert parse_restaurants({"elements": []}) == []


# ----------------------------------------------------------------- adapter (offline)
_OFFICIAL = "https://overpass-api.de/api/interpreter"  # pin, independent of .env OSM_OVERPASS_URL


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _overpass_elements():
    return {"elements": [{"type": "node", "id": 1, "lat": 25.1, "lon": 55.2,
                          "tags": {"name": "A", "cuisine": "italian"}}]}  # fmt: skip


async def test_adapter_geocodes_then_searches_overpass():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if "nominatim" in request.url.host:
            seen["geo_q"] = request.url.params.get("q")
            seen["ua"] = request.headers.get("User-Agent")
            return httpx.Response(200, json=[{"lat": "25.2", "lon": "55.3"}])
        seen["overpass_host"] = request.url.host
        seen["ql"] = request.content.decode()
        return httpx.Response(200, json=_overpass_elements())

    # Pin the endpoint so the assertion is independent of any OSM_OVERPASS_URL override in .env.
    adapter = OsmAdapter(overpass_url=_OFFICIAL, client=_client(handler))
    out = await adapter.search(OsmQuery(area="Dubai", cuisine="italian"))
    await adapter.close()
    assert seen["geo_q"] == "Dubai"
    assert seen["ua"] and "NaviGo" in seen["ua"]  # descriptive UA (Nominatim policy)
    assert seen["overpass_host"] == "overpass-api.de"
    assert "amenity" in seen["ql"] and "cuisine" in seen["ql"]
    assert len(out) == 1 and out[0].name == "A"


async def test_adapter_uses_coordinates_without_geocoding():
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(200, json=_overpass_elements())

    adapter = OsmAdapter(overpass_url=_OFFICIAL, client=_client(handler))
    out = await adapter.search(OsmQuery(latitude=25.1, longitude=55.2))
    await adapter.close()
    assert hosts == ["overpass-api.de"]  # no Nominatim call
    assert len(out) == 1


async def test_adapter_geocode_miss_raises():
    adapter = OsmAdapter(client=_client(lambda r: httpx.Response(200, json=[])))
    with pytest.raises(OsmGeocodeError):
        await adapter.search(OsmQuery(area="Nowhereville XYZ"))
    await adapter.close()


async def test_adapter_rate_limited_and_http_errors():
    a1 = OsmAdapter(client=_client(lambda r: httpx.Response(429)))
    with pytest.raises(OsmRateLimited):
        await a1.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a1.close()
    a2 = OsmAdapter(client=_client(lambda r: httpx.Response(500)))
    with pytest.raises(OsmError):
        await a2.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a2.close()


async def test_adapter_timeout_maps_to_busy():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    a = OsmAdapter(client=_client(handler))
    with pytest.raises(OsmRateLimited):  # timeout -> "busy", not a hard error
        await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()


@pytest.mark.parametrize("status", [429, 502, 503, 504])
async def test_adapter_capacity_statuses_map_to_busy(status):
    # The real root cause: the public Overpass server returns 502 "at capacity" under load.
    a = OsmAdapter(client=_client(lambda r: httpx.Response(status)))
    with pytest.raises(OsmRateLimited):
        await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()


async def test_adapter_connect_error_maps_to_unreachable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    a = OsmAdapter(client=_client(handler))
    with pytest.raises(OsmUnreachable):
        await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()


# ----------------------------------------------------------------- NL helpers
def test_is_restaurant():
    assert is_restaurant("مطاعم إيطالي في دبي")
    assert is_restaurant("مطاعم قريبة مني سي فود")
    assert is_restaurant("best restaurants in Cairo")
    assert not is_restaurant("احجزلي ميعاد تجديد جواز")
    assert not is_restaurant("رحلة من القاهرة لجدة")


def test_cuisine():
    assert _cuisine("مطاعم إيطالي") == "italian"
    assert _cuisine("مطاعم سي فود") == "seafood"
    assert _cuisine("italian restaurants") == "italian"
    assert _cuisine("مطاعم في دبي") is None


def test_extract_area():
    assert _extract_area("مطاعم إيطالي في دبي") == "دبي"
    assert _extract_area("مطاعم في القاهرة") == "القاهرة"
    assert _extract_area("italian restaurants in Dubai") == "Dubai"


# ----------------------------------------------------------------- assistant
class FakeNotifier:
    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []
        self.actions: list[tuple[int, str]] = []

    async def send(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text, buttons))
        return len(self.sent)

    async def chat_action(self, chat_id, action="typing"):
        self.actions.append((chat_id, action))

    async def send_photo(self, chat_id, photo, caption):
        return 0

    async def delete(self, chat_id, message_id):
        return True

    @property
    def texts(self):
        return [s[1] for s in self.sent]


def _clock():
    return datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("Africa/Cairo")).timestamp()


_REST = Restaurant(
    id="node/1", name="Trattoria Napoli", cuisine="italian, pizza",
    address="Marina, Dubai", hours="Mo-Su 12:00-23:00",
    maps_url="https://www.google.com/maps/search/?api=1&query=25.1%2C55.2",
)  # fmt: skip


def _buttons(sent_row):
    return [d for row in (sent_row[2] or []) for (_, d) in row]


async def test_search_shows_results_with_remind_buttons():
    n = FakeNotifier()
    captured = {}

    async def searcher(q):
        captured["q"] = q
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم إيطالي في دبي")
    assert captured["q"].area == "دبي" and captured["q"].cuisine == "italian"
    joined = "\n".join(n.texts)
    assert "Trattoria Napoli" in joined and "italian, pizza" in joined
    assert t("ar", "rest_attribution") in joined
    assert any(d.startswith("rst:rem:") for d in _buttons(n.sent[-1]))
    assert n.actions  # the typing indicator was kept alive during the search


async def test_busy_message_on_rate_limit():
    n = FakeNotifier()

    async def busy(q):
        raise OsmRateLimited("busy")

    fa = RestaurantAssistant(ReminderStore(), n, busy, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    assert t("ar", "rest_busy") in n.texts


async def test_unreachable_message_distinct_from_generic():
    n = FakeNotifier()

    async def down(q):
        raise OsmUnreachable("no route")

    fa = RestaurantAssistant(ReminderStore(), n, down, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    assert n.texts[-1] == t("ar", "rest_unreachable")
    assert t("ar", "rest_error") not in n.texts  # never the vague one


async def test_near_me_asks_for_location_then_searches():
    n = FakeNotifier()
    captured = {}

    async def searcher(q):
        captured["q"] = q
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم سي فود قريبة مني")
    assert n.texts[-1] == t("ar", "rest_need_location")
    assert fa.is_active(1)
    await fa.handle_location(1, 10, "ar", 25.1, 55.2)
    q = captured["q"]
    assert q.latitude == 25.1 and q.longitude == 55.2 and q.cuisine == "seafood"
    assert not fa.is_active(1)


async def test_city_only_text_searches_by_area():
    n = FakeNotifier()
    captured = {}

    async def searcher(q):
        captured["q"] = q
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في القاهرة")
    assert captured["q"].area == "القاهرة" and captured["q"].cuisine is None


async def test_remind_button_creates_restaurant_reminder():
    n = FakeNotifier()
    store = ReminderStore()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(store, n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم إيطالي في دبي")
    rem_btn = next(d for d in _buttons(n.sent[-1]) if d.startswith("rst:rem:"))
    await fa.handle_callback(1, 10, "ar", rem_btn)
    assert fa.is_active(1)  # now awaiting a time
    await fa.handle_text(1, 10, "ar", "بكرة الساعة ٨ بالليل")
    reminders = store.list_active(1, topic="restaurant")
    assert len(reminders) == 1
    r = reminders[0]
    assert r.topic == "restaurant" and r.kind == "once"
    assert "Trattoria Napoli" in r.note and "maps" in r.note
    # does not count against the Rawdah topic
    assert store.count_active(1, topic="rawdah") == 0


async def test_stale_results_button_rejected():
    n = FakeNotifier()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    old = next(d for d in _buttons(n.sent[-1]) if d.startswith("rst:rem:"))
    await fa.handle_text(1, 10, "ar", "مطاعم في القاهرة")  # new search bumps the generation
    await fa.handle_callback(1, 10, "ar", old)
    assert n.texts[-1] == t("ar", "rest_expired")


async def test_no_results_and_geocode_fail_messages():
    n = FakeNotifier()

    async def empty(q):
        return []

    fa = RestaurantAssistant(ReminderStore(), n, empty, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في مكان مفيش فيه حاجة")
    assert n.texts[-1] == t("ar", "rest_no_results")

    async def miss(q):
        raise OsmGeocodeError("no match")

    fa2 = RestaurantAssistant(ReminderStore(), n, miss, clock=_clock)
    await fa2.handle_text(1, 10, "ar", "مطاعم في بلد مش موجودة")
    assert t("ar", "rest_geocode_fail") in n.texts


async def test_deliver_restaurant_reminder():
    n = FakeNotifier()
    fa = RestaurantAssistant(ReminderStore(), n, clock=_clock)
    await fa.deliver(
        {"chat_id": 10, "lang": "ar", "note": "Trattoria\nhttps://www.google.com/maps/..."}
    )
    assert "Trattoria" in n.texts[-1]


# ----------------------------------------------------------------- live (opt-in)
@pytest.mark.live
@pytest.mark.skipif(
    not os.getenv("RUN_PLACES_LIVE"),
    reason="set RUN_LIVE=1 and RUN_PLACES_LIVE=1 to run (no key needed)",
)
async def test_live_search():
    adapter = OsmAdapter()
    try:
        assert await adapter.check_session() is True
        out = await adapter.search(OsmQuery(area="Dubai", cuisine="italian"))
        assert isinstance(out, list)
        if out:
            assert isinstance(out[0], Restaurant) and out[0].name
    finally:
        await adapter.close()
