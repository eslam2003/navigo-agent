# NaviGo Agent: Security

Status legend: **[done]** already in place · **[planned P<n>]** part *n* of the hardening phase ·
**[residual]** a risk we accept or can't fully close, and why.

Principle: defense in depth. Every control assumes the one before it can fail, so the next
layer has to limit the damage.

---

## 1. Assets

| # | Asset | Where it lives | Impact if lost |
|---|-------|----------------|----------------|
| A1 | **Site sessions** (Playwright `storage_state`, cookies) | `storage_states/*.enc` (Fernet) | Attacker acts on the site as the user: books, cancels, reads personal data |
| A2 | **User credentials** (username, password, OTP) | Never stored. Held in memory for one login call (test-only chat login) | Full account takeover on the site |
| A3 | **Bookings / payments** | mock site; Redis requests; ledger `bookings` + graph checkpoints in Postgres (Phase 7, encrypted) | Unwanted or duplicate bookings, money spent without consent |
| A4 | **API keys**: Telegram bot token, Gemini key, `ENCRYPTION_KEY`, `ADMIN_TOKEN`, DB/Redis passwords | `.env` (local), env vars (prod) | Bot hijack (impersonating us to users), LLM bill/quota abuse, decrypting every session |
| A5 | **Personal data**: Telegram id/name, full name, booking history, chat history | Redis (requests, prefs), memory (conversations), logs | Privacy breach |
| A6 | **The host** (laptop / VPS) | — | Everything above, plus a pivot point for other attacks |

## 2. Attackers and entry points

| # | Attacker | Entry point |
|---|----------|-------------|
| T1 | **A random Telegram user** (the bot is public and its username is known) | Messages, commands, button callbacks |
| T2 | **A malicious website / prompt injection** | Page content the LLM reads (browser-use), redirects, scripts, downloads |
| T3 | **Leaked secrets** | git history, logs, screenshots, chat pastes, backups |
| T4 | **A compromised dependency** (PyPI / Docker image) | `uv sync`, `docker pull` |
| T5 | **Someone on the network** (same Wi-Fi / the internet, for a VPS) | Open ports: Postgres, Redis, mock site, API |
| T6 | **Our own LLM making mistakes** (hallucination, not malice) | Intent parsing, browser-use output |

## 3. Threats and mitigations

### T1: Random Telegram users
| Threat | Mitigation |
|---|---|
| Anyone can use the bot, spend our Gemini quota and fill Redis | **[done P2]** `AccessMiddleware` runs before every handler (messages and buttons). Allowed = `ADMIN_USER_IDS` + `ALLOWED_USER_IDS` (.env) + users an admin approved (Redis set). Empty means nobody (secure default). Strangers get a polite refusal (at most once per 10 min), and admins get one approval request per stranger per day with an [Approve] button. Only the id is logged (`navigo.audit`: `access_denied`); no name or text is kept. Admin-only commands: `/approve <id>`, `/revoke <id>` (also cancels their active requests), `/users`. |
| Spam / DoS through messages | **[done P2]** per-user token bucket (`USER_RATE_PER_MINUTE`=20, burst 6); excess updates are dropped with one "slow down" note per 30 s. `MAX_ACTIVE_REQUESTS_PER_USER`=3. A per-user lock serializes processing. **[residual]** the bucket is in memory (it resets on a bot restart); Telegram's own limits still apply. |
| Oversized or odd input reaching the LLM or browser | **[done P2]** messages over `MAX_MESSAGE_CHARS` (1000) are refused before any handler; `clean_text` drops control and bidi-override characters and NFC-normalizes before the dialogue/LLM. Login values are format-checked before the site sees them (`valid_login_value`: OTP 4–8 digits, no newlines, length caps); invalid ones are re-asked and never submitted. |
| Pressing another user's buttons | **[done]** callbacks carry a request id and are checked against `user_id` (test: `test_other_users_button_is_rejected`). |
| Double press = double booking | **[done]** idempotency key `(user, service, slot)` + `BookingRunner.resume(expect=…)`. |

### T2: Malicious website / prompt injection
| Threat | Mitigation |
|---|---|
| Page text tells the LLM to "book / pay / go to evil.com" | **[done]** booking and payment happen only after a Telegram button press. The LLM only returns data (strict pydantic schemas: `LoginOut`, `SlotsOut`, `BookOut`); anything else is rejected. The rules prompt says page content is data. |
| LLM falsely claims "payment required" or "booked" | **[done]** fees are detected deterministically (`_detect_fee`); a payment claim that contradicts the check, or names no price, is rejected and never paid (this happened in the first live run). **[done P3]** deterministic cross-checks: every slot id the agent reports must exist in the page HTML (otherwise the whole list is rejected), and a "booked" claim must show its reference in the page text (otherwise `AdapterError`, never reported as booked). |
| Model-written code executing on our machine | **[done]** browser-use pinned to 0.13.14 with an **action allowlist** (navigate, click, type, read, done). No `evaluate`, file read/write, upload or search; a test fails if any of them, or browser-use 1.x, returns. |
| Navigating or exfiltrating to another domain | **[done]** two layers: browser-use `allowed_domains` plus a Playwright route that aborts **every** request to a non-allowlisted host (tested). `ALLOWED_SITE_HOSTS` is checked before any adapter starts. |
| Runaway loop burning quota | **[done]** per-run hard caps (15 steps / 18 calls, 6 per task), enforced before each request; shared rate limiter. |
| CAPTCHA/OTP solved by the agent | **[done]** never: the agent stops; we send a screenshot to the user. |
| CAPTCHA screenshot leaks personal data (name, email, booking details on the page) through Telegram | **[done]** cropped to the CAPTCHA element when one is found (`CAPTCHA_SELECTORS`). **[done P6]** full-page fallback only when no element is found, and the prompt tells the user the picture may show part of the page. **[residual]** the picture is stored on Telegram's servers. |
| Browser exploit escaping to the host | **[done P4]** with `BROWSER_LAUNCHER_URL` set, Chromium never runs in the bot/worker: the `browser` container (`docker/browser`, Playwright 1.65.2 image) runs a launcher that starts **one fresh Chromium per booking run** and exposes it only through its CDP proxy, with a 192-bit capability id per browser and a bearer token for the control API (CDP itself has no auth). The container runs as non-root (`pwuser`) with a read-only root filesystem (only a tmpfs `/tmp`), **no volumes at all** (sessions stay outside: encrypted at rest, injected and exported over CDP), `cap_drop: ALL`, `no-new-privileges`, 1.5 GB RAM / 1.5 CPU / 512 pids, max 4 browsers, each killed after 15 min. **Egress:** it sits only on the `internal` network `browsernet`, together with mock_site, so it has no route to the internet (verified by `isolation-check`: example.com and 1.1.1.1 unreachable, mock_site reachable). The Playwright route guard still runs on remote browsers. **[residual]** Chromium runs with `--no-sandbox` (Playwright's default; the container is the sandbox, under Docker's default seccomp profile); a real site will need an allowlisting egress proxy instead of no egress; local Windows dev (no launcher URL) still runs Chromium on the host. |
| Cookies leaking between users | **[done]** one fresh browser per booking run (its own temp profile, deleted on close; in the container a separate Chromium process per run); cookies come only from that user's encrypted `storage_state`. Tested: a second run sees no session from the first, and two concurrent runs get two browsers. |

### T3: Leaked secrets
| Threat | Mitigation |
|---|---|
| Secret committed to git | **[done P1]** the pre-commit hook (`.githooks/pre-commit`, enabled with `git config core.hooksPath .githooks`) runs `scripts/check_secrets.py` (the exact `.env` secret values, including the DB/Redis passwords and every key of the ring) and **gitleaks 8.30.1** (`gitleaks git --pre-commit --staged --redact`, a pinned SHA-256 build from `scripts/install_gitleaks.py`); verified that a staged fake token is blocked. **History scan 2026-11-29:** gitleaks over all 21 commits found no leaks, and `check_secrets.py --history` found none of the 7 current secret values in any commit. |
| Secret in logs | **[done P6]** one redaction filter on every handler (bot via `setup_logging`, Celery via `after_setup_logger`/`after_setup_task_logger`): Telegram tokens, Google keys, bearer tokens, credentials in URLs, Fernet tokens, `password`/`otp`/`token`/`cookie`/`session`/`authorization`/`captcha_answer` values in `key=value`, `key: value` and JSON form, "OTP … 123456" messages, and cookie values in `storage_state` dumps; httpx at WARNING. Tests cover every pattern and check that ordinary lines stay unchanged. The mock site's OTP log line is masked too. |
| `ENCRYPTION_KEY` leaks, so every session can be decrypted | **[done P1]** the key is used only for data at rest. Key ring `ENCRYPTION_KEYS=new,old` (MultiFernet: encrypt with the first, decrypt with any) or `ENCRYPTION_KEYS_FILE` (one key per line, kept outside `.env`, e.g. a Docker secret); `ENCRYPTION_KEY` is the fallback. `python -m app.core.crypto status` (files per key) and `... rotate` (atomic re-encrypt). The production leak check covers every key in the ring. |
| Secrets pasted in chat with the agent | **[done]** policy: never print, echo or ask for secrets (CLAUDE.md). |

### T4: Compromised dependencies
| Threat | Mitigation |
|---|---|
| A malicious or vulnerable package | **[done]** `uv.lock` pins exact versions and hashes. **[done P7]** `scripts/security.sh` (`make security`; on Windows without make: `sh scripts/security.sh`) runs **pip-audit** over the exported `uv.lock` (any known vulnerability fails), **bandit** over `app`, `mock_site` and `scripts` (MEDIUM or HIGH fails; LOW is listed only) and a gitleaks history scan. **First run 2026-11-29:** pip-audit found 75 advisories in four packages that browser-use 0.13.14 pins exactly (anyio 4.12.1, mcp 2.1.1, pillow 12.3.0, pypdf 6.16.2). They are lifted with `[tool.uv] override-dependencies` (anyio ≥4.14.2, mcp ≥2.2.0, pillow ≥13.0.0, pypdf ≥6.21.4,<7), and the full suite, including the real browser-use run against mock_site, passes; pip-audit is now clean. bandit found one HIGH: literal bidi control characters in the `clean_text` regex source (Trojan Source, B613), now written as `\u` escapes. Its four MEDIUM findings were false positives (`/tmp` and `0.0.0.0` inside the isolated launcher container, urlopen of a constant https URL / a scheme-checked URL), each silenced per line with `# nosec <id>` and a reason above it. The 13 LOW findings were reviewed and accepted (password-prompt texts, jitter `random`, `git` subprocess in `check_secrets.py`, a screenshot fallback `except: pass`). **[residual]** the overrides run browser-use on versions it was not released with; re-check them when browser-use is upgraded. |
| browser-use 0.13 pulls in about 190 extra packages | **[residual]** accepted by the owner (2026-11-29) to keep the library without code execution. Telemetry, cloud sync and the version check are off; its own network calls are blocked at the browser level. |
| A mutable Docker tag | **[done Phase 8]** every base image is pinned by digest (postgres, redis, python-slim, uv, Playwright). The browser image installs the Playwright Python package from `docker/browser/requirements.txt` with `--require-hashes` (the same versions and hashes as `uv.lock`); the Playwright base image no longer ships it. |

### T5: Network attackers
| Threat | Mitigation |
|---|---|
| Postgres/Redis exposed on `0.0.0.0` with a weak or no password (the state before 2026-11-29) | **[done P5]** published on `127.0.0.1` only; 256-bit random passwords from `scripts/gen_secret.py` (never printed); Redis `requirepass` (from a config file, not argv) and the healthcheck uses `REDISCLI_AUTH`; Postgres scram-sha-256; app role `navigo_app` = DML only (no CREATE; verified: CREATE TABLE denied), the owner role only for migrations (`DATABASE_ADMIN_URL`); the old `booking/booking` is rejected; `no-new-privileges` on both. URLs are `SecretStr`, and log redaction masks `scheme://user:***@`. **[residual]** container env vars are visible to anyone with Docker access (= root-equivalent on the host). |
| mock_site admin API abused | **[done]** exists only with `APP_ENV=local` plus `X-Admin-Token`; returns 404 otherwise. |
| FastAPI (`app/api`, healthz only so far) | **[done P5]** security headers (nosniff, DENY, CSP `default-src 'none'`, no-referrer, HSTS outside local, no `server` header), CORS closed unless `API_CORS_ORIGINS`, body limit `API_MAX_BODY_BYTES` (64 KB, also for chunked bodies) → 413, `debug=False`, no docs/openapi outside local. Run on 127.0.0.1 behind HTTPS. |

### T6: LLM mistakes
| Threat | Mitigation |
|---|---|
| A wrong intent leads to a wrong booking | **[done]** the user confirms a summary, then a specific slot, by button. The LLM never decides. |
| Prompt injection through the user's own text (intent parsing) | **[done P3]** user text and history are fenced in `<user_message>`/`<conversation>` and the system prompt says they are untrusted data; forged closing tags are stripped (`_data`). The output must match the strict `BookingIntent` schema (`extra="forbid"`, enums, length caps, dates between yesterday and +366 days, latest ≥ earliest), and site/service are forced into the catalog; anything else is rejected and the deterministic `heuristic_parse` is used. Neither the user text nor the raw output is logged. Bot replies are fixed texts (`texts.py`), never LLM-written. **[residual]** a cleverly worded message can still steer the parsed intent within the schema (e.g. the wrong service); the user sees the summary and confirms by button. |
| Gemini down | **[done]** fallback models, circuit breaker, `heuristic_parse`. |

## 4. Data protection
- **Minimum data**: we store the Telegram id, display name, language, requests and booking
  references. No passwords, ever. Full name only for the booking form.
- **At rest** **[done P6]**: sessions (`storage_states/*.enc`) and every request value in Redis
  (`navigo:req:*`: intent, full name, chat id, booking reference) are Fernet-encrypted with the
  key ring; legacy plaintext was migrated (`scripts/encrypt_redis.py`, 2026-11-29: 1 value, 0
  left). Prefs (`language`, `mode`) and the approved-users set hold ids and settings only and stay
  plaintext. Conversations live **only in the bot's memory** (never written to disk), 30 min TTL
  (`CONVERSATION_TTL_SECONDS`). **[done Phase 7]** Postgres: the `bookings.booking` column (reference,
  slot) is a Fernet token, and every LangGraph checkpoint blob (full name, slot, reference) goes
  through `EncryptedSerializer` with the same key ring (tested: no plaintext name in
  `checkpoint_blobs`). `audit_log` holds ids and scalars only. **[residual]**
  `python -m app.core.crypto rotate` re-encrypts files only; Postgres tokens made with an old key
  stay readable while that key is in the ring, so keep retired keys until the rows expire.
- **Retention** **[done P6]**: finished requests (`booked`/`cancelled`/`failed`/`superseded`/
  `no_slots`) expire after `FINISHED_REQUEST_TTL_DAYS` (30); active requests have no TTL; expired
  ids are pruned from the index. Audit list capped at 10,000 entries.
- **Audit log** **[done P6; table done Phase 7]**: `app.core.audit.audit()` writes JSON
  lines (`navigo.audit` logger), a capped Redis list `navigo:audit`, and an outbox that the bot
  drains into the Postgres table `audit_log` (at-least-once; the app role can INSERT, SELECT and
  DELETE for retention but **not UPDATE**, so past entries cannot be rewritten; retention
  `AUDIT_RETENTION_DAYS`=365). Events: `access_denied`,
  `access_approved`, `access_revoked`, `admin_denied`, `rate_limited`, `input_rejected`,
  `request_refused`, `login_ok`, `login_failed`, `booking_done`, `payment_confirmed`,
  `payment_declined`, `data_deleted`. Ids and scalar fields only (anything else is dropped), no
  message text, no secrets.
- **`/deletemydata`** **[done P6]**: after a confirmation button, cancels active requests and closes
  their browsers, then deletes the user's requests, prefs, conversation, saved sessions (every
  site), graph checkpoints and booking-ledger entries. Only a `data_deleted` audit line (id +
  counts) remains. Approval status is admin data and is kept (`/revoke` removes it).
- Redis is bound to localhost with a password (P5); no Redis volume in dev.
- **Key and data on the same disk** **[residual]**: `ENCRYPTION_KEY` (`.env`) and
  `storage_states/*.enc` sit on the same disk, so a stolen disk or backup holds both. Fernet
  protects against leaked files (a repo, a log, a copied folder), not against full-disk theft.
  **Recommendation:** full-disk encryption (BitLocker on the Windows dev laptop, LUKS on the
  VPS), and on the VPS the key comes from the environment or a secret manager, never from a file
  inside a backup.

## 5. What we cannot fully secure (now)
1. **The dev laptop is the trust boundary.** With the Docker stack (Phase 8) the browser runs only
   in the isolated container; host-run dev still runs Chromium on the host, and
   `.env` is readable by the Windows user. Mitigation: mock_site only, `ALLOWED_SITE_HOSTS`.
2. **The Telegram chat itself**: the test-only chat login sends a password through Telegram's
   servers. We delete the message, but Telegram had it. It is restricted to `mock`; real sites
   will use `InteractiveLoginProvider` (the user logs in themselves).
3. **Gemini sees page content** (not secrets) of the sites we browse, plus the user's chat text
   for intent parsing. We use the **free tier**. The Gemini API Additional Terms (checked
   2026-11-29) say that for *Unpaid Services* Google uses submitted content and responses to
   provide, improve and develop its products and ML technologies, that **human reviewers may
   read, annotate and process** inputs and outputs, and that you should not submit sensitive,
   confidential or personal information. For *Paid Services* (an active Cloud Billing account),
   prompts and responses are not used to improve products; they are logged for a limited time for
   abuse and legal purposes. The EEA/Switzerland/UK exception (paid-service data terms for all
   use) does not apply to us (Egypt).
   Sources: https://ai.google.dev/gemini-api/terms · https://ai.google.dev/gemini-api/docs/logs-policy
   **Rule:** before any real site sends page content (or real users' chat text) to the LLM,
   either move to a paid tier, or do a documented privacy review and get the owner's approval.
   mock_site content is synthetic, so the free tier is acceptable for it.
4. **Prompt injection can still make the agent misread a page** (wrong slot list). Damage is
   limited because every booking and payment needs a button press and deterministic checks.
5. **The key and the data share a disk** (see section 4). Full-disk encryption is recommended
   (BitLocker / LUKS).
6. **CAPTCHA screenshots go through Telegram** and may show personal data; they are cropped to the
   CAPTCHA when possible (see T2).
7. **Automating a real site may violate its terms of service** and get the user's account
   suspended or banned (this is the user's account, not ours). **Rule:** every real site needs,
   before integration, a review of its terms (automation, scraping, booking rules), the owner's
   approval (CLAUDE.md rule 5), and the user's **informed consent**: a clear message in the bot
   saying that the agent acts on the site in their name and what the risk is, accepted with a
   button and stored in the audit log.
8. **Nusuk (nusuk.sa): investigated, automation refused, stopped** [residual]. The owner
   approved it for personal use under strict rules:
   - owner only;
   - interactive login;
   - no LLM;
   - no CAPTCHA or bot-protection bypass;
   - checks at least 15 min apart, at most about 40 a day, and hours of back-off on errors;
   - booking only on a button press.

   The investigation (`docs/nusuk-investigation.md`) found that every automated browser gets
   HTTP 406 (code `01070019`), while the same IP without browser automation succeeds. That is
   a deliberate refusal of automation, not a configuration error. Per the rules, nothing was
   done to evade it:
   - no stealth flags;
   - no CDP attach to a real profile;
   - no private API calls with copied sessions.

   Nusuk is NOT in `ALLOWED_SITE_HOSTS`, and no adapter exists. It may be reopened only through
   an official integration (the Ministry's "Takamulat" portal).

## 6. Production checklist (VPS: document only)
- [x] **Rotate the leaked keys (incident 2026-11-28).** Done 2026-12-03 (both rotated and
  verified). Enforced at startup: with `APP_ENV=production` the bot, worker and API refuse to run
  while a configured secret matches `security/leaked_fingerprints.json`.
- [ ] SSH: keys only (`PasswordAuthentication no`, `PermitRootLogin no`), a non-root deploy user
- [ ] Firewall (ufw/nftables): allow 22 (ideally from a fixed IP) and 443 only; deny inbound otherwise
- [ ] fail2ban on sshd (and nginx auth if added)
- [ ] Automatic security updates (`unattended-upgrades`), reboot window
- [ ] HTTPS everywhere (Caddy / nginx + Let's Encrypt), HSTS
- [ ] Telegram **webhook** with `secret_token` (checked on the `X-Telegram-Bot-Api-Secret-Token` header) instead of polling; the webhook URL is not guessable
- [ ] Secrets from env / a secret manager, never baked into images; separate keys per environment
- [ ] Postgres/Redis on an internal Docker network only (no published ports)
- [ ] Full-disk encryption (LUKS) on the VPS volume that holds sessions, Postgres and backups
- [ ] Encrypted, tested backups (Postgres dump + encrypted sessions volume), kept off-site, with a restore drill
- [ ] Monitoring and alerts: uptime, error rate, LLM spend/quota, denied-access spikes, disk
- [ ] Log retention limit; logs shipped without secrets
- [ ] `APP_ENV=production` (admin API off, 300 s monitoring floor)

## 7. Incident response

Roles: **Owner** = the project owner (holds every account: BotFather, Google AI Studio, the
server). **Agent** = Claude Code working in this repo; it never sees, prints or asks for secret
values. Every incident is recorded in section 8 (date, what, actions, verified when).

General first steps for every incident:
1. **Contain**: stop the affected process (bot / worker) if the leak can be abused right away.
2. **Rotate** the secret (the steps below). The new value goes into `.env` (or the server env) by
   the Owner, never through chat.
3. **Restart** everything that reads it: bot, worker, beat (and the containers for DB/Redis).
4. **Verify** with `scripts/check_revoked.py` (it asks for the OLD value with a hidden prompt, never
   stores or prints it, and checks that the provider rejects it) and that the app works with the
   new value.
5. **Look for abuse** in the logs and the provider dashboard for the period of exposure.
6. **Record** it in section 8.

### 7.1 Leaked Telegram bot token
| Step | Who | Action |
|---|---|---|
| 1 | Owner | BotFather → `/revoke` → choose `@NaviGoAgentXBot`. The old token stops working at once, and BotFather shows the new one. |
| 2 | Owner | Put the new token in `TELEGRAM_BOT_TOKEN` in `.env`. |
| 3 | Agent/Owner | Restart the bot (only one instance may poll). |
| 4 | Owner | Verify: `uv run python scripts/check_revoked.py telegram` → paste the OLD token at the hidden prompt → expect `REVOKED (401)`. The script also checks that the current token works (`getMe` OK). |
| 5 | Owner | Check BotFather for changed settings (description, commands, webhook). If a webhook was set by an attacker: `deleteWebhook`. |

### 7.2 Leaked Gemini API key
| Step | Who | Action |
|---|---|---|
| 1 | Owner | Google AI Studio → API keys → **delete** the leaked key (Google Cloud console → Credentials for the project), create a new one, restricted to the Generative Language API. |
| 2 | Owner | Put the new key in `GEMINI_API_KEY` in `.env`; restart the bot and the worker. |
| 3 | Owner | Verify: `scripts/check_revoked.py gemini` → OLD key → expect `REVOKED (400/403)`; the current key returns a model list. |
| 4 | Owner | Check usage/quota graphs and billing for unexpected traffic during the exposure. |

### 7.3 Leaked `ENCRYPTION_KEY`
Impact: anyone holding a copy of `storage_states/` can decrypt every site session.
| Step | Who | Action |
|---|---|---|
| 1 | Owner | Stop the bot and the worker. |
| 2 | Owner | Generate a new key in their own terminal (`uv run python scripts/gen_secret.py ENCRYPTION_KEYS --fernet --prepend`: it writes `ENCRYPTION_KEYS=<new>,<old>` into `.env` and prints nothing). |
| 3 | Owner | Re-encrypt: `uv run python -m app.core.crypto rotate` re-encrypts every file with the new key; `... status` must then show only `key#0`. |
| 4 | Owner | **Invalidate all sessions**: the leaked key may already have decrypted copies, so re-encryption is not enough. Delete `storage_states/*` (`/deletemydata`-style wipe for all users), and on each site log the sessions out (for mock_site: `POST /admin/expire-sessions`). Users log in again. |
| 5 | Owner | Remove the old key: `ENCRYPTION_KEYS=<new>`. Restart. |
| 6 | Owner | Verify: with `ENCRYPTION_KEYS=<old>` only, `python -m app.core.crypto status` reports `undecryptable` for every file (then restore the new key), and a new booking run asks for a login. |

### 7.4 Leaked Postgres / Redis password
| Step | Who | Action |
|---|---|---|
| 1 | Owner | Check exposure: both must be bound to `127.0.0.1` / an internal network only (P5). If they were reachable from outside, treat the data as read: rotate `ENCRYPTION_KEY` too if sessions or keys were in it. |
| 2 | Owner | Generate new passwords (`scripts/gen_secret.py`, it writes straight into `.env` and prints nothing). |
| 3 | Owner | Postgres: `ALTER ROLE navigo_app PASSWORD '…'` (and the owner role), run inside the container; update `DATABASE_URL`. Redis: update `REDIS_PASSWORD` and recreate the container (`requirepass`). |
| 4 | Owner | Restart the bot, worker and beat. Verify: the old password is rejected (`psql` / `redis-cli -a` with the old value fails), the app works. |

### 7.5 Suspicious user
Signs: denied-access spikes, rate-limit hits, prompt-injection-like messages, many failed logins.
| Step | Who | Action |
|---|---|---|
| 1 | Owner (admin) | `/revoke <telegram_id>` (P2): removes them from the allowlist; their active requests are cancelled. |
| 2 | Owner | Review the audit log for that id (P6): which requests, logins and bookings. |
| 3 | Owner | If a site account was involved: expire its session (delete `storage_states/<user>_*`), and tell the account holder. |
| 4 | Owner | Verify: their next message gets the refusal and a `denied` audit entry. |

## 8. Incident log

| Date | Incident | Actions | Status / verified |
|---|---|---|---|
| 2026-11-28 | The Telegram bot token and the Gemini API key were pasted into a chat (an AI assistant conversation). | Owner rotates both (7.1, 7.2). | **CLOSED (2026-12-03):** both secrets rotated and verified — the Telegram token was revoked in BotFather and the old value no longer authenticates; the Gemini key was replaced and the stale leaked value removed from the OS environment and from all running containers. Git history is clean (gitleaks + `check_secrets.py --history`). **Enforced (retained):** the old fingerprints stay in `security/leaked_fingerprints.json`, so `app.core.startup` still refuses to start with `APP_ENV=production` if a leaked value is ever reconfigured. |

## 9. Reporting
Security issues: contact the owner directly. Never in a public issue.
