# NaviGo Agent — AI Booking Assistant for Telegram

> Chat with a bot in plain language; it plans the booking, **asks you to confirm with a button**,
> then books and reports back — or keeps watching for a slot and pings you when one opens.

NaviGo is a portfolio project: a production-shaped, security-first Telegram agent that turns a
natural-language request ("book the nearest visa slot; if none, monitor and notify me") into a
confirmed booking. It combines an LLM for **understanding intent** with deterministic code for
**doing the work** — the model never books or pays on its own; a human presses the button.

**Bot:** [`@NaviGoAgentXBot`](https://t.me/NaviGoAgentXBot) · **Language:** Egyptian Arabic UI,
English codebase · **Scope:** targets a bundled `mock_site`; real integrations are opt-in and
reviewed.

<p align="center">
  <img src="docs/media/demo_flight.gif" width="340" alt="Flight search → confirm → PNR, end to end in Telegram" /><br/>
  <em>Flight search → confirm with a button → booked PNR (Duffel <strong>sandbox</strong>, test mode). See <a href="#demo">Demo</a> for more.</em>
</p>

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/tests-376%20passing-success)
![Async](https://img.shields.io/badge/async-aiogram%20%7C%20SQLAlchemy%20%7C%20Playwright-blue)
![Docker](https://img.shields.io/badge/Docker-compose%20stack-2496ED?logo=docker&logoColor=white)
![Security](https://img.shields.io/badge/security-gitleaks%20%7C%20bandit%20%7C%20pip--audit-informational)
![License](https://img.shields.io/badge/license-MIT-green)

---

## The problem it solves

Booking appointments and tickets is a waiting game: slots appear and vanish, sites are clunky, and
you can't sit refreshing a page all day. A naive "automate everything" bot is both unsafe (it can
book or pay the wrong thing) and often against a site's rules. NaviGo takes the middle path:

- **The LLM only parses intent and plans.** Booking and payment always require a Telegram button
  press. The agent cross-checks its own claims against the page (e.g. a "payment required" claim
  must match a deterministic fee check) before it ever stops for money.
- **Monitoring does the waiting for you** — within rate limits, with jitter and exponential
  backoff — and notifies you the moment a slot is free, then runs the normal confirm-then-book flow.
- **It respects anti-automation controls** instead of defeating them (see
  [Responsible automation](#responsible-automation)).

## Features

| Feature | What it does | Status |
|---|---|---|
| ✈️ **Flight booking** | Search flights and create orders through the **Duffel sandbox** (test-mode) API, with a Telegram confirm button before booking. | **Sandbox / test-mode** — real API, test orders, no real tickets or payment |
| 🍽️ **Restaurant discovery** | Finds nearby restaurants from **OpenStreetMap** (Overpass + Nominatim) by cuisine/area, with a one-tap "remind me to book a table" reminder. | **Discovery only** — the bot never books; keyless, no billing |
| 🕌 **Rawdah reminder assistant** | Helps with the user's **own manual** Rawdah booking in the Nusuk app: official steps, links, and timed Telegram reminders. | **Reminders only** — never contacts Nusuk, no LLM |
| 🗓️ **Appointment booking demo** | Full LangGraph flow against a bundled `mock_site`: login → find slots → confirm → book → monitor if full. | **Demo** — mock site only, clearly labeled "تجريبي" in the bot |
| 🔔 **Slot monitoring** | Celery worker watches saved requests and notifies when a slot opens, then runs confirm-then-book. | Live, rate-limited |
| ⚙️ **Menu & settings** | `/start` inline menu for every service; `/lang ar\|en\|auto`; `/mode` to pick the browsing adapter. | Live |

Each flow is also reachable by just typing — the menu is a shortcut, not a gate.

## Architecture

```mermaid
flowchart TB
    U([User on Telegram]) -->|natural language| BOT

    subgraph BotLayer["Bot layer — aiogram"]
        BOT[Handlers &amp; keyboards]
        INTENT[Intent parsing<br/>Gemini LLM + deterministic router]
        COORD[Booking coordinator<br/>Telegram-agnostic Notifier]
    end
    BOT --> INTENT --> COORD

    subgraph AgentLayer["Agent layer — LangGraph"]
        GRAPH[Booking state machine<br/>interrupts: login / confirm slot / confirm payment]
    end
    COORD --> GRAPH

    subgraph AdapterLayer["Site adapters"]
        PW[Playwright → mock_site]
        BU[browser-use → Gemini-driven, capped]
        DUFFEL[Duffel → flights sandbox]
        OSM[OpenStreetMap → restaurants]
    end
    GRAPH --> PW
    GRAPH --> BU
    COORD --> DUFFEL
    COORD --> OSM

    subgraph WorkerLayer["Workers — Celery"]
        BEAT[Beat scheduler] --> WORKER[Monitor + reminder scans]
    end
    WORKER --> PW

    subgraph DataLayer["State"]
        REDIS[("Redis<br/>requests, reminders, events<br/>Fernet-encrypted")]
        PG[("Postgres<br/>checkpoints, ledger, audit")]
    end
    WORKER -->|slot_found / reminder_due| REDIS
    REDIS --> COORD
    GRAPH <--> PG
    COORD <--> REDIS

    SEC{{"Security everywhere: allowlist · rate limiting · input validation ·<br/>secret redaction · prompt-injection defenses · isolated browser container ·<br/>fail-closed startup on leaked-secret fingerprints"}}
```

- **`app/bot`** — aiogram handlers, keyboards, the Telegram-agnostic booking coordinator, the Rawdah
  and restaurant assistants.
- **`app/agent`** — the LLM intent layer, the LangGraph booking flow, pluggable credential
  providers, and a deterministic date/time parser.
- **`app/adapters`** — a `SiteAdapter` interface with a deterministic Playwright adapter and an
  LLM-driven browser-use adapter (both target `mock_site`), plus the Duffel and OSM clients.
- **`app/workers`** — the Celery app and the monitoring + reminder scan tasks.
- **`app/db`** — SQLAlchemy models, Alembic migrations, the Postgres booking ledger, the encrypted
  LangGraph checkpointer, and the audit sink.
- **`app/core`** — config (`SecretStr`), logging with a redaction filter, a Fernet key-ring, rate
  limiting, and fail-closed startup checks.
- **`app/api`** — a hardened FastAPI service (health endpoint + security middleware).
- **`app/browser_launcher`** — a CDP proxy that runs browsers in an isolated, internet-less
  container.

## Responsible automation

Automating a real government booking platform (Nusuk) was **investigated and deliberately not
built** — and that's a feature, not a gap.

A controlled, low-volume investigation
([`docs/nusuk-investigation.md`](docs/nusuk-investigation.md), reproducible with
[`scripts/nusuk_probe.py`](scripts/nusuk_probe.py)) found that the platform **refuses every
automated browser** (HTTP 406, code `01070019`) while the same machine succeeds without automation —
a deliberate anti-automation control, not a bug. The project's hard rules forbid evading bot
protection, CAPTCHA, or OTP. So the conclusion was explicit: **automation is not possible within the
rules**, and no adapter was shipped.

Instead, NaviGo ships the **Rawdah reminder assistant** — a compliant helper that explains the
official steps, links the app, and schedules reminders, but **never contacts Nusuk** (no browser, no
HTTP to any Nusuk host, no LLM; a test asserts the feature contains no such code). Knowing when
*not* to automate — and building the respectful alternative — is part of the engineering.

## Security

Security is layered through the whole stack; the full threat model and runbooks are in
[`SECURITY.md`](SECURITY.md).

- **Human-in-the-loop by design** — booking and payment require a Telegram button; the LLM only
  plans. Agent claims are cross-checked against the page (a payment claim must match a deterministic
  fee check), so an untrusted model can't invent a charge.
- **Secrets** — read only as `SecretStr` through one config entrypoint, never logged (a redaction
  filter is installed), and **encrypted at rest** with a Fernet `MultiFernet` key ring (rotatable).
  Session files are named by a salted hash of the user id, so no personal identifier hits disk.
- **Fail-closed startup** — production refuses to boot if a configured secret matches a registry of
  known-leaked fingerprints (truncated SHA-256, no secret values stored).
- **Prompt-injection defenses** — untrusted page/text is fenced, the intent schema is strict, and
  the browser-use adapter runs with a tool **allowlist** (navigate/click/read/done only; no JS eval,
  no file I/O, no screenshots) and hard LLM call/step budgets.
- **Isolation & access control** — browsers can run in an internet-less container behind a CDP
  proxy with a network-level host allowlist; bot access is allow-listed with admin approval,
  per-user rate limiting, and input validation.
- **Supply chain & CI hygiene** — a pre-commit secret scan (custom check + gitleaks), and
  `make security` = `pip-audit` + `bandit` + gitleaks history scan.
- **Data rights** — `/deletemydata` wipes a user's requests, reminders, sessions, conversation,
  checkpoints, and ledger entries, leaving only an audit line (ids only, no message text).

## Tech stack

**Language/runtime:** Python 3.12, fully async, managed with [uv](https://docs.astral.sh/uv/).
**Bot:** aiogram. **Agent/LLM:** LangGraph, Google Gemini (intent parsing + optional browser-use),
browser-use 0.13.14 (pinned, tool-allowlisted). **Automation:** Playwright. **APIs:** Duffel
(flights, sandbox), OpenStreetMap Overpass + Nominatim (restaurants). **Async jobs:** Celery (worker
+ beat). **Data:** PostgreSQL (SQLAlchemy async, Alembic), Redis. **Service:** FastAPI. **Crypto:**
`cryptography` (Fernet/MultiFernet). **Infra:** Docker Compose (hardened, non-root, read-only
rootfs, isolated browser network). **Quality:** ruff, pytest (**372 passing**), bandit, pip-audit,
gitleaks.

## Demo

Real captures of the Telegram bot (Egyptian-Arabic UI). Flights run against the **Duffel sandbox** —
every ticket is clearly labeled "تجريبي / test mode" and no money moves.

### Flight search → confirm → PNR

![Flight booking, end to end](docs/media/demo_flight.gif)

From a plain-language request the bot runs a short wizard (from / to / date / passengers), lists real
sandbox offers with prices, waits for a **button press**, then books and returns a PNR — labeled test
mode, never a real charge.

<p>
  <img src="docs/media/demo_menu.png" width="30%" alt="Start menu" />
  <img src="docs/media/demo_flight_offers.png" width="30%" alt="Flight offers with prices (test mode)" />
  <img src="docs/media/demo_flight_pnr.png" width="30%" alt="Booking confirmation with PNR, test mode" />
</p>

### Restaurant discovery (OpenStreetMap)

![Restaurant discovery](docs/media/demo_restaurants.gif)

Discovery-only: it searches OpenStreetMap (Overpass + Nominatim) by cuisine and city, returns place
names with Google Maps links, and can set a reminder — it **never books** a restaurant.

<p align="center"><img src="docs/media/demo_restaurants.png" width="34%" alt="Restaurant results with map links" /></p>

## Getting started

### Requirements

- Windows / Linux / macOS
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you)
- Docker Desktop (Postgres, Redis, mock site, isolated browser)
- A Telegram bot token; optionally a Gemini API key and a Duffel **test** token for those features

### Setup

```bash
cp .env.example .env            # then fill in the values (tokens/keys yourself)
uv sync                         # creates .venv and installs everything
uv run playwright install chromium   # on Linux: --with-deps
# DB/Redis passwords: generated straight into .env, only names are printed
uv run python scripts/gen_secret.py POSTGRES_PASSWORD POSTGRES_APP_PASSWORD REDIS_PASSWORD --compose-urls
docker compose up -d postgres redis   # bound to 127.0.0.1, Redis requires a password
```

> No secret is ever echoed to the console. `.env`, `CLAUDE.local.md`, and session files are
> git-ignored and never leave your machine.

### Run locally

Bring up Postgres and Redis, apply the schema once (`uv run python -m app.db.migrate`), then open
four terminals in the project folder:

```bash
uv run uvicorn mock_site.main:app --port 8001                                   # 1) mock booking site
uv run python -m app.bot.main                                                   # 2) Telegram bot
uv run celery -A app.workers.celery_app worker --pool=solo --loglevel=info      # 3) monitor worker
uv run celery -A app.workers.celery_app beat --loglevel=info --schedule .run/celerybeat-schedule  # 4) scheduler
```

`--pool=solo` is required on Windows. Only one bot instance may poll at a time.
Mock site test account: `demo` / `demo123` (the OTP is printed in the mock site log).

### Run with Docker

Everything in containers — Postgres, Redis, isolated browser, mock site, migrations, bot, worker,
beat, and the internal API. Secrets come from `.env` via compose interpolation, never baked into
images.

```bash
docker compose --profile stack up -d --build        # migrate runs first, then the app
docker compose --profile stack ps                   # migrate "Exited (0)", the rest Up/healthy
docker compose --profile isolated run --rm isolation-check   # 8/8 PASS expected
docker compose --profile stack stop bot worker beat api      # stop the app, keep the data
```

> Stop the host-run bot first (only one poller). Never run `docker compose --profile … down`
> without naming services — it also removes Postgres and Redis. The internal API is on
> `http://127.0.0.1:8080/healthz`.

### Testing & quality

```bash
uv run ruff check . ; uv run ruff format --check .
uv run pytest                    # 372 offline tests, no network/keys needed
sh scripts/security.sh           # pip-audit + bandit + gitleaks (make security)
RUN_PG=1 uv run pytest tests/test_persistence.py          # + real Postgres
RUN_LIVE=1 uv run pytest -m live                          # hits real Telegram / Gemini (opt-in)
```

<details>
<summary><strong>More: monitoring internals, browsing modes, mock-site admin API</strong></summary>

### Monitoring

- Requests that found no slots (and where the user wants monitoring) are saved with status
  `monitoring_pending`. Beat scans every few seconds; the worker picks them up automatically.
- Each request is checked at most once per effective interval, plus 0–20% jitter; errors back off
  exponentially up to `monitor_max_backoff_seconds`.
- `MONITOR_MIN_INTERVAL_SECONDS` sets the interval. Outside `APP_ENV=local` it can never go below
  300 s; in local mode the floor is 10 s (`.env` uses 30 s for quick testing).
- The worker only **looks** for slots. When one appears it publishes a `slot_found` event to Redis;
  the bot notifies the user and offers [Confirm] [Reject] [Keep searching], booking only after
  Confirm. If the saved session expired, the bot asks the user to log in again, then continues.

### Browsing mode: Playwright or browser-use

- **Playwright** (default) drives `mock_site` with fixed selectors and makes **no LLM calls**.
- **browser-use** is an LLM-driven agent (Gemini) for sites without a dedicated adapter — used only
  when forced (`ADAPTER_MODE=browser_use` or `/mode`). It runs with a strict tool allowlist and hard
  caps on steps and LLM calls; when a cap is reached the run stops, nothing is booked, and the user
  is told. Passwords/OTPs/names reach it only via `sensitive_data` placeholders — the model never
  sees the values. The monitoring worker always uses Playwright, so periodic checks cost no LLM
  calls.

### Mock-site admin API (testing only)

The admin endpoints exist only when `APP_ENV=local` (otherwise 404) and require the `X-Admin-Token`
header (value = `ADMIN_TOKEN` in `.env`). Example (PowerShell uses `curl.exe`, not the alias):

```bash
ADMIN_TOKEN=$(grep -E '^ADMIN_TOKEN=' .env | cut -d= -f2-)
curl -H "X-Admin-Token: $ADMIN_TOKEN" http://localhost:8001/admin/slots
curl -X POST -H "X-Admin-Token: $ADMIN_TOKEN" "http://localhost:8001/admin/slots?service=visa&in_minutes=60"
curl -H "X-Admin-Token: $ADMIN_TOKEN" http://localhost:8001/admin/otp/demo
```

Logging in with a password in chat is **testing only** and is enforced to work only with
`mock_site`. Real sites would use `InteractiveLoginProvider`, where the user logs in themselves and
only the encrypted session is saved.

</details>

---

## License

Released under the [MIT License](LICENSE) © 2026 Eslam Abdelaziz. You're free to use, modify, and
distribute it; please keep the copyright and license notice.

---

<sub>Built as a portfolio project. Egyptian-Arabic bot UX; English codebase, commits, and docs.
Only `mock_site` is targeted — no real third-party site is integrated without an explicit, reviewed
decision.</sub>
