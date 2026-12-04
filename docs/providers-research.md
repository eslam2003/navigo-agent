# Provider research — Travel & Dining booking APIs

**Stage 1 (research only, no code).** Goal: find real, usable booking/search providers that
**officially allow** automated use by an **individual developer** (public API or sandbox), so NaviGo
can target a legitimate domain instead of a site that blocks automation.

Method and honesty notes:
- No accounts were created and nothing was signed up for. Facts below come from each provider's own
  pages where possible, and from third-party guides otherwise. Dates and prices change often —
  **verify on the official page before building.**
- "Booking" means the API can create/confirm a reservation. "Search only" means availability/
  discovery data but no reservation endpoint for individuals.
- Rules we keep (from the project): only providers that permit automation; no scraping of sites that
  block bots; booking/payment still require a user button press; secrets stay encrypted.

---

## 1. Comparison table

| Provider | Domain | Free / sandbox | Individual (non-company) access | Auth | Rate limits | Booking or search | Automation terms | Notes |
|---|---|---|---|---|---|---|---|---|
| **Duffel** | Flights | **Yes** — free self-serve **test mode** (sandbox airline "Duffel Airways", `duffel_test_` tokens); full booking flow testable at no cost | **Yes**, self-serve, ~1 min sign-up, no IATA accreditation needed (Duffel is the aggregator) | API access token (test vs live) | Live has a search:book ratio (excess searches billed ~$0.005); test generous | **Booking** (search → offer → order) | Officially built for developers to sell flights via API; live bookings cost ~**$3/order** | **Best fit.** One 2026 third-party guide claims the free self-serve tier was removed; Duffel's own pages still describe free test mode → **verify**. |
| **Amadeus Self-Service** | Flights/Hotels | **No longer** — portal **decommissioned 17 Jul 2026**; `test.api.amadeus.com` no longer resolves; GitHub repos archived | **No** — self-serve sign-up paused Mar 2026, keys disabled Jul 2026; **Enterprise only** now (commercial agreement) | (n/a) | (n/a) | (was search + booking) | Enterprise contract required | **Dead for individuals.** This was the original suggestion — it is **not viable** anymore. |
| **liteAPI** | Hotels | **Yes** — "free to start", production-like sandbox over a large property catalog | **Yes**, self-serve | API key | Per plan | **Booking** (hotel search → rate → book) | Self-serve developer program | Best **hotels** starting point; verify current limits/terms. |
| **Hotelbeds APItude** | Hotels | Test keys, but **~50 requests/day** cap | B2B supplier; access leans toward companies | API key + signature | ~50/day test | Booking | B2B agreement | Usable to try, but tight cap and B2B-oriented. |
| **RateHawk / Emerging Travel** | Hotels | "Free start" claimed; access via email request | B2B; contact sales | API key | Per contract | Booking | B2B partner terms | Not truly self-serve for an individual. |
| **Sabre Dev Studio** | Flights/Hotels | Sandbox exists but gated | **No** — needs GDS relationship / accreditation | OAuth | Per tier | Booking | Accreditation required | Not for solo devs. |
| **Travelport** | Flights/Hotels | Via partners/aggregators only | **No** self-serve | OAuth | Per contract | Booking | Partner terms | Not for solo devs. |
| **Kiwi.com (Tequila)** | Flights | — | **No** — new devs can no longer self-register | API key | — | Booking | Partner-only now | Closed to new individuals. |
| **Google Places API** | Dining (discovery) | Pay-as-you-go with per-SKU free monthly thresholds (e.g. ~10k Essentials / ~5k Pro events) | **Yes**, self-serve (billing account required) | API key | Per SKU | **Search only** (no reservations) | Caching limited (e.g. only `place_id` cacheable per terms) | Places API moving to **Legacy** status (≥12-month notice). Good for restaurant discovery, **not booking**. |
| **Foursquare Places (FSQ)** | Dining (discovery) | Free allowance (~10k Pro calls/mo reported; some search fields are Premium/paid) | **Yes**, self-serve | API key | ~10k/mo free tier | **Search only** (no reservations) | Standard developer terms | Restaurant discovery; **no booking**. Verify free-tier fields. |
| **Yelp Fusion** | Dining (discovery) | Free unlimited **ended 2019/2024**; now paid plans (small free trial/quota) | Self-serve key, but mostly **paid** | API key | Per plan | **Search only** for devs; **reservations = partner-tier** | ToS restricts caching (~24h); reservations partner-only | Discovery possible (paid); booking not available to individuals. |
| **OpenTable** | Dining (booking) | **No** public dev API | **No** — partner program (POS/CRM) only | (partner) | — | Partner booking only | Signed partner agreement required | Not available to individuals. |
| **Resy** | Dining (booking) | **No** public API; **bans** unapproved bots (deactivates accounts) | **No** | (partner) | — | Partner only | Explicitly prohibits third-party automation | Do **not** use unofficial endpoints. |
| **Tock** (Amex) | Dining (booking) | **No** self-serve API; partner data/webhooks only (no create-reservation) | **No** | (partner) | — | No booking endpoint for devs | Partner only | Reservations created via its dashboard only. |

---

## 2. Ranking (legal · free · has sandbox · easy · fast)

1. **Duffel (flights)** — legal ✅ · free sandbox ✅ · full booking flow ✅ · self-serve for individuals ✅ · fast setup ✅. Only live bookings cost money (~$3/order), which fits the "confirm with a button, then book" model.
2. **liteAPI (hotels)** — legal ✅ · free-to-start sandbox ✅ · booking ✅ · self-serve ✅. Good second domain once flights work.
3. **Google Places / Foursquare (dining discovery)** — legal ✅ · free tier ✅ · self-serve ✅ — but **search only, no booking**.
4. Hotelbeds / RateHawk — usable but B2B-leaning / capped.
5. Sabre / Travelport / Kiwi / **Amadeus Self-Service** — **not available** to individuals (Amadeus shut down).
6. OpenTable / Resy / Tock / Yelp-reservations — **partner-only**; Resy actively bans bots. Out of scope.

## 3. Key finding on "dining booking"

**There is no official reservation API an individual developer can use** for OpenTable, Resy or
Tock — they are partner-only, and Resy explicitly deactivates accounts that use unapproved bots.
The only rules-compliant dining capability for an individual is **discovery/availability** (Google
Places, Foursquare, or paid Yelp), **not booking**. So the dining side should be scoped to:
**restaurant discovery → the user books manually → a reminder helper** (exactly the pattern already
built for Rawdah), rather than automated reservations.

## 4. Recommendation (start with 1–2)

- **Primary: Duffel (flights).** It maps 1:1 onto NaviGo's existing flow (search → confirm slot →
  book after a button), has a real free sandbox, is self-serve for individuals, and is explicitly
  built for programmatic booking. Replace `mock_site` as the "real but safe" target using test mode.
- **Secondary (optional): liteAPI (hotels)** to add a second travel domain with the same
  search/confirm/book shape.
- **Dining: discovery only** via Foursquare or Google Places, paired with the existing reminder
  assistant for the manual booking step. Do not attempt automated restaurant reservations.

**Before Stage 2**, confirm on the official pages (they change): Duffel test mode is still free and
self-serve (duffel.com/docs/api/overview/test-mode, duffel.com/pricing), and liteAPI's current
sandbox/limits.

---

## Sources

Flights / Amadeus shutdown:
- Amadeus Self-Service shut down (Jul 2026): https://www.reservationhub.net/amadeus-self-service-api-alternative · https://www.tripgic.com/playbook/amadeus-api-shutdown-migration/ · https://medium.com/@apihiver/amadeus-closed-its-free-api-portal-here-is-what-you-can-actually-use-instead-cda56b4396c5
- Amadeus Enterprise-only portal: https://developers.amadeus.com/
- Amadeus test data (legacy): https://amadeus4dev.github.io/developer-guides/test-data/

Duffel:
- Getting started / free test mode: https://duffel.com/guides/getting-started · https://duffel.com/docs/api/overview/test-mode · https://duffel.com/docs/guides/quick-start
- Test airline announcement: https://changelog.duffel.com/announcements/weve-added-our-own-test-airline-duffel-airways-to-make-it-easier-to-build-your-integration-in-test-mode
- Pricing (third-party): https://flightpowers.com/compare/duffel · https://www.gurutechnolabs.com/blog/how-to-integrate-duffel-flight-api/
- 2026 "no free tier" claim (verify): https://geekflare.com/guides/flight-booking-api/

Hotels:
- liteAPI / Hotelbeds / RateHawk / Sabre / Kiwi (roundups): https://www.lilachbullock.com/best-hotel-booking-api/ · https://www.tripgic.com/playbook/free-travel-api/ · https://apihiver.com/blog/best-travel-apis

Dining discovery:
- Google Maps/Places pricing & terms: https://developers.google.com/maps/billing/pricing · https://cloud.google.com/archive/maps-platform/terms/maps-service-terms-20260610
- Foursquare Places pricing: https://foursquare.com/pricing/ · https://location.foursquare.com/products/places-api
- Yelp Fusion pricing/terms: https://techcrunch.com/2024/08/02/yelps-lack-of-transparency-around-api-charges-angers-developers · https://appdevelopermagazine.com/yelp-fusion-api-outrageous-new-pricing/

Dining booking (partner-only / bot bans):
- OpenTable / Resy / Tock: https://ainora.lt/blog/restaurant-booking-api-for-ai-agents-2026 · https://pickmysoft.com/blog/best-table-reservation-management-software · https://github.com/api-evangelist/tock-reservations · https://github.com/stephenyupa/tablepilot

> Reminder: most non-official sources are vendor blogs or SEO guides. Treat prices/limits as
> indicative and confirm on the provider's own site before Stage 2.
