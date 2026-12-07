# NaviGo Agent — AI Booking Assistant

A Telegram bot (`@NaviGoAgentXBot`) backed by a hybrid web-automation agent. The user writes a
request in natural language ("book the nearest slot for service X; if none, monitor and notify
me"). The agent works out what the user wants, logs in with the user's own account, finds slots,
**asks for confirmation through Telegram buttons**, books the slot and reports back. If no slot is
free, it keeps checking within rate limits.

> Only the bundled `mock_site` is targeted. No real third-party site is used until the owner
> explicitly approves it.

## Rawdah reminder assistant

A separate helper around the user's **own manual** Rawdah (الروضة الشريفة) booking in the Nusuk
app. It **never contacts Nusuk** (no browser, no HTTP to any Nusuk host, no LLM) — it only
explains the official steps, links the app, and schedules Telegram reminders.

- `/rawdah` — how-to steps, app links, and a checklist. Natural language works too:
  "فكرني بكرة الساعة ٩ أحجز الروضة", or tell it your confirmed permit time
  ("ميعاد تصريحي بكرة ١٠") to be reminded a few hours and an hour before.
- `/myrawdah` — list and cancel your reminders.
- It refuses and never stores any secret data (password/OTP/passport/ID/visa).

Reminders are Fernet-encrypted in Redis and fired by the Celery worker (the `scan_reminders`
beat task) through the same event pipeline as monitoring. Config: `REMINDER_TIMEZONE`,
`REMINDER_PREVISIT_OFFSETS_HOURS`, `REMINDER_MAX_PER_USER`, `REMINDER_HORIZON_DAYS`,
`REMINDER_SCAN_SECONDS` (see `.env.example`).

### Why a reminder helper and not Nusuk automation

Automating Nusuk directly was investigated and deliberately **not** built. A controlled,
low-volume investigation ([docs/nusuk-investigation.md](docs/nusuk-investigation.md), reproducible
with [scripts/nusuk_probe.py](scripts/nusuk_probe.py)) showed that Nusuk's platform refuses every
automated browser (HTTP 406, code `01070019`) while the same machine succeeds without automation —
a deliberate anti-automation control, not a configuration bug. The project's own rules forbid
evading bot protection, so the conclusion was: **automation is not possible within the rules.**
The reminder assistant is the supported alternative — it helps the user book manually and never
contacts Nusuk.

## Restaurant discovery

`/restaurants` (or natural language like "مطاعم إيطالي في دبي") finds nearby restaurants and
offers a one-tap reminder to book a table yourself — discovery only, the bot never books.

> Restaurant discovery uses the free, keyless OpenStreetMap / Overpass service (no API key, no
> billing), which can be rate-limited or slow at busy times; the bot retries the primary and a
> fallback Overpass endpoint a few times and, if all are busy, asks you to try again in a minute.
> (Extra mirrors are configurable but off by default — the public ones surveyed were unusable
> without bypassing bot protection, which the project forbids.)

## Requirements

- Windows / Linux / macOS
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you)
- Docker Desktop (Postgres, Redis, mock site)

## Setup

```powershell
cp .env.example .env            # then fill in the values (tokens/keys yourself)
uv sync                         # creates .venv and installs everything
uv run playwright install chromium   # on Linux: --with-deps
# DB/Redis passwords: generated straight into .env, only names are printed
uv run python scripts/gen_secret.py POSTGRES_PASSWORD POSTGRES_APP_PASSWORD REDIS_PASSWORD --compose-urls
docker compose up -d postgres redis   # bound to 127.0.0.1, Redis requires a password
docker compose ps               # both should be "healthy"
```

## Run (local)

Postgres and Redis must be up (`docker compose up -d postgres redis`). Apply the schema once
(and after pulling schema changes): `uv run python -m app.db.migrate` (needs `DATABASE_ADMIN_URL`).
Then open four terminals in the project folder:

```powershell
uv run uvicorn mock_site.main:app --port 8001                          # 1) mock booking site
uv run python -m app.bot.main                                          # 2) Telegram bot
uv run celery -A app.workers.celery_app worker --pool=solo --loglevel=info   # 3) monitor worker
uv run celery -A app.workers.celery_app beat --loglevel=info --schedule .run/celerybeat-schedule  # 4) scheduler
```

`--pool=solo` is required on Windows. Only one bot instance may poll at a time.

### Monitoring

- Requests that found no slots, and where the user wants monitoring, are saved with status
  `monitoring_pending`. Beat runs a scan every few seconds, and the worker picks those requests
  up automatically.
- Each request is checked at most once per effective interval, plus 0–20% jitter. Errors back
  off exponentially, up to `monitor_max_backoff_seconds`.
- `MONITOR_MIN_INTERVAL_SECONDS` sets the interval. Outside `APP_ENV=local` it can never go
  below 300 s. In local mode the floor is 10 s, and `.env` uses 30 s for quick testing.
- The worker only **looks** for slots. When one appears, it publishes a `slot_found` event to
  Redis. The bot then sends a notification and re-runs the normal flow: it offers the slot with
  [Confirm] [Reject] [Keep searching], and books only after Confirm.
- If the saved session has expired, the bot asks the user to log in again and then continues.

Mock site test account: `demo` / `demo123`. The OTP is printed in the mock site log.

### Mock site admin API (testing only)

The admin endpoints exist only when `APP_ENV=local` (otherwise they return 404). They require
the `X-Admin-Token` header, whose value is `ADMIN_TOKEN` in `.env`. Load the token into your
shell first, then run any of the commands below.

**cmd.exe**

```bat
for /f "tokens=1,* delims==" %a in ('findstr /b "ADMIN_TOKEN=" .env') do set ADMIN_TOKEN=%b

curl -H "X-Admin-Token: %ADMIN_TOKEN%" http://localhost:8001/admin/otp/demo
curl -H "X-Admin-Token: %ADMIN_TOKEN%" http://localhost:8001/admin/slots
curl -X POST -H "X-Admin-Token: %ADMIN_TOKEN%" "http://localhost:8001/admin/slots?service=visa&in_minutes=60"
curl -X DELETE -H "X-Admin-Token: %ADMIN_TOKEN%" http://localhost:8001/admin/services/visa/slots
curl -X POST -H "X-Admin-Token: %ADMIN_TOKEN%" "http://localhost:8001/admin/captcha?enabled=true"
curl -X POST -H "X-Admin-Token: %ADMIN_TOKEN%" http://localhost:8001/admin/expire-sessions
curl -H "X-Admin-Token: %ADMIN_TOKEN%" http://localhost:8001/admin/bookings
```

(Inside a `.bat` file, write `%%a` / `%%b` instead of `%a` / `%b`.)

**PowerShell**: use `curl.exe`, not `curl`, which is an alias for `Invoke-WebRequest`.

```powershell
$env:ADMIN_TOKEN = (Select-String -Path .env -Pattern '^ADMIN_TOKEN=(.+)$').Matches[0].Groups[1].Value

curl.exe -H "X-Admin-Token: $env:ADMIN_TOKEN" http://localhost:8001/admin/otp/demo
curl.exe -H "X-Admin-Token: $env:ADMIN_TOKEN" http://localhost:8001/admin/slots
curl.exe -X POST -H "X-Admin-Token: $env:ADMIN_TOKEN" "http://localhost:8001/admin/slots?service=visa&in_minutes=60"
curl.exe -X DELETE -H "X-Admin-Token: $env:ADMIN_TOKEN" http://localhost:8001/admin/services/visa/slots
curl.exe -X POST -H "X-Admin-Token: $env:ADMIN_TOKEN" "http://localhost:8001/admin/captcha?enabled=true"
curl.exe -X POST -H "X-Admin-Token: $env:ADMIN_TOKEN" http://localhost:8001/admin/expire-sessions
curl.exe -H "X-Admin-Token: $env:ADMIN_TOKEN" http://localhost:8001/admin/bookings
```

Logging in with a password in chat is for **testing only** and is enforced to work only with
`mock_site`. Real sites will use `InteractiveLoginProvider`, where the user logs in themselves.

### Browsing mode: Playwright or browser-use

- **Playwright** (default) drives `mock_site` with fixed selectors and makes no LLM calls.
- **browser-use** is an LLM-driven agent (Gemini) for sites without a dedicated adapter. Use it
  only when forced: set `ADAPTER_MODE=browser_use`, or send `/mode` in the bot (per user).
- Each booking run is capped by `BROWSER_USE_MAX_STEPS` (15) and `BROWSER_USE_MAX_LLM_CALLS`
  (18), plus `BROWSER_USE_TASK_MAX_STEPS` (6) per task. When a cap is reached, the run stops,
  nothing is booked, and the user is told.
- Calls and tokens are logged per task and per run (`browser-use run finished: …`).
- The monitoring worker always uses Playwright, so periodic checks cost no LLM calls.
- Passwords, OTPs and names reach the browser through browser-use `sensitive_data`. The model
  only sees placeholders.

## Run (Docker, Phase 8)

Everything in containers: Postgres, Redis, isolated browser, mock site, migrations, bot,
worker, beat and the internal API. Secrets come from `.env` (compose interpolation only, never
baked into images).

```powershell
docker compose --profile stack up -d --build        # migrate runs first, then the app
docker compose --profile stack ps                   # migrate "Exited (0)", the rest Up/healthy
docker compose --profile stack logs -f bot
docker compose --profile isolated run --rm isolation-check   # 8/8 PASS expected
docker compose --profile stack stop bot worker beat api      # stop the app, keep the data
```

Stop the host-run bot first: only one bot may poll. Never run `docker compose --profile … down`
without naming services: it also removes postgres and redis (the named volumes `pgdata`,
`redisdata` and `sessions` keep the data, but the services go away). The internal API is on
`http://127.0.0.1:8080/healthz`. Browser sessions live in the `sessions` volume, separate from the
host's `storage_states/`, so the first booking in Docker asks for login again.

## Quality

```powershell
uv run ruff check . ; uv run ruff format --check .
uv run pytest                    # offline tests
$env:RUN_PG=1; uv run pytest tests/test_persistence.py   # + real Postgres
sh scripts/security.sh           # pip-audit + bandit + gitleaks (make security)
$env:RUN_LIVE=1; uv run pytest -m live   # hits real Telegram / Gemini
# live browser-use run (spends ~6-9 Gemini calls, capped): also needs RUN_BROWSER_USE_LIVE=1
$env:RUN_LIVE=1; $env:RUN_BROWSER_USE_LIVE=1; uv run pytest -s tests/test_browser_use_live.py
```
