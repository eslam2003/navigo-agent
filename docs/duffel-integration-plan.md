# Duffel integration plan (flights) — TEST MODE ONLY

**Stage 2: plan only. No code until the owner approves.** This document plans a `DuffelAdapter` that
targets Duffel's flight API in **test mode**, as a real-but-safe booking target alongside `mock_site`.

---

## 0. Re-verification from Duffel's official docs (Dec 2026)

Confirmed against Duffel's own pages (quotes are short excerpts; one page, the dedicated auth page,
returned 404 and its details were taken from the other official pages):

- **Test mode is risk-free and self-serve.** "lets you use the Duffel API risk-free, with no danger
  of spending any money or booking flights you don't want!" and sign-up "takes about 1 minute",
  "Zero up-front costs". No company/contract/accreditation is required for **test** access (KYC/
  business steps apply to **live** only).
  Sources: <https://duffel.com/docs/api/overview/test-mode>, <https://duffel.com/docs/guides/quick-start>, <https://duffel.com/pricing>, <https://duffel.com/guides/getting-started>
- **Test tokens are distinguishable:** "they start with `duffel_test_`." Test and live tokens are
  separate — a test token only accesses test-mode resources.
  Source: <https://duffel.com/docs/api/overview/test-mode>
- **Full booking works in test mode** (create an order, cancel for refund) against the test airline
  **Duffel Airways (IATA `ZZ`)**, using test cards (e.g. `4242 4242 4242 4242`), spending no real
  money. Source: <https://duffel.com/docs/api/overview/test-mode>
- **Auth:** `Authorization: Bearer <token>`, plus `Duffel-Version: v2` and `Accept-Encoding: gzip`
  on every request. Source: <https://duffel.com/docs/api/overview/test-mode> (curl example)
- **Core flow:** `POST /air/offer_requests` (search) → response contains an `offers` array → re-fetch
  the chosen offer (offers "get stale fairly quickly") → create an order ("Create an order"
  endpoint, SDK `duffel.orders.create({ selected_offers, payments, passengers })`). "You should
  charge the customer yourself before creating the order." Source: <https://duffel.com/docs/guides/quick-start>
- **Live mode costs real money:** email + business + personal + business-info + KYC verification to
  unlock live; **$3.00 per confirmed order** plus 1% Managed Content, FX 2%, $2 per paid ancillary,
  and an excess-search fee beyond a 1500:1 search-to-book ratio. Source: <https://duffel.com/pricing>, <https://duffel.com/guides/getting-started>
- **Rate limits:** none stated in the docs (the "excess search fee" is billing, not a limit).

**Conclusion:** test mode is free, self-serve for an individual, supports the full search→book flow
with no real money, and uses a clearly-prefixed `duffel_test_` token. Safe to build against.

---

## 1. How `DuffelAdapter` fits the existing `SiteAdapter` interface

`DuffelAdapter(SiteAdapter)` with `site_key = "duffel"`. It is an **HTTP API client** (async
`httpx`), not a browser — so there is no Playwright session, no OTP, no CAPTCHA. Mapping onto
[`app/adapters/base.py`](../app/adapters/base.py):

| `SiteAdapter` method | Duffel behavior |
|---|---|
| `check_session()` | A cheap authenticated call (e.g. `GET /air/airlines?limit=1`). Returns `True` if the configured **test** token is valid. There is no per-user session, so the graph's `login_required` interrupt never fires for Duffel. |
| `login()` / `submit_otp()` | **Not applicable.** Raise `AdapterError` (never reached). The "session" is the API token, injected from config, not collected from the user. |
| `list_slots(service)` → `list[SlotInfo]` | **Offer search.** `POST /air/offer_requests` with slices + passengers → map each offer to `SlotInfo(id=offer_id, service="flight", start=departure, label="CAI→JED 08:00, EGP 1,234, Duffel Airways")`. Earliest/cheapest first. |
| `book(slot, full_name, payment_confirmed)` → `BookingResult` | **Create order.** Guard `payment_confirmed=True` first; re-fetch the offer (stale check); `POST /air/orders` with `selected_offers=[offer_id]`, `passengers`, `payments`. Return `BookingResult(ref=order.booking_reference, slot, paid=True)`. |
| `export_state()` | Returns `{}` — no browser storage_state to persist. |
| `close()` | Close the `httpx.AsyncClient`. |

A small **`DuffelCredentialProvider`** (token-is-the-session) is added so `provider_for("duffel")`
returns it instead of the real-site `InteractiveLoginProvider` stub. `check_session()` is always
driven by the configured token, so the coordinator never prompts for a login.

**Registry/catalog:** add `"duffel"` to the adapter registry ([`app/adapters/registry.py`](../app/adapters/registry.py))
and a flight service entry to the catalog ([`app/agent/catalog.py`](../app/agent/catalog.py)); add
`api.duffel.com` to `ALLOWED_SITE_HOSTS`. `mock_site` stays unchanged.

## 2. Auth / token handling

- **Config** ([`app/core/config.py`](../app/core/config.py)): `duffel_token: SecretStr` (the
  `duffel_test_...` token), `duffel_base_url: str = "https://api.duffel.com"`,
  `duffel_version: str = "v2"`, and the live-gate flags in §3.
- Token read only via `get_settings().duffel_token.get_secret_value()` **at the point of use**, put
  in the `Authorization: Bearer` header, **never logged**. Extend the log-redaction filter
  ([`app/core/logging.py`](../app/core/logging.py)) with a `duffel_(test|live)_[A-Za-z0-9_-]+`
  pattern so the token is masked even if it ends up in an error string or URL.
- `.env.example` gets `DUFFEL_TOKEN=` (empty placeholder) and `DUFFEL_LIVE_ENABLED=false`. The
  pre-commit secret check already blocks committing a real `.env` value.

## 3. HARD RULE: TEST MODE ONLY until the owner approves live

Live orders cost real money, so live is **off by default and fails closed**:

1. **Token-shape gate (in the adapter):** on construction, if `duffel_token` does **not** start with
   `duffel_test_`, refuse to run unless **both** `DUFFEL_LIVE_ENABLED=true` **and** a per-run
   explicit live confirmation are present. Otherwise raise `AdapterError("live Duffel disabled")`.
2. **Startup fail-closed** ([`app/core/startup.py`](../app/core/startup.py)): in production, refuse to
   start if a **live** token (`duffel_live_...`) is configured while `DUFFEL_LIVE_ENABLED` is false —
   the same fail-closed pattern used for leaked fingerprints. In dev it logs a loud warning.
3. **Extra confirmation for live:** even with live enabled, a live order requires the normal
   `confirm_payment` button **plus** a second, explicit "this charges real money (fare + $3)"
   acknowledgment button, and writes an audit event before the order call.
4. **Leaked-key-style protection for the live token:** the live token is a high-value secret —
   covered by the log redactor (step in §2), by `scripts/check_secrets.py` (add it to the scanned
   `.env` keys), and eligible for the `leaked_fingerprints.json` fail-closed path if it ever leaks.
5. A **test asserts** that a non-`duffel_test_` token is rejected when live is disabled, and that the
   token never appears in logs.

Default posture: `DUFFEL_LIVE_ENABLED=false`, only a `duffel_test_` token in `.env`. Nothing can
place a paid order in this state.

## 4. Reuse as-is (no change needed)

- **LangGraph flow** ([`app/agent/graph.py`](../app/agent/graph.py)): `confirm_slot` → `confirm_payment`
  → `book`, with `interrupt()` + idempotent re-run on resume. `login_required` simply never triggers
  for Duffel (`check_session()` is token-based).
- **Confirm buttons / coordinator** ([`app/bot/booking.py`](../app/bot/booking.py), `notifier.py`):
  the [Confirm]/[Reject]/[Keep searching] + payment buttons are reused verbatim.
- **Monitoring worker** ([`app/workers/monitor.py`](../app/workers/monitor.py)): reused — it only
  **searches** (re-runs `list_slots`), never books, honoring the min interval + jitter + backoff.
  (Note: because offers go stale, "monitoring" re-searches and compares price/availability rather
  than holding an offer id — see §5.)
- **Idempotency ledger**, **encryption at rest**, **audit log**, **access control**, **rate limiter**,
  **persistence (checkpoints)** — all reused unchanged.

## 5. What's new (to build)

- **Flight search criteria.** `list_slots(service)` takes only a string today; a flight search needs
  origin, destination, date(s) and passenger count. Plan: carry structured criteria on the adapter
  (constructor/`FlightQuery`) built from an **extended intent** (add `origin`/`destination`/`pax` to
  the flight intent). *Open decision:* extend `list_slots` signature vs. pass a `FlightQuery` object.
- **Offer parsing & price display:** map Duffel offers (slices, segments, carrier, times, duration,
  stops, `total_amount`/`total_currency`) to `SlotInfo` + Egyptian-Arabic texts in
  [`app/bot/texts.py`](../app/bot/texts.py). Currency formatting reuses `parse_money`/the currency
  aliases already in `base.py`.
- **Passenger data handling (PII):** a Duffel order needs passenger fields (given/family name, title,
  date of birth, maybe email/phone). This is personal data → collected via the bot, held transiently,
  **encrypted if persisted**, never logged, passed once to the order call. **For test-mode
  development, use fixed fake passenger data** (no real PII collected while building).
- **Idempotency signature:** the ledger key `(user, service, slot)` must use a **stable** signature
  (route + date + pax + cabin), not the ephemeral `offer_id`, because a fresh search yields a new
  offer id each time. Prevents a double order for the same trip.
- **Error cases:** stale offer (re-search and re-present), `401` (bad/expired token), `422`
  validation, no offers found, order-create failure, payment failure, `429`/5xx (backoff/retry on the
  httpx client with `Duffel-Version` pinned).

## 6. Test plan (Duffel test data, no real booking)

- **Offline (default, 0 network):** record real **test-mode** JSON for `offer_requests`, a single
  `offer`, and `orders`, and drive `DuffelAdapter` end-to-end against a mocked `httpx` transport.
  Assert: search→present→confirm→order happy path; offer-stale triggers a re-fetch; the token is
  never logged; a non-`duffel_test_` token is refused when live is disabled; idempotency blocks a
  second order for the same trip signature; `book()` without `payment_confirmed` refuses.
- **Live-test (gated, opt-in):** `RUN_LIVE=1` **and** `RUN_DUFFEL_LIVE=1` **and** a `duffel_test_`
  token present → one real **test-mode** search + order against Duffel Airways `ZZ` with test card
  `4242…`, asserting a `booking_reference` comes back and can be cancelled. **Never** uses a live
  token. Mirrors the existing gated `browser_use_live` test style.
- **Guard test:** static assertion that the adapter cannot place an order with a live token unless
  `DUFFEL_LIVE_ENABLED=true` + explicit confirmation.

## 7. Rollout order (once approved)

1. Config + token plumbing + redaction + live-gate + startup fail-closed (§2, §3) with tests.
2. `DuffelAdapter.check_session` + `list_slots` (search/offer parsing) + offline tests.
3. `book` (order create) with the stable idempotency signature + offline tests.
4. Intent extension (origin/destination/pax) + texts + coordinator wiring.
5. Monitoring adaptation (re-search) + the gated live test.

Nothing above is implemented yet. Awaiting the owner's go-ahead.

## Sources
- Test mode: <https://duffel.com/docs/api/overview/test-mode>
- Quick start / flow: <https://duffel.com/docs/guides/quick-start>
- Getting started / live activation: <https://duffel.com/guides/getting-started>
- Pricing (live fees): <https://duffel.com/pricing>
