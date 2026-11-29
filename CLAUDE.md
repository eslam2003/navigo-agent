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

## Login / credentials (`app/agent/credentials.py`)
- The booking flow only needs "a valid session exists". How the session is obtained is up to a
  pluggable `CredentialProvider`, selected by `provider_for(site)`. Swapping providers never
  touches the graph or the coordinator.
- `ChatCredentialProvider` is for **testing only**, and the code restricts it to `allowed_sites =
  {"mock"}`.
  - It asks for the username, then the password, in separate messages.
  - The password message and the bot's password prompt are deleted before the login call. If
    deletion fails, the user is told.
  - The password is used for one `adapter.login()` call and never stored, logged, or put in
    graph state.
  - The user sees a test-mode warning once.
  - When the session expires, it asks again.
- `InteractiveLoginProvider` is a **stub** for real sites, with a TODO in its docstring.
  - The user logs in themselves in a headed browser, including OTP and CAPTCHA.
  - Afterwards only the encrypted `storage_state` is saved, so no password passes through our
    system.
  - It must be implemented before any real site is approved.
- Login happens outside LangGraph. The graph interrupts with `login_required`, and the
  coordinator drives the provider on the same live adapter (`AdapterRegistry`). The coordinator
  then resumes the graph with `"session_ready"`. Graph checkpoints never contain credentials, and
  a test asserts this.

## Booking flow (Phase 4)
- `app/agent/graph.py` holds the LangGraph state machine. Every user decision is an
  `interrupt()`: `login_required`, `confirm_slot`, `confirm_payment`. Nodes re-run on resume, so
  they must stay idempotent:
  - `book` checks the `BookingLedger` key `(user, service, slot)` first.
  - `book` stops for payment BEFORE it submits the form.
- `app/agent/runner.py` provides `BookingRunner.resume(task, value, expect=…)`. It returns None
  when the task isn't waiting for that interrupt, which is how double button presses are handled.
- `app/bot/booking.py` holds `BookingCoordinator`, which is Telegram-agnostic. It talks to the
  `Notifier` protocol, and `app/bot/notifier.py` provides the aiogram implementation.
- Finalization is idempotent: `RequestStore.create_or_get` dedupes an active request with the
  same `(user, site, service, dates, time)`.
- Monitoring isn't live yet. Requests wait in status `monitoring_pending`, and Phase 5 must pick
  them up automatically. User texts must say "saved, monitoring starts once enabled", never
  "you're registered in monitoring".
- Language: the first contact uses Telegram `language_code`. After that the bot follows the
  language the user writes in. Commands are localized.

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
- [x] Phase 4: LangGraph flow with confirmation buttons, chat login, idempotent requests
  - In-memory stores (requests, ledger, checkpointer, conversations) move to Postgres in
    Phase 7.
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
- `uv run` sometimes fails with "permission denied" or is very slow, probably antivirus
  scanning. Use `.venv/Scripts/python.exe -m pytest` and `.venv/Scripts/ruff.exe` directly.
- In Bash, heredocs piped to python garble non-ASCII text. Edit Arabic text with the Edit tool.
- Only one bot instance may poll at a time. Stop the old `python -m app.bot.main` before
  starting a new one.
