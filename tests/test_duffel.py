"""Duffel flights (Stage 4: search + display + TEST-mode order). Offline with a mocked httpx
transport, plus opt-in live tests (RUN_DUFFEL_LIVE=1) against Duffel TEST mode. No real money and no
live token is ever used.
"""

import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.adapters.base import AdapterError, AuthError, SlotInfo
from app.adapters.duffel_adapter import (
    DuffelAdapter,
    DuffelError,
    DuffelNotConfigured,
    DuffelOffer,
    DuffelOfferExpired,
    DuffelOrder,
    DuffelOrderInvalid,
    DuffelPriceChanged,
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


def test_parse_offers_captures_passenger_ids():
    seg = [_seg("CAI", "JED", "2026-12-10T08:00:00", "2026-12-10T10:30:00")]
    off = _offer("off_1", "100.00", seg)
    off["passengers"] = [{"id": "pas_a"}, {"id": "pas_b"}]
    offers = parse_offers({"data": {"offers": [off]}}, passengers=2)
    assert offers[0].passenger_ids == ("pas_a", "pas_b")
    # fall back to the offer-request-level passenger ids when the offer has none
    off2 = _offer("off_2", "100.00", seg)
    offers2 = parse_offers({"data": {"passengers": [{"id": "pas_x"}], "offers": [off2]}})
    assert offers2[0].passenger_ids == ("pas_x",)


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


# ----------------------------------------------------------------- order (offline)
def _bookable_offer(pax_ids=("pas_1", "pas_2")):
    return DuffelOffer(
        id="off_book", airline="Duffel Airways", origin="CAI", destination="JED",
        departure=datetime(2026, 12, 10, 8, 0), arrival=datetime(2026, 12, 10, 10, 30),
        stops=0, duration_minutes=150, total_amount="321.00", total_currency="GBP",
        passengers=len(pax_ids), passenger_ids=tuple(pax_ids),
    )  # fmt: skip


def _order_handler(seen, *, fresh_amount="321.00", offer_status=200, order_status=201, order=None):
    """Path-aware mock: GET /air/offers/{id} (re-fetch) then POST /air/orders."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.startswith("/air/offers/"):
            if offer_status >= 400:
                return httpx.Response(offer_status, json={"errors": []})
            return httpx.Response(200, json={"data": {
                "id": "off_book", "total_amount": fresh_amount, "total_currency": "GBP",
                "passengers": [{"id": "pas_1"}, {"id": "pas_2"}],
            }})  # fmt: skip
        if request.method == "POST" and request.url.path == "/air/orders":
            seen["body"] = json.loads(request.content)
            body = (
                order
                if order is not None
                else {"data": {"id": "ord_123", "booking_reference": "ZZABC1", "live_mode": False}}
            )
            return httpx.Response(order_status, json=body)
        return httpx.Response(404, json={"errors": []})

    return handler


async def test_create_order_refetches_price_and_sends_dummy_passengers():
    seen = {}
    # the offer re-prices on re-fetch (search was 321.00, now 345.67): pay the FRESH price
    client = _client(_order_handler(seen, fresh_amount="345.67"))
    adapter = DuffelAdapter(token=TOKEN, client=client)
    order = await adapter.create_order(_bookable_offer())
    await client.aclose()
    assert isinstance(order, DuffelOrder)
    assert order.id == "ord_123" and order.ref == "ZZABC1" and order.live_mode is False
    data = seen["body"]["data"]
    assert data["type"] == "instant" and data["selected_offers"] == ["off_book"]
    assert data["payments"][0] == {"type": "balance", "currency": "GBP", "amount": "345.67"}
    # passengers reference the offer ids and carry ONLY fixed dummy data (letters-only, no real PII)
    assert [p["id"] for p in data["passengers"]] == ["pas_1", "pas_2"]
    assert all(p["email"] == "test@example.com" for p in data["passengers"])
    assert all(p["given_name"].isalpha() for p in data["passengers"])  # no digits -> Duffel-valid


async def test_create_order_classifies_errors():
    # expired offer: the re-fetch 404s
    seen = {}
    c1 = _client(_order_handler(seen, offer_status=404))
    with pytest.raises(DuffelOfferExpired):
        await DuffelAdapter(token=TOKEN, client=c1).create_order(_bookable_offer())
    await c1.aclose()

    # price change: order POST 422 with an amount pointer
    price_err = {
        "errors": [
            {
                "type": "validation_error",
                "code": "x",
                "source": {"pointer": "/payments/0/amount"},
                "title": "bad amount",
            }
        ]
    }
    c2 = _client(_order_handler(seen, order_status=422, order=price_err))
    with pytest.raises(DuffelPriceChanged):
        await DuffelAdapter(token=TOKEN, client=c2).create_order(_bookable_offer())
    await c2.aclose()

    # validation: order POST 422 on given_name
    val_err = {
        "errors": [
            {
                "type": "validation_error",
                "code": "validation_format",
                "source": {"pointer": "/passengers/0/given_name"},
                "title": "Invalid",
            }
        ]
    }
    c3 = _client(_order_handler(seen, order_status=422, order=val_err))
    with pytest.raises(DuffelOrderInvalid):
        await DuffelAdapter(token=TOKEN, client=c3).create_order(_bookable_offer())
    await c3.aclose()

    # bad token on re-fetch -> AuthError
    c4 = _client(_order_handler(seen, offer_status=401))
    with pytest.raises(AuthError):
        await DuffelAdapter(token=TOKEN, client=c4).create_order(_bookable_offer())
    await c4.aclose()

    # 2xx order with no booking_reference is still an error (never show an empty ref)
    c5 = _client(_order_handler(seen, order={"data": {}}))
    with pytest.raises(DuffelError):
        await DuffelAdapter(token=TOKEN, client=c5).create_order(_bookable_offer())
    await c5.aclose()


async def test_live_order_needs_both_gates(monkeypatch):
    """A live token is accepted only when DUFFEL_LIVE_ENABLED=true, and a live order still needs an
    explicit real-money confirmation — two independent gates."""
    from app.core.config import get_settings

    # Gate 1: with live disabled (default), a live token is refused on construction.
    with pytest.raises(DuffelError):
        DuffelAdapter(token="duffel_live_xyz")  # gitleaks:allow  (fabricated)

    # Gate 2: even with live enabled, create_order without confirm_real_money refuses.
    monkeypatch.setattr(get_settings(), "duffel_live_enabled", True)
    client = _client(lambda r: httpx.Response(201, json={"data": {"booking_reference": "X"}}))
    adapter = DuffelAdapter(token="duffel_live_xyz", client=client)  # gitleaks:allow  (fabricated)
    with pytest.raises(DuffelError):
        await adapter.create_order(_bookable_offer())  # confirm_real_money defaults False
    await adapter.close()


# ----------------------------------------------------------------- NL parsing
def test_is_flight():
    assert is_flight("رحلة من القاهرة لجدة")
    assert is_flight("I want a flight to Dubai")
    assert not is_flight("احجزلي ميعاد تجديد جواز")


def test_is_flight_text_variants():
    # the reported bug: "طيارة" (airplane) + a route must route to flights, not the Nusuk menu
    assert is_flight("عايز أكد حجز طيارة بكرة من القاهرة لدبي")
    assert is_flight("حجز طياره")
    assert is_flight("book a plane ticket")
    # a bare route between two known airports is a strong flight signal
    assert is_flight("من القاهرة لجدة")
    assert is_flight("CAI to DXB")
    # non-flight bookings (mock services, single place) must NOT be captured
    assert not is_flight("عايز أحجز كشف أسنان")
    assert not is_flight("احجزلي ميعاد تجديد جواز في القاهرة")
    assert not is_flight("remind me about Rawdah")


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


def _book_data(sent_row) -> list[str]:
    return [d for row in (sent_row[2] or []) for (_, d) in row]


async def test_booking_flow_confirms_and_is_idempotent():
    n = FakeNotifier()
    orders: list[DuffelOffer] = []

    async def searcher(q):
        return [_OFFER]

    async def orderer(offer):
        orders.append(offer)
        return DuffelOrder(
            id="ord_1", ref="ZZPNR9", total_amount=offer.total_amount,
            total_currency=offer.total_currency, passengers=offer.passengers,
        )  # fmt: skip

    fa = FlightAssistant(n, searcher, orderer, clock=_clock)
    await fa.handle_text(1, 10, "ar", "رحلة من القاهرة لجدة بكرة لفردين")
    # the offers message carries a [book] button per offer
    book = next(d for d in _book_data(n.sent[-1]) if d.startswith("fl:book:"))

    await fa.handle_callback(1, 10, "ar", book)
    # a review message with a confirm button is shown
    assert "Duffel Airways" in n.texts[-1]
    confirm = next(d for d in _book_data(n.sent[-1]) if d.startswith("fl:confirm:"))

    await fa.handle_callback(1, 10, "ar", confirm)
    assert "ZZPNR9" in "\n".join(n.texts)
    assert len(orders) == 1

    # a second confirm (double press / replay) must NOT create a second order
    await fa.handle_callback(1, 10, "ar", confirm)
    assert len(orders) == 1
    assert t("ar", "flight_already_booked", ref="ZZPNR9") in n.texts


async def test_booking_button_from_old_search_is_rejected():
    n = FakeNotifier()

    async def searcher(q):
        return [_OFFER]

    fa = FlightAssistant(n, searcher, clock=_clock)
    await fa.handle_text(1, 10, "ar", "رحلة من القاهرة لجدة بكرة لفردين")
    old_book = next(d for d in _book_data(n.sent[-1]) if d.startswith("fl:book:"))
    # a second search bumps the generation; the OLD button must no longer resolve to an offer
    await fa.handle_text(1, 10, "ar", "رحلة من القاهرة لدبي بكرة لفردين")
    await fa.handle_callback(1, 10, "ar", old_book)
    assert n.texts[-1] == t("ar", "flight_book_expired")


async def test_booking_order_error_message():
    n = FakeNotifier()

    async def searcher(q):
        return [_OFFER]

    async def orderer(offer):
        raise DuffelError("stale offer")

    fa = FlightAssistant(n, searcher, orderer, clock=_clock)
    await fa.handle_text(1, 10, "ar", "رحلة من القاهرة لجدة بكرة لفردين")
    book = next(d for d in _book_data(n.sent[-1]) if d.startswith("fl:book:"))
    await fa.handle_callback(1, 10, "ar", book)
    confirm = next(d for d in _book_data(n.sent[-1]) if d.startswith("fl:confirm:"))
    await fa.handle_callback(1, 10, "ar", confirm)
    assert t("ar", "flight_order_error") in n.texts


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


@pytest.mark.live
@pytest.mark.skipif(
    not (os.getenv("RUN_DUFFEL_LIVE") and os.getenv("DUFFEL_TEST_TOKEN")),
    reason="set RUN_LIVE=1, RUN_DUFFEL_LIVE=1 and DUFFEL_TEST_TOKEN to run",
)
async def test_live_order_test_mode():
    """One real TEST-mode order against Duffel Airways (ZZ). Spends no real money; a live token is
    rejected by the skip-guard assertion."""
    token = os.environ["DUFFEL_TEST_TOKEN"]
    assert token.startswith("duffel_test_"), "live test must use a TEST token only"
    adapter = DuffelAdapter(token=token)
    try:
        q = FlightQuery("LHR", "JFK", date.today() + timedelta(days=21), 1)
        offers = await adapter.search(q)
        if not offers:
            pytest.skip("no test offers returned for this route/date")
        order = await adapter.create_order(offers[0])  # confirm_real_money False -> test only
        assert order.ref and isinstance(order, DuffelOrder)
        assert order.live_mode is False
    finally:
        await adapter.close()
