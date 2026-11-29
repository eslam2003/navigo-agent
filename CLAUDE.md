# CLAUDE.md — NaviGo Agent

## Communication
- Talk to the owner in Egyptian Arabic. Code, comments, commits and docs are in English.

## Hard rules (never violate)
1. OTP / CAPTCHA are always done by the user. Never solve or bypass CAPTCHA or anti-bot
   protection; pause and ask the user in Telegram.
2. No plaintext passwords stored anywhere. Playwright `storage_state` is Fernet-encrypted at rest.
3. Monitoring respects `MONITOR_MIN_INTERVAL_SECONDS`, plus jitter and backoff.
4. Duplicate bookings are prevented by an idempotency key `(user, service, slot)`.
5. Only `mock_site` is targeted. No real third-party site (including Nusuk) until the owner
   explicitly approves it. Enforced by `ALLOWED_SITE_HOSTS`.
6. Booking and payment require the user to press a Telegram inline button. The LLM only parses
   intent and plans.

## Secrets
- Read secrets only through `app.core.config.get_settings()`. They are `SecretStr` values; call
  `.get_secret_value()` only at the point of use.
- Never print or log secrets. `app.core.logging.setup_logging()` installs a redaction filter, and
  httpx logging is set to WARNING because Telegram URLs contain the token.
- Tests use fake values (see `tests/conftest.py`). Never paste real tokens into tests or docs.
- Pre-commit hook `scripts/check_secrets.py` blocks commits that contain `.env` secret values.
  Enable it with `git config core.hooksPath .githooks`.

## Conventions
- Python 3.12 via uv. Use `uv add` and `uv sync`; never pip.
- Async everywhere (aiogram, SQLAlchemy async, Playwright async).
- Ruff: `uv run ruff check . && uv run ruff format .`. Line length is 100.
- Tests: `uv run pytest`. `@pytest.mark.live` tests run only with `RUN_LIVE=1`.
- Windows: Celery runs with `--pool=solo`.
- After each phase: ruff, then tests, then fix, then commit.

## Layout
- `app/core`: config, logging, crypto, rate limiting
- `app/bot`: aiogram handlers and keyboards
- `app/api`: FastAPI service
- `app/agent`: LLM layer and the LangGraph flow
- `app/adapters`: `SiteAdapter` interface, the Playwright adapter and the browser-use adapter
- `app/workers`: Celery app and monitoring tasks
- `app/db`: SQLAlchemy models and session
- `mock_site/`: fake booking site for development
- `migrations/`: Alembic

## Status
- [x] Phase 0: scaffolding, secrets, env, docker-compose
- [x] Phase 1: mock_site (`uv run uvicorn mock_site.main:app --port 8001`, admin token `admin`)
- [x] Phase 2: bot and Gemini intent parsing (`uv run python -m app.bot.main`)
  - Conversation memory per user (30 min, `app/agent/conversation.py`). Dialogue logic lives
    in `app/bot/dialogue.py`. All texts are in `app/bot/texts.py`: Egyptian Arabic, never MSA,
    never LLM-written.
- [x] Phase 3: Playwright adapter (`app/adapters/mock_playwright.py`) and Fernet session store
- [ ] Phase 4: LangGraph flow with confirmation buttons
- [ ] Phase 5: Celery monitoring
- [ ] Phase 6: browser-use adapter
- [ ] Phase 7: DB persistence, idempotency, audit log
- [ ] Phase 8: full Dockerization

## Known issues
- As of 2026-11-28, `gemini-3.8-flash` (and 3.5 to 3.7) often return 503 or time out, while
  `gemini-3.5-flash-lite` answers. The provider retries each model 2 times, then moves to
  `GEMINI_FALLBACK_MODELS`. A circuit breaker skips a failed model for 10 minutes. If every model is
  down, `heuristic_parse` keeps the bot usable.
- Git commits: on Windows, use the Bash tool with a heredoc. PowerShell 5.1 does not pipe
  here-strings to `git commit -F -`.
- Docker Desktop is installed per-user at `%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin`.
  In the agent's PowerShell tool, `docker compose` and some process cmdlets fail with
  "Access is denied". Run them from the Bash tool instead.
- Chromium: `uv run playwright install chromium` must show "downloaded to …". A stale
  `ms-playwright\__dirlock` once made it exit 0 without installing anything.
- Only one bot instance may poll at a time. Stop the old `python -m app.bot.main` before
  starting a new one.
