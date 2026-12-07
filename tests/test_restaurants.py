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
    _area_candidates,
    _cuisine,
    _extract_area,
    _is_results_question,
    _looks_like_search,
    _referenced_index,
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


_FALLBACK = "https://mirror.example/api/interpreter"


async def test_adapter_fails_over_to_fallback_when_primary_busy():
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "overpass-api.de":  # primary at capacity
            return httpx.Response(502)
        return httpx.Response(200, json=_overpass_elements())  # fallback answers

    a = OsmAdapter(
        overpass_url=_OFFICIAL,
        overpass_fallback_url=_FALLBACK,
        overpass_mirrors="",
        client=_client(handler),
    )
    out = await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()
    assert hosts == ["overpass-api.de", "mirror.example"]  # tried primary, then fell over
    assert len(out) == 1 and out[0].name == "A"


async def test_adapter_fails_over_on_timeout():
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "overpass-api.de":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json=_overpass_elements())

    a = OsmAdapter(
        overpass_url=_OFFICIAL,
        overpass_fallback_url=_FALLBACK,
        overpass_mirrors="",
        client=_client(handler),
    )
    out = await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()
    assert hosts == ["overpass-api.de", "mirror.example"]
    assert len(out) == 1


async def test_adapter_both_instances_busy_raises_busy():
    a = OsmAdapter(
        overpass_url=_OFFICIAL,
        overpass_fallback_url=_FALLBACK,
        overpass_mirrors="",
        client=_client(lambda r: httpx.Response(503)),
    )
    with pytest.raises(OsmRateLimited):  # both busy -> still "busy", not the vague error
        await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()


async def test_adapter_retries_rounds_then_succeeds(monkeypatch):
    # Every endpoint is busy on the first pass, then one recovers: a retry round should find it.
    monkeypatch.setattr("app.adapters.osm_adapter.asyncio.sleep", _no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:  # first round (both endpoints) busy
            return httpx.Response(504)
        return httpx.Response(200, json=_overpass_elements())  # second round recovers

    a = OsmAdapter(
        overpass_url=_OFFICIAL,
        overpass_fallback_url=_FALLBACK,
        overpass_mirrors="",
        client=_client(handler),
    )
    out = await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()
    assert calls["n"] == 3 and len(out) == 1  # 2 busy + 1 success on the retry round


async def _no_sleep(*_a, **_k):
    return None


async def test_adapter_rotates_starting_endpoint():
    # Successive calls start at a different endpoint, so load is spread across mirrors.
    first_hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        first_hosts.append(request.url.host)
        return httpx.Response(200, json=_overpass_elements())

    a = OsmAdapter(
        overpass_url=_OFFICIAL,
        overpass_fallback_url=_FALLBACK,
        overpass_mirrors="",
        client=_client(handler),
    )
    await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()
    assert first_hosts == ["overpass-api.de", "mirror.example"]  # rotated to the 2nd on call #2


async def test_adapter_does_not_fail_over_on_real_4xx():
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(400)  # a real client error: identical everywhere, no point retrying

    a = OsmAdapter(overpass_url=_OFFICIAL, overpass_fallback_url=_FALLBACK, client=_client(handler))
    with pytest.raises(OsmError):
        await a.search(OsmQuery(latitude=1.0, longitude=2.0))
    await a.close()
    assert hosts == ["overpass-api.de"]  # did not touch the fallback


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


def test_area_candidates_strips_landmark_and_falls_back_to_city():
    # A detailed Egyptian area: try it as-is, then without the landmark, then the big city.
    cands = _area_candidates("زهراء المعادي بجوار كارفور المعادي")
    assert cands[0] == "زهراء المعادي بجوار كارفور المعادي"
    assert "زهراء المعادي" in cands
    assert cands[-1] == "القاهرة"  # last-resort city fallback


def test_area_candidates_adds_city_for_known_neighborhood():
    assert _area_candidates("التجمع الخامس")[-1] == "القاهرة"
    assert _area_candidates("سموحة")[-1] == "الإسكندرية"


def test_area_candidates_plain_city_is_single():
    assert _area_candidates("دبي") == ["دبي"]  # unknown-to-hints city: no extra candidates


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


async def test_restaurant_reminder_is_listed_in_myrawdah():
    # Bug: a set restaurant reminder vanished — /myrawdah only listed Rawdah reminders.
    from app.bot.rawdah import RawdahAssistant

    n = FakeNotifier()
    store = ReminderStore()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(store, n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم إيطالي في دبي")
    rem_btn = next(d for d in _buttons(n.sent[-1]) if d.startswith("rst:rem:"))
    await fa.handle_callback(1, 10, "ar", rem_btn)
    await fa.handle_text(1, 10, "ar", "بكرة الساعة ٨ بالليل")

    rn = FakeNotifier()
    rawdah = RawdahAssistant(store, rn, clock=_clock)
    await rawdah.list_reminders(1, 10, "ar")  # this is what /myrawdah calls
    listed = rn.texts[-1]
    assert "Trattoria Napoli" in listed  # the reminder is visible, never vanishes
    assert "🍽️" in listed  # labeled as a restaurant booking
    # and it is cancelable from that list
    assert any(d.startswith("rem:cancel:") for d in _buttons(rn.sent[-1]))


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


async def test_geocode_fallback_retries_simpler_area():
    n = FakeNotifier()
    tried = []

    async def searcher(q):
        tried.append(q.area)
        if q.area != "القاهرة":  # the detailed area can't be geocoded...
            raise OsmGeocodeError("no match")
        return [_REST]  # ...but the big-city fallback resolves

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في التجمع الخامس")
    assert tried == ["التجمع الخامس", "القاهرة"]  # progressively simplified
    assert "Trattoria Napoli" in "\n".join(n.texts)  # results shown from the fallback


async def test_failed_search_is_not_sticky():
    # A failed search releases the flow: a later unrelated message is NOT swallowed/geocoded.
    n = FakeNotifier()

    async def searcher(q):
        raise OsmGeocodeError("no match")

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في مكان غريب جدا")
    assert t("ar", "rest_geocode_fail") in n.texts
    assert not fa.is_active(1)  # flow released, not sticky
    assert not fa.owns_text(1, "التجمع الخامس")  # a bare follow-up is no longer captured
    assert not fa.owns_text(1, "تمام شكرا")  # an acknowledgement is never captured


async def test_reset_flow_clears_in_progress_state():
    n = FakeNotifier()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم قريبة مني")  # awaiting a location
    assert fa.is_active(1)
    fa.reset_flow(1)
    assert not fa.is_active(1) and not fa.owns_text(1, "القاهرة")


async def test_new_cuisine_reparsed_while_awaiting_area():
    n = FakeNotifier()
    captured = {}

    async def searcher(q):
        captured["q"] = q
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم قريبة مني")  # asks for a location
    assert fa.is_active(1)
    # A fresh request with a cuisine is re-parsed, not treated as a raw area.
    await fa.handle_text(1, 10, "ar", "مطاعم سي فود في الاسكندرية")
    assert captured["q"].cuisine == "seafood"
    assert "اسكندرية" in captured["q"].area or "سكندرية" in captured["q"].area


async def test_busy_search_is_not_sticky():
    n = FakeNotifier()

    async def busy(q):
        raise OsmRateLimited("busy")

    fa = RestaurantAssistant(ReminderStore(), n, busy, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    assert t("ar", "rest_busy") in n.texts
    assert not fa.is_active(1)  # a busy server does NOT trap the user in restaurant mode
    assert not fa.owns_text(1, "تمام شكرا")  # so an unrelated ack is never swallowed


async def test_cancel_and_ack_exit_awaiting_location():
    n = FakeNotifier()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    # "near me" is a genuine awaiting-location state (we asked a direct question).
    await fa.handle_text(1, 10, "ar", "مطاعم قريبة مني")
    assert fa.is_active(1)
    await fa.handle_text(1, 10, "ar", "تمام شكرا")  # thanks/ack, NOT a city -> exit, not a search
    assert n.texts[-1] == t("ar", "rest_cancelled")
    assert not fa.is_active(1)


def test_is_results_question():
    assert _is_results_question("مفيش منيو المطعم الأول؟")
    assert _is_results_question("لا منيو الاكل")
    assert _is_results_question("انهي أرخص؟")
    assert _is_results_question("المطعم التاني فاتح دلوقتي؟")
    assert _is_results_question("what's on the menu?")
    # a genuine new search is NOT a results-question
    assert not _is_results_question("مطاعم في جدة")
    assert not _is_results_question("مطاعم فاتحة في دبي")  # "open restaurants in Dubai" = search


def test_referenced_index():
    assert _referenced_index("المطعم الأول", 3) == 0
    assert _referenced_index("التاني من فضلك", 3) == 1
    assert _referenced_index("رقم ٣", 3) == 2
    assert _referenced_index("number 2", 3) == 1
    assert _referenced_index("رقم 9", 3) is None  # out of range
    assert _referenced_index("منيو الاكل", 3) is None  # no reference


async def test_menu_question_is_answered_not_searched():
    n = FakeNotifier()
    calls = []

    async def searcher(q):
        calls.append(q)
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم إيطالي في دبي")  # one real search -> results shown
    assert len(calls) == 1
    # Now ask about the menu of the first one: honest answer, NO new search.
    await fa.handle_text(1, 10, "ar", "مفيش منيو المطعم الأول؟")
    assert len(calls) == 1  # searcher was NOT called again
    assert t("ar", "rest_q_menu") in n.texts
    # the referenced restaurant is re-shared with its map link + a remind button
    assert "Trattoria Napoli" in n.texts[-1]
    assert any(d.startswith("rst:rem:") for d in _buttons(n.sent[-1]))


async def test_bare_menu_text_not_treated_as_place():
    n = FakeNotifier()
    calls = []

    async def searcher(q):
        calls.append(q)
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    assert len(calls) == 1
    await fa.handle_text(1, 10, "ar", "لا منيو الاكل")  # the exact message from the bug report
    assert len(calls) == 1  # not geocoded as "منيو الاكل"
    assert t("ar", "rest_q_menu") in n.texts


async def test_hours_question_about_shown_result():
    n = FakeNotifier()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    await fa.handle_text(1, 10, "ar", "المطعم الأول فاتح دلوقتي؟")
    assert t("ar", "rest_q_hours") in n.texts


async def test_new_search_still_works_after_results():
    n = FakeNotifier()
    areas = []

    async def searcher(q):
        areas.append(q.area)
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")
    await fa.handle_text(1, 10, "ar", "مطاعم في جدة")  # a real new search, not a results-question
    assert areas == ["دبي", "جدة"]


def test_looks_like_search():
    assert _looks_like_search("مطاعم بروست في القاهرة المعادي")
    assert _looks_like_search("مطاعم فراخ في التجمع التاني")  # "التاني" is part of the area name
    assert _looks_like_search("مطاعم في جدة")
    assert _looks_like_search("فراخ في مدينة نصر")  # cuisine + location, no "مطاعم" word
    assert not _looks_like_search("مفيش منيو المطعم الأول؟")
    assert not _looks_like_search("أرخص واحد؟")
    assert not _looks_like_search("لا منيو الاكل")


def test_broast_chicken_are_cuisines():
    assert _cuisine("مطاعم بروست في المعادي") == "chicken"
    assert _cuisine("مطاعم فراخ") == "chicken"
    assert _extract_area("مطاعم بروست في القاهرة المعادي") == "القاهرة المعادي"  # cuisine stripped


async def test_new_cuisine_city_search_never_returns_old_city():
    # The bug: "مطاعم بروست في القاهرة المعادي" re-showed the OLD Dubai results.
    n = FakeNotifier()
    seen = []
    dubai = Restaurant(id="n/1", name="Dubai Place", cuisine="italian", address="Dubai",
                       hours="", maps_url="https://maps/d")  # fmt: skip
    cairo = Restaurant(id="n/2", name="Cairo Chicken", cuisine="chicken", address="Cairo",
                       hours="", maps_url="https://maps/c")  # fmt: skip

    async def searcher(q):
        seen.append((q.area, q.cuisine))
        return [dubai] if "دبي" in q.area else [cairo]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم إيطالي في دبي")
    assert "Dubai Place" in n.texts[-1]
    n.sent.clear()
    await fa.handle_text(1, 10, "ar", "مطاعم بروست في القاهرة المعادي")
    joined = "\n".join(n.texts)
    assert "Cairo Chicken" in joined and "Dubai Place" not in joined  # NEW place, not old results
    assert seen[-1][1] == "chicken" and "بروست" not in seen[-1][0]  # بروست recognized + stripped


async def test_cuisine_filter_fallback_shows_all_in_area():
    # "بروست"/"فراخ" might not be an OSM tag: if the filter is empty, show all in the SAME area.
    n = FakeNotifier()
    seen = []

    async def searcher(q):
        seen.append(q.cuisine)
        return [] if q.cuisine is not None else [_REST]  # cuisine matches nothing; unfiltered does

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم بروست في التجمع الخامس")
    assert None in seen  # retried without the cuisine filter
    assert t("ar", "rest_cuisine_unavailable") in n.texts
    assert "Trattoria Napoli" in "\n".join(n.texts)


async def test_owns_text_catches_menu_without_restaurant_word():
    n = FakeNotifier()

    async def searcher(q):
        return [_REST]

    fa = RestaurantAssistant(ReminderStore(), n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "مطاعم في دبي")  # live results exist
    assert fa.owns_text(1, "لا منيو الاكل")  # routed to us the first time, not to the LLM
    assert not fa.owns_text(1, "عايز احجز طيران")  # unrelated text is not stolen
    await fa.handle_text(1, 10, "ar", "لا منيو الاكل")
    assert t("ar", "rest_q_menu") in n.texts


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
