# CLAUDE.md — NaviGo Agent

Guidance for working in this repository. Machine-specific paths, incident history and operational
secrets are intentionally kept out of this file; the maintainer holds those in a local, untracked
`CLAUDE.local.md`.

> **Scope:** NaviGo is a portfolio project. It targets only its bundled `mock_site`. No real
> third-party site is integrated.

## Communication
- User-facing bot text is Egyptian Arabic (colloquial, never MSA), authored by hand in
  `app/bot/texts.py` — never written by the LLM.
- Code, comments, commits and docs are in English.

## Hard rules
1. **OTP / CAPTCHA are always done by the user.** The system never solves or bypasses CAPTCHA or
   anti-bot protection; it pauses and asks the user.
2. **No plaintext passwords are stored anywhere.** Browser `storage_state` is Fernet-encrypted at
   rest; so are Redis request/reminder values and sensitive DB fields.
3. **Monitoring respects a minimum interval**, plus jitter and exponential backoff.
4. **Duplicate bookings are prevented** by an idempotency key `(user, service, slot)`.
5. **Only `mock_site` is targeted**, enforced by `ALLOWED_SITE_HOSTS`. No real site is added
   without an explicit, documented decision and a per-site terms/consent review.
6. **Booking and payment require a Telegram button press.** The LLM only parses intent and plans;
   it never books or pays on its own.

## Secrets & data protection
- Secrets are read only through `app.core.config.get_settings()` as `SecretStr`, and never logged
  (a redaction filter is installed in `app.core.logging`).
- Encryption at rest uses a Fernet key ring (`app.core.crypto`, `MultiFernet`) to allow rotation.
- Session files are named by a **hash of the user id** (`SESSION_ID_SALT`), so no personal
  identifier appears in any path. File contents are encrypted.
- A pre-commit hook scans staged changes and history for secrets (custom check + gitleaks).
- The audit log (`app.core.audit`) records who did what, with ids only — no message text, no
  secrets.
- `/deletemydata` wipes a user's requests, reminders, sessions, conversation, prefs, graph
  checkpoints and ledger entries, leaving only an audit line.

## Architecture
- **`app/core`** — config, logging, crypto, rate limiting, startup checks.
- **`app/bot`** — aiogram handlers, keyboards, the booking coordinator (Telegram-agnostic via a
  `Notifier` protocol), and the Rawdah reminder assistant.
- **`app/agent`** — the LLM layer (intent parsing), the LangGraph booking flow, credential
  providers, the request/reminder stores and a deterministic date/time parser.
- **`app/adapters`** — the `SiteAdapter` interface plus a deterministic Playwright adapter and a
  browser-use adapter (both target `mock_site`).
- **`app/workers`** — the Celery app and the monitoring + reminder scan tasks.
- **`app/db`** — SQLAlchemy models, migrations, the Postgres ledger, the encrypted LangGraph
  checkpointer and the audit sink.
- **`app/api`** — a hardened FastAPI service (currently a health endpoint + security middleware).
- **`app/browser_launcher`** — a CDP proxy that runs browsers in an isolated, internet-less
  container.
- **`mock_site/`** — a fake booking site used for all development and tests.

## Booking flow
- `app/agent/graph.py` is a LangGraph state machine. Every user decision is an `interrupt()`
  (`login_required`, `confirm_slot`, `confirm_payment`). Nodes are idempotent so they can re-run
  on resume: `book` checks the ledger first and stops for payment **before** submitting.
- Login happens outside the graph, driven by a pluggable `CredentialProvider` selected per site.
  Checkpoints never contain credentials (asserted by a test).
- `ChatCredentialProvider` is **test-only** (restricted to `mock`): it collects a password for a
  single login call, deletes the message, and never stores or logs the value.
- `InteractiveLoginProvider` is a documented stub for real sites: the user would log in themselves
  in a headed browser and only the encrypted session would be saved. It must be implemented before
  any real site.

## Monitoring
- A Celery worker periodically checks monitored requests (never books), honoring the minimum
  interval, jitter and backoff. When a matching slot appears it publishes an event; the bot runs
  the normal confirm-then-book flow under a per-user lock.
- Reply language is persisted per user (`/lang ar|en|auto`).

## Rawdah reminder assistant
- A helper **around** the user's own manual booking in an external app. It **never** contacts that
  app: no browser, no adapter, no HTTP to its hosts, and **no LLM** (all detection is deterministic
  regex plus a small date/time parser). A test asserts the feature contains no such host or network
  code.
- `/rawdah` shows the official steps, app links and a checklist; `/myrawdah` lists and cancels
  reminders. Natural language works too.
- Two reminder kinds: a one-off time, and "pre-visit" reminders that fire a few hours and then an
  hour before a user-stated appointment time.
- Reminders are Fernet-encrypted in Redis and delivered by a worker scan task through the same
  event pipeline as monitoring. The bot refuses and never stores any secret data
  (password/OTP/passport/ID/visa).

## Persistence
- `PERSISTENCE=postgres` keeps graph checkpoints, the booking ledger and the audit trail in
  Postgres so a pending confirmation survives a restart; `memory` is for tests/quick runs.
- The app connects as a least-privilege DML-only role; a separate owner role runs migrations.
  `audit_log` is append-only. Checkpoint blobs and the booking JSON are encrypted.

## Security hardening
- Bot access is allow-listed with admin approval, per-user rate limiting and input validation.
- Prompt-injection defenses: untrusted text is fenced, the intent schema is strict, and agent
  claims are cross-checked against the page (e.g. a payment claim must match a deterministic fee
  check).
- Browsers can run in an isolated container with no internet; a network-level guard aborts any
  request to a non-allowlisted host.
- Dependency and code scanning via `make security` (pip-audit + bandit + gitleaks).
- The threat model and runbooks live in `SECURITY.md`.

## Research note: external site automation
An investigation (`docs/nusuk-investigation.md`) evaluated automating a real government booking
platform. It found the platform deliberately refuses automated browsers, while the same machine
succeeds without automation. Because the project's rules forbid evading bot protection, the
conclusion was that **automation is not possible within the rules**, and no adapter was built. The
reminder assistant is the supported alternative.

## Conventions
- Python 3.12 via `uv` (`uv add` / `uv sync`; never pip).
- Async throughout (aiogram, SQLAlchemy async, Playwright async).
- `uv run ruff check . && uv run ruff format .` (line length 100).
- `uv run pytest`. Live tests run only with `RUN_LIVE=1`.
- After each change: ruff, then tests, then fix, then commit.

## Status
Phases 0–8 are complete: scaffolding/secrets, mock site, Playwright adapter + encrypted sessions,
the LangGraph flow with confirmation buttons, Celery monitoring, the browser-use adapter, security
hardening, Postgres persistence, and full Dockerization — plus the Rawdah reminder assistant.
