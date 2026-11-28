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

## Run

Run commands for each component are added as the phases land. See the status section in `CLAUDE.md`.

## Quality

```powershell
uv run ruff check . ; uv run ruff format --check .
uv run pytest                    # offline tests
$env:RUN_LIVE=1; uv run pytest -m live   # hits real Telegram / Gemini
```
