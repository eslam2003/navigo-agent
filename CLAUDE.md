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
   - Nusuk was approved for the owner's personal use only, then **stopped** on 2026-12-02: it
     refuses automated browsers (HTTP 406, code `01070019`). See `docs/nusuk-investigation.md`
     and SECURITY.md 5.8.
   - Never add stealth or anti-detection, never attach to a real browser profile, and never
     call its private APIs to get around this.
   - Diagnostics: `scripts/nusuk_probe.py` (low volume). `scripts/redact_recording.py` cleans
     codegen and HAR output before anyone reads it. Raw recordings stay outside the repo.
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
- Never ask the owner to paste a secret, and never echo one. Generate secrets with
  `scripts/gen_secret.py`: it writes into `.env` and prints only the names. Use
  `scripts/check_revoked.py` to verify a rotation; it reads the old value through a hidden
  prompt.
- `DATABASE_URL`, `DATABASE_ADMIN_URL` and `REDIS_URL` contain passwords, so they are
  `SecretStr`.
  - The app uses `navigo_app` (DML only). The owner role `booking` is for migrations only.
  - Role setup lives in `docker/postgres/init/10-app-role.sh` and is idempotent. Re-run it
    after rotating a password with
    `MSYS_NO_PATHCONV=1 docker compose exec -T postgres sh /docker-entrypoint-initdb.d/10-app-role.sh`.
- The pre-commit hook runs `check_secrets.py` (exact `.env` values) and gitleaks (`.tools/bin`, install
  with `scripts/install_gitleaks.py`, pinned SHA-256). History check: `check_secrets.py --history`.
- Encryption keys: a ring `ENCRYPTION_KEYS=new,old` or `ENCRYPTION_KEYS_FILE` (MultiFernet).
  `python -m app.core.crypto status|rotate`.
- Production refuses to start while a configured secret matches `security/leaked_fingerprints.json`
  (`app.core.startup`). Incident 2026-11-28 is OPEN (owner's decision: rotate at the end of the
  project); in dev it only logs a warning.
- Isolated browsers: set `BROWSER_LAUNCHER_URL`/`BROWSER_LAUNCHER_TOKEN` and both adapters attach to
  per-run browsers in the `browser` container (CDP via the launcher proxy). Verify with
  `docker compose --profile isolated run --rm isolation-check`. Without it, Chromium runs locally (dev).
  `.dockerignore` keeps `.env`/sessions out of images; `security/` MUST be in the app image
  (production fails closed without the leak registry).
- The threat model, incident runbooks and incident log are in `SECURITY.md`. Keep its
  `[done]/[planned]/[residual]` tags current.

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
- Requests that need monitoring get status `monitoring_pending`. The worker picks them up
  automatically (Phase 5).

## Monitoring (Phase 5)
- `RedisRequestStore` is the request store shared by the bot and the Celery workers. Changes go
  through `update()`, or through `update_if(id, allowed_statuses, …)` when another process may
  race. Never mutate a `BookingRequest` you got from the store and expect it to persist.
- `app/workers/monitor.py` holds `MonitorService`:
  - `due()` promotes `monitoring_pending` to `monitoring` and returns requests whose
    `next_check_at` has passed.
  - `check_request` opens a headless adapter with the encrypted session, checks it once, then
    closes it.
- Scheduling: `next_delay()` = interval × 2^failures, capped, plus 0–20% jitter. It is never
  below `Settings.monitor_interval_seconds`, which has a floor of 300 s outside `APP_ENV=local`.
- The worker never books. It publishes `slot_found` or `login_needed` to the Redis list
  `navigo:events`. The bot (`consume_events`, then `coordinator.handle_event`, under the user
  lock) re-runs the flow with a new LangGraph thread (`request.run += 1`, `task_id` =
  `{id}-{run}`). Inline buttons carry the **request id**, not the task id.
- `celery_app.py`: beat runs `scan_monitoring` every `max(5, min(30, interval/6))` seconds. A
  Redis lock prevents overlapping scans.
- Language (`app/agent/prefs.py`, Redis `UserPrefs`, survives restarts): manual `/lang ar|en`
  wins, then the language just written, then the language last written, then Telegram
  `language_code` on first contact. Commands and buttons follow it. `/lang auto` resets.
- After a booking: the request becomes `booked` (with `booked_at`, `booked_slot`), so the worker
  never picks it again. Other monitored requests of the same user for the same site+service are
  set to `superseded` (via `update_if`) and the user is told. `/status` lists active requests
  plus bookings from the last 24 h with their reference.
- `BookingRequest.from_json` ignores unknown fields (mixed versions don't crash), but after
  changing the model still restart the bot AND the worker.

## Rawdah reminder assistant
- A helper AROUND the user's own manual Rawdah booking in the Nusuk app. It **never contacts
  Nusuk**: no browser, no adapter, no HTTP to any Nusuk host, and **no LLM** (all detection is
  deterministic regex + `app/agent/when.py`). A test (`tests/test_rawdah.py`) asserts the feature
  files reference no Nusuk host and import no network/adapter code.
- Commands: `/rawdah` (how-to steps + app links + checklist, from `docs/nusuk-investigation.md`),
  `/myrawdah` (list + cancel buttons). Natural language also works ("فكرني بكرة الساعة ٩ أحجز
  الروضة", "ميعاد تصريحي بكرة ١٠"). `app/bot/rawdah.py` routes these in `handlers.on_text` BEFORE
  the booking dialogue/LLM.
- Two reminder kinds (`app/agent/reminders.py`): `once` (a single time the user picks) and
  `previsit` (once the user states their confirmed permit time, reminders fire at
  `REMINDER_PREVISIT_OFFSETS_HOURS` before it, default 3 h then 1 h).
- Times are parsed in `REMINDER_TIMEZONE` (default `Africa/Cairo`) and stored as epochs.
- Storage is Redis, **Fernet-encrypted at rest** (chat id + the user's note), shared with the
  worker, same TTL/`/deletemydata`/audit rules as other personal data. Audit events:
  `rawdah_reminder_set|cancelled|delivered`, `rawdah_personal_data_refused`.
- Delivery reuses the monitoring pipeline: the worker beat task `scan_reminders`
  (`app/workers/reminders.py`, every `REMINDER_SCAN_SECONDS`) publishes `reminder_due` on
  `navigo:events`; the bot consumer routes it to `RawdahAssistant.deliver`. Firing is
  at-most-once per stage (a duplicate message is worse than a missed one here).
- The bot **refuses** any message containing secret data (password/OTP/passport/ID/visa markers)
  and does not store it — anywhere, not only in Rawdah context.
- Nusuk itself stays blocked (see rule 5). This feature does not change `ALLOWED_SITE_HOSTS`.

## Persistence (Phase 7)
- `PERSISTENCE=postgres` (default) or `memory` (tests, quick runs). With postgres the bot keeps
  graph checkpoints, the booking ledger and the audit trail in Postgres, so a confirmation that
  is still waiting survives a bot restart. After a restart the registry builds a new adapter
  from the encrypted session.
- Schema: `uv run python -m app.db.migrate` (idempotent). It uses `DATABASE_ADMIN_URL` (owner
  role) and runs:
  - Alembic (`migrations/`, tables `bookings` and `audit_log`);
  - LangGraph's checkpoint migrations;
  - the grants. `navigo_app` has DML only; `audit_log` is append-only (no UPDATE), and
    `alembic_version`/`checkpoint_migrations` are read-only.
  - Run it after pulling schema changes. New migration: `alembic revision -m ...` (never
    autogenerate against a live DB with the app role).
- `app/db/ledger.py` `PgBookingLedger`: async, the same interface as the in-memory
  `BookingLedger` (protocol `Ledger`). The primary key decides claim races. A claim older than
  `LEDGER_CLAIM_TTL_SECONDS` (900) counts as abandoned and can be taken over. The booking JSON is
  Fernet-encrypted.
- `app/db/checkpoint.py`: `AsyncPostgresSaver` with `EncryptedSerializer(FernetCipher)` (key
  ring), so checkpoint blobs never hold plaintext names.
  - psycopg async cannot run on Windows' Proactor loop (Playwright needs Proactor). The saver
    therefore lives on a private SelectorEventLoop thread, and `ThreadLoopSaver` forwards calls
    to it. This is the same on Linux.
  - `libpq_url()` maps `localhost` to `127.0.0.1`. Otherwise psycopg tries `::1` first and
    hangs for the whole `connect_timeout` (10 s per connect).
- Audit: `audit()` also pushes to the Redis outbox `navigo:audit:outbox`. The bot task
  `run_audit_sink` drains it into `audit_log` (at-least-once) every 5 s and purges rows older
  than `AUDIT_RETENTION_DAYS` (365). If Postgres is down, entries wait in Redis (cap 100k).
- Requests stay in Redis (encrypted, shared with the worker). Conversations stay in memory
  (30 min, never on disk), by design.
- Tests: `tests/test_persistence.py` runs offline on SQLite. Postgres tests run with
  `RUN_PG=1` (they use the real `.env` URLs and clean up after themselves).

## Docker stack (Phase 8)
- `docker compose --profile stack up -d --build` runs everything. `migrate` (owner role, one-shot)
  runs first, then `bot`, `worker`, `beat` and `api`, with `browser` and `mock_site` from part 4.
  The image is `navigo-app:2` (`docker/app/Dockerfile`, with `PYTHONPATH=/app` and `libatomic1`
  for Playwright's Node driver). The browser image is `navigo-browser:1`.
- Each service gets only the env it needs (`x-app-env`). `DATABASE_URL`/`REDIS_URL` are built in
  compose from the passwords with the container hosts `postgres`/`redis`; the `.env` URLs (localhost)
  are for host-run dev.
- Hardening on every app service: `read_only`, tmpfs `/tmp`, `cap_drop: ALL`,
  `no-new-privileges`, non-root (`navigo` uid 10001), memory limits. Redis also runs as `redis`
  with the named volume `redisdata` (`save 60 1`).
- Networks: `bot`/`worker` are on `default` + `browsernet` (the launcher and mock_site). `browser`
  and `mock_site` are only on the internal `browsernet`. Postgres, Redis and the API publish on
  127.0.0.1 only.
- Volumes: `pgdata`, `redisdata`, `sessions` (encrypted storage_state; separate from the host
  `storage_states/`).
- Digests: base images are pinned by digest. When a tag changes, update the tag and the digest
  together. `docker/browser/requirements.txt` is the Playwright package (with hashes) taken from
  `uv.lock`; regenerate it when playwright is upgraded.
- Never run `docker compose --profile X down` without naming services: it removes postgres and
  redis too. On 2026-11-29 this happened, and Redis data survived only because it was copied
  out of the old anonymous volume. Use `stop <services>`.
- Host-run dev and the Docker bot must not run at the same time (one poller).

## browser-use adapter (Phase 6)
- `app/adapters/browser_use_adapter.py` targets browser-use **0.13.14** (pinned).
  - Do NOT upgrade to 1.x. Its only agent action is `python`: model-written code that runs on
    this machine and cannot be disabled. A test fails if 1.x is installed.
  - 0.13 has an action registry. `build_tools()` keeps an allowlist (`ALLOWED_ACTIONS`:
    navigate, click, input, scroll, read actions, done) and raises if anything else is
    registered.
  - These are never allowed (`FORBIDDEN_ACTIONS`): evaluate (JS), file read and write, upload,
    web search, extract, and screenshot/PDF.
- Hybrid design. We launch our own Chromium with Playwright: a persistent context in a temp dir,
  started with `--remote-debugging-port=0`. Cookies come from the encrypted `storage_state` and
  are exported back when we finish.
  - A Playwright `route` aborts every request to a host that is not allowlisted. This is a
    network-level guard. browser-use attaches with `BrowserSession(cdp_url=…, keep_alive=True,
    allowed_domains=…)`.
  - Deterministic code (no LLM) handles: CAPTCHA detection and screenshots, "no cookies, so not
    logged in", and the logged-in state after login/OTP.
  - It also handles fee detection (`_detect_fee`: a checkbox label with a price). It returns
    (amount, currency), `NO_FEE`, or None when inconclusive (redirect or login form), and
    costs 0 LLM calls.
  - An agent `payment_required` claim that contradicts `NO_FEE`, or names no price, raises
    `AdapterError`. It is never trusted, and nothing is paid.
  - The payment stop is cached per slot, because the graph re-runs `book` on resume.
- Secrets (username, password, OTP, full name) go only through `sensitive_data` as
  `<secret>name</secret>` placeholders. A test asserts that the model never sees the values.
- `LimitedChatModel` wraps `ChatGoogle`, whose own retries are off.
  - Every request goes through the process-wide limiter (`app.agent.llm.get_limiter`, which
    intent parsing shares).
  - A 429 means cool-down and wait (`with_retry`).
  - The budget is charged BEFORE each request (a hard call cap), and tokens are counted.
- Budget: one `LLMBudget` per adapter, which means one per booking run.
  - Each task gets min(`BROWSER_USE_TASK_MAX_STEPS`, what is left).
  - When the budget is used up, `LLMBudgetExceeded` is raised, then `failed/llm_budget`, and
    the chat sends `llm_budget_reached`.
- Extra calls are turned off: judge, planning, message compaction, key verification and the
  extract LLM. `flash_mode`, no vision, and `directly_open_url` (the task URL opens with 0
  calls). Telemetry, cloud sync and the version check are off.
- Selection: `/mode` (per user), then `ADAPTER_MODE` (default `playwright`). The worker always
  uses Playwright.
- Tests:
  - Offline, `tests/test_browser_use.py` drives the REAL browser-use against mock_site with a
    scripted chat model, at 0 LLM calls.
  - Live needs `RUN_LIVE=1` and `RUN_BROWSER_USE_LIVE=1`.
- Live run 2026-11-29 (once, `gemini-3.5-flash-lite`): 6 calls, 9,603 input / 950 output
  tokens, 45 s in browser-use (60 s wall). Session check and slot list were correct.
  - It did not book: the model claimed `payment_required` on the free form. That is fixed by
    the deterministic `NO_FEE` and by rejecting unverified claims.
  - Second live run, 2026-11-29 (once): **booked**. 5 calls, 7,664 input / 635 output tokens,
    44 s (56 s wall). Session check, slot list and booking were all correct.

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
- [x] Phase 1: mock_site (`uv run uvicorn mock_site.main:app --port 8001`)
  - The admin API exists only when `APP_ENV=local`; otherwise it returns 404. It requires the
    `X-Admin-Token` header, whose value is `ADMIN_TOKEN` in `.env`. Tests use
    `test-admin-token` (see `tests/conftest.py`).
  - Raw site strings never reach the user. Adapters parse what is needed (for example
    `parse_money`) and the texts in `app/bot/texts.py` render it.
- [x] Phase 2: bot and Gemini intent parsing (`uv run python -m app.bot.main`)
  - Conversation memory per user (30 min, `app/agent/conversation.py`). Dialogue logic lives
    in `app/bot/dialogue.py`. All texts are in `app/bot/texts.py`: Egyptian Arabic, never MSA,
    never LLM-written.
- [x] Phase 3: Playwright adapter (`app/adapters/mock_playwright.py`) and Fernet session store
- [x] Phase 4: LangGraph flow with confirmation buttons, chat login, idempotent requests
- [x] Phase 5: Celery monitoring (worker + beat, Redis-shared requests, worker→bot events)
- [x] After Phase 5: reply language persisted per user + `/lang`. A booked request leaves
  monitoring, and same-service siblings become `superseded`. `/status` shows recent bookings.
- [x] Phase 6: browser-use adapter (0.13.14 with an action allowlist). The live run booked
  with 5 Gemini calls.
- [x] Security hardening, parts 0–7 (see SECURITY.md; VPS checklist items stay open there). Part 0 (threat model) and part 5 (infra: 127.0.0.1,
  passwords, Redis requirepass, least-privilege DB role, hardened FastAPI) are done.
  Part 2 (bot access: allowlist + /approve /revoke /users, rate limit, max active requests,
  input validation, `app/bot/access.py`) is done. Its code waits for the owner to set
  `ADMIN_USER_IDS` in `.env` (done; owner verified the ID). Part 1 (gitleaks hook + history scan,
  key ring) is done. Part 3 (prompt injection: fenced untrusted text, strict intent schema,
  agent claims cross-checked against the page) is done. Part 4 (isolated browser container +
  launcher with a CDP proxy, `app/browser_launcher`, `app/adapters/remote_browser.py`, compose
  profile `isolated`, internal network with no internet) is done. Part 6 (encrypted Redis
  values + TTLs, audit log `app/core/audit.py`, wider log redaction incl. Celery,
  `/deletemydata`) is done. Part 7 (dependency and code scanning: `make security` /
  `sh scripts/security.sh` = pip-audit + bandit MEDIUM+ + gitleaks history) is done.
  - browser-use 0.13.14 pins vulnerable anyio/mcp/pillow/pypdf; `[tool.uv]
    override-dependencies` in `pyproject.toml` lifts them. Re-check if browser-use changes.
  - bandit false positives: `# nosec <id>` on the flagged line, the reason on the line above
    (bandit reads every word after `nosec` as a test id).
- [x] Phase 7: DB persistence, idempotency, audit log (see "Persistence (Phase 7)")
- [x] Phase 8: full Dockerization (see "Docker stack (Phase 8)")

## Machine / paths (since 2026-11-29)
- The project lives at `D:\navigo-agent` (moved from `C:\Users\ISLAM\navigo-agent`; `.venv` was
  recreated with `uv sync`). Docker Desktop's disk is on `D:\DockerData`.
- `UV_CACHE_DIR=D:\dev-cache\uv` and `PLAYWRIGHT_BROWSERS_PATH=D:\dev-cache\ms-playwright` are
  **machine-wide** env vars (set by the owner with `setx /M`; per-user setx is blocked by
  registry permissions). Chromium is installed there. `TEMP`/`TMP` = `D:\temp`.
- The agent must NOT change the registry or env vars; it gives the owner the exact command.
- C: is tight (about 9 GB free). Keep caches, images and temp files on D:. The uv-managed
  Python itself is still under `%APPDATA%\uv\python` on C:.
- After a reboot Docker Desktop is not running: start
  `%LOCALAPPDATA%\Programs\DockerDesktop\Docker Desktop.exe` and wait for `docker info`.

## Known issues
- `scan_monitoring` calls `setup_logging()`, so after the first task Celery's own
  "received/succeeded" lines no longer show in the worker log. The scans still run (the
  `celery` queue stays at 0); our own `monitor scan:` lines still appear.
- bandit's text report crashes on the Windows console (cp1252) because of Arabic texts: set
  `PYTHONIOENCODING=utf-8` (`scripts/security.sh` does).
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
