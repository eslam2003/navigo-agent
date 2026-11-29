# NaviGo Agent — AI Booking Assistant

A Telegram bot (`@NaviGoAgentXBot`) backed by a hybrid web-automation agent. The user writes a
request in natural language ("book the nearest slot for service X; if none, monitor and notify
me"). The agent works out what the user wants, logs in with the user's own account, finds slots,
**asks for confirmation through Telegram buttons**, books the slot and reports back. If no slot is
free, it keeps checking within rate limits.

> Only the bundled `mock_site` is targeted. No real third-party site is used until the owner
> explicitly approves it.

## Requirements

- Windows / Linux / macOS
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you)
- Docker Desktop (Postgres, Redis, mock site)

## Setup

```powershell
cp .env.example .env            # then fill in the values
uv sync                         # creates .venv and installs everything
uv run playwright install chromium   # on Linux: --with-deps
docker compose up -d postgres redis
docker compose ps               # both should be "healthy"
```

## Run (local)

Use two terminals:

```powershell
uv run uvicorn mock_site.main:app --port 8001   # 1) mock booking site (admin token: admin)
uv run python -m app.bot.main                   # 2) Telegram bot (long polling)
```

Mock site test account: `demo` / `demo123`. The OTP is printed in the mock site log, and you can
also read it from the admin API:

```powershell
curl -H "X-Admin-Token: admin" http://localhost:8001/admin/otp/demo
curl -H "X-Admin-Token: admin" -H "Content-Type: application/json" `
     -d '{"service":"visa","in_minutes":120}' http://localhost:8001/admin/slots
```

Logging in with a password in chat is for **testing only** and is enforced to work only with
`mock_site`. Real sites will use `InteractiveLoginProvider`, where the user logs in themselves.

## Quality

```powershell
uv run ruff check . ; uv run ruff format --check .
uv run pytest                    # offline tests
$env:RUN_LIVE=1; uv run pytest -m live   # hits real Telegram / Gemini
```
