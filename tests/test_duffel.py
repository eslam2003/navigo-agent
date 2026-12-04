"""Duffel flight search (Stage 3: search + display only). Offline with a mocked httpx transport,
plus one opt-in live test (RUN_DUFFEL_LIVE=1) against Duffel TEST mode. No booking is exercised.
"""

import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.adapters.base import AdapterError, SlotInfo
from app.adapters.duffel_adapter import (
    DuffelAdapter,
    DuffelError,
    DuffelNotConfigured,
    DuffelOffer,
    FlightQuery,
    parse_offers,
)
from app.bot.flight import (
    FlightAssistant,
    _scan_places,
    is_flight,
    parse_pax,
    resolve_place,
)
from app.bot.texts import t

TOKEN = "duffel_test_abc123"  # gitleaks:allow  (fabricated test token, not a real secret)


# ----------------------------------------------------------------- FlightQuery
def test_flight_query_normalizes_and_validates():
    q = FlightQuery("cai", "jed", date(2026, 12, 10), 2)
    assert q.origin == "CAI" and q.destination == "JED" and q.passengers == 2
    assert q.body()["data"]["slices"][0]["departure_date"] == "2026-12-10"
    assert len(q.body()["data"]["passengers"]) == 2


@pytest.mark.parametrize(
    "o,d,p",
    [
        ("CA", "JED", 1),
        ("CAI", "JEDD", 1),
        ("CAI", "CAI", 1),
        ("CAI", "JED", 0),
        ("CAI", "JED", 10),
    ],
)
def test_flight_query_rejects_bad_input(o, d, p):
    with pytest.raises(ValueError):
        FlightQuery(o, d, date(2026, 12, 10), p)


# ----------------------------------------------------------------- offer parsing
def _seg(o, d, dep, arr):
    return {
        "origin": {"iata_code": o},
        "destination": {"iata_code": d},
        "departing_at": dep,
        "arriving_at": arr,
        "marketing_carrier": {"name": "Duffel Airways"},
    }


def _offer(oid, amount, segs, dur="PT2H30M"):
    return {
        "id": oid,
        "total_amount": amount,
        "total_currency": "GBP",
        "owner": {"name": "Duffel Airways", "iata_code": "ZZ"},
        "slices": [
            {
                "duration": dur,
                "origin": {"iata_code": segs[0]["origin"]["iata_code"]},
                "destination": {"iata_code": segs[-1]["destination"]["iata_code"]},
                "segments": segs,
            }
        ],
    }


def _response(offers):
    return {"data": {"offers": offers}}


def test_parse_offers_sorts_cheapest_first_and_counts_stops():
    direct = _offer(
        "off_1", "200.00", [_seg("CAI", "JED", "2026-12-10T08:00:00", "2026-12-10T10:30:00")]
    )
    onestop = _offer(
        "off_2",
        "150.50",
        [
            _seg("CAI", "RUH", "2026-12-10T06:00:00", "2026-12-10T07:30:00"),
            _seg("RUH", "JED", "2026-12-10T08:30:00", "2026-12-10T09:30:00"),
        ],
    )
    offers = parse_offers(_response([direct, onestop]), passengers=2)
    assert [o.id for o in offers] == ["off_2", "off_1"]  # cheapest first
    assert offers[0].stops == 1 and offers[1].stops == 0
    assert offers[1].duration_minutes == 150
    assert offers[0].departure == datetime(2026, 12, 10, 6, 0)
    assert offers[0].total_currency == "GBP" and offers[0].passengers == 2


def test_parse_offers_skips_malformed():
    assert parse_offers({"data": {"offers": [{"id": "x", "slices": []}]}}) == []
    assert parse_offers({}) == []


# ----------------------------------------------------------------- adapter (offline)
def _client(handler):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.duffel.com"
    )


async def test_adapter_search_offline_sends_auth_and_version():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["version"] = request.headers.get("Duffel-Version")
        seen["path"] = request.url.path
        offer = _offer(
            "off_1", "1234.00", [_seg("CAI", "JED", "2026-12-10T08:00:00", "2026-12-10T10:30:00")]
        )
        return httpx.Response(200, json=_response([offer]))

    client = _client(handler)
    adapter = DuffelAdapter(token=TOKEN, client=client)
    offers = await adapter.search(FlightQuery("CAI", "JED", date(2026, 12, 10), 1))
    await client.aclose()
    assert seen["auth"] == f"Bearer {TOKEN}"
    assert seen["version"] == "v2"
    assert seen["path"] == "/air/offer_requests"
    assert len(offers) == 1 and offers[0].total_amount == "1234.00"


async def test_adapter_list_slots_maps_to_slotinfo():
    def handler(request):
        offer = _offer(
            "off_9", "99.00", [_seg("CAI", "JED", "2026-12-10T08:00:00", "2026-12-10T10:30:00")]
        )
        return httpx.Response(200, json=_response([offer]))

    client = _client(handler)
    adapter = DuffelAdapter(
        FlightQuery("CAI", "JED", date(2026, 12, 10), 1), client=client, token=TOKEN
    )
    slots = await adapter.list_slots("flight")
    await client.aclose()
    assert slots and isinstance(slots[0], SlotInfo) and slots[0].id == "off_9"
    assert slots[0].service == "flight"


async def test_adapter_check_session():
    def ok(request):
        return httpx.Response(200, json={"data": []})

    def bad(request):
        return httpx.Response(401, json={"errors": []})

    c1 = _client(ok)
    assert await DuffelAdapter(token=TOKEN, client=c1).check_session() is True
    await c1.aclose()
    c2 = _client(bad)
    assert await DuffelAdapter(token=TOKEN, client=c2).check_session() is False
    await c2.aclose()


@pytest.mark.parametrize("bad_token", ["duffel_live_xyz", "sk_live_123", "random"])
def test_adapter_rejects_non_test_token(bad_token):
    with pytest.raises(DuffelError):
        DuffelAdapter(token=bad_token)


@pytest.fixture
def no_duffel_token(monkeypatch):
    """Force "no token configured" regardless of the developer's real .env."""
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "duffel_test_token", None)


def test_adapter_without_token_raises_not_configured(no_duffel_token):
    with pytest.raises(DuffelNotConfigured):
        DuffelAdapter()


async def test_adapter_book_is_disabled():
    adapter = DuffelAdapter(token=TOKEN, client=_client(lambda r: httpx.Response(200, json={})))
    slot = SlotInfo(id="off_1", service="flight", start=datetime(2026, 12, 10, 8, 0))
    with pytest.raises(AdapterError):
        await adapter.book(slot, "Test Passenger", payment_confirmed=True)
    await adapter.close()


async def test_adapter_maps_http_error():
    client = _client(lambda r: httpx.Response(500, json={"errors": []}))
    adapter = DuffelAdapter(token=TOKEN, client=client)
    with pytest.raises(DuffelError):
        await adapter.search(FlightQuery("CAI", "JED", date(2026, 12, 10), 1))
    await client.aclose()


# ----------------------------------------------------------------- NL parsing
def test_is_flight():
    assert is_flight("رحلة من القاهرة لجدة")
    assert is_flight("I want a flight to Dubai")
    assert not is_flight("احجزلي ميعاد تجديد جواز")


def test_resolve_place():
    assert resolve_place("القاهرة") == "CAI"
    assert resolve_place("jeddah") == "JED"
    assert resolve_place("cai") == "CAI"
    assert resolve_place("مكان مش معروف") is None


def test_scan_places_order():
    assert _scan_places("رحلة من القاهرة لجدة") == ["CAI", "JED"]
    assert _scan_places("CAI to DXB please") == ["CAI", "DXB"]


def test_parse_pax():
    assert parse_pax("لفردين") == 2
    assert parse_pax("3 ركاب") == 3
    assert parse_pax("for 2 passengers") == 2
    assert parse_pax("مفيش رقم") is None


# ----------------------------------------------------------------- FlightAssistant
class FakeNotifier:
    def __init__(self):
        self.sent: list[tuple[int, str, object]] = []

    async def send(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text, buttons))
        return len(self.sent)

    async def send_photo(self, chat_id, photo, caption):
        return 0

    async def delete(self, chat_id, message_id):
        return True

    @property
    def texts(self):
        return [s[1] for s in self.sent]


def _clock():
    return datetime(2026, 12, 1, 12, 0, tzinfo=ZoneInfo("Africa/Cairo")).timestamp()


_OFFER = DuffelOffer(
    id="off_1", airline="Duffel Airways", origin="CAI", destination="JED",
    departure=datetime(2026, 12, 2, 8, 0), arrival=datetime(2026, 12, 2, 10, 30),
    stops=0, duration_minutes=150, total_amount="1500", total_currency="SAR", passengers=2,
)  # fmt: skip


async def test_wizard_flow_buttons():
    n = FakeNotifier()

    async def searcher(q):
        assert q.origin == "CAI" and q.destination == "JED" and q.passengers == 2
        return [_OFFER]

    fa = FlightAssistant(n, searcher, clock=_clock)
    await fa.start(1, 10, "ar")
    assert n.texts[-1] == t("ar", "flight_pick_origin")
    # the origin keyboard offers CAI and a type option
    datas = [d for row in n.sent[-1][2] for (_, d) in row]
    assert "fl:o:CAI" in datas and "fl:o:x" in datas and "fl:cancel" in datas

    await fa.handle_callback(1, 10, "ar", "fl:o:CAI")
    assert n.texts[-1] == t("ar", "flight_pick_destination")
    await fa.handle_callback(1, 10, "ar", "fl:d:JED")
    assert n.texts[-1] == t("ar", "flight_pick_date")
    await fa.handle_callback(1, 10, "ar", "fl:t:1")
    assert n.texts[-1] == t("ar", "flight_pick_pax")
    assert fa.is_active(1)
    await fa.handle_callback(1, 10, "ar", "fl:p:2")
    assert not fa.is_active(1)  # search ran, draft cleared
    # results: a head + an offer line with airline and price, + the test note
    joined = "\n".join(n.texts)
    assert "Duffel Airways" in joined and "1,500" in joined and "SAR" in joined
    assert t("ar", "flight_note_test") in joined


async def test_natural_language_full_query_searches():
    n = FakeNotifier()
    captured = {}

    async def searcher(q):
        captured["q"] = q
        return [_OFFER]

    fa = FlightAssistant(n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "رحلة من القاهرة لجدة بكرة لفردين")
    assert not fa.is_active(1)
    q = captured["q"]
    assert q.origin == "CAI" and q.destination == "JED" and q.passengers == 2
    assert q.departure_date == date(2026, 12, 2)  # "بكرة" relative to the fixed clock


async def test_wizard_typed_origin_unknown_then_valid():
    n = FakeNotifier()
    fa = FlightAssistant(n, lambda q: _unreached(), clock=_clock)
    await fa.start(1, 10, "ar")
    await fa.handle_callback(1, 10, "ar", "fl:o:x")  # "type it"
    assert n.texts[-1] == t("ar", "flight_type_origin")
    await fa.handle_text(1, 10, "ar", "حاجة غريبة")
    assert n.texts[-1] == t("ar", "flight_unknown_place")
    await fa.handle_text(1, 10, "ar", "القاهرة")
    assert n.texts[-1] == t("ar", "flight_pick_destination")  # advanced


async def test_cancel_clears_draft():
    n = FakeNotifier()
    fa = FlightAssistant(n, lambda q: _unreached(), clock=_clock)
    await fa.start(1, 10, "ar")
    await fa.handle_callback(1, 10, "ar", "fl:cancel")
    assert not fa.is_active(1)
    assert n.texts[-1] == t("ar", "flight_cancelled")


async def test_no_token_shows_config_message(no_duffel_token):
    # Default searcher builds a real DuffelAdapter; with no token it raises DuffelNotConfigured,
    # which the assistant turns into the "not configured" message (no network).
    n = FakeNotifier()
    fa = FlightAssistant(n, clock=_clock)  # default searcher
    await fa.handle_text(1, 10, "ar", "رحلة من القاهرة لجدة بكرة لفردين")
    assert t("ar", "flight_no_token") in n.texts


def _unreached():
    raise AssertionError("searcher should not be called")


# ----------------------------------------------------------------- live (opt-in)
@pytest.mark.live
@pytest.mark.skipif(
    not (os.getenv("RUN_DUFFEL_LIVE") and os.getenv("DUFFEL_TEST_TOKEN")),
    reason="set RUN_LIVE=1, RUN_DUFFEL_LIVE=1 and DUFFEL_TEST_TOKEN to run",
)
async def test_live_search_test_mode():
    token = os.environ["DUFFEL_TEST_TOKEN"]
    assert token.startswith("duffel_test_"), "live test must use a TEST token only"
    adapter = DuffelAdapter(token=token)
    try:
        assert await adapter.check_session() is True
        # search ~3 weeks out on a common route; test airline ZZ returns offers in test mode
        q = FlightQuery("LHR", "JFK", date.today() + timedelta(days=21), 1)
        offers = await adapter.search(q)
        assert isinstance(offers, list)
        if offers:
            assert isinstance(offers[0], DuffelOffer)
            assert offers[0].total_amount
    finally:
        await adapter.close()
