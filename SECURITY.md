# NaviGo Agent: Security

Status legend: **[done]** in place · **[residual]** a risk we accept or can't fully close, and why.

Principle: defense in depth. Every control assumes the one before it can fail, so the next
layer has to limit the damage.

> **Scope:** NaviGo is a portfolio project that targets only its bundled `mock_site`. No real
> third-party site is integrated. This document is the public threat model; it carries no secrets,
> incident history or machine-specific detail.

---

## 1. Assets

| # | Asset | Where it lives | Impact if lost |
|---|-------|----------------|----------------|
| A1 | **Site sessions** (Playwright `storage_state`, cookies) | Fernet-encrypted files | Attacker acts on the site as the user: books, cancels, reads personal data |
| A2 | **User credentials** (username, password, OTP) | Never stored. Held in memory for one login call (test-only chat login) | Full account takeover on the site |
| A3 | **Bookings / payments** | mock site; Redis requests; the ledger and graph checkpoints in Postgres (encrypted) | Unwanted or duplicate bookings, money spent without consent |
| A4 | **API keys**: Telegram bot token, LLM key, `ENCRYPTION_KEY`, admin token, DB/Redis passwords | `.env` (local), env vars (prod) | Bot hijack, LLM bill/quota abuse, decrypting every session |
| A5 | **Personal data**: Telegram id/name, full name, booking history, chat history | Redis (requests, prefs), memory (conversations), logs | Privacy breach |
| A6 | **The host** (laptop / VPS) | — | Everything above, plus a pivot point for other attacks |

## 2. Attackers and entry points

| # | Attacker | Entry point |
|---|----------|-------------|
| T1 | **A random Telegram user** (the bot is public) | Messages, commands, button callbacks |
| T2 | **A malicious website / prompt injection** | Page content the LLM reads, redirects, scripts, downloads |
| T3 | **Leaked secrets** | git history, logs, screenshots, chat pastes, backups |
| T4 | **A compromised dependency** (PyPI / Docker image) | `uv sync`, `docker pull` |
| T5 | **Someone on the network** (same Wi-Fi / the internet, for a VPS) | Open ports: Postgres, Redis, mock site, API |
| T6 | **Our own LLM making mistakes** (hallucination, not malice) | Intent parsing, browser-use output |

## 3. Threats and mitigations

### T1: Random Telegram users
| Threat | Mitigation |
|---|---|
| Anyone can use the bot, spend our LLM quota and fill Redis | **[done]** an access middleware runs before every handler (messages and buttons). The allowlist is the admin ids, static allowed ids, and users an admin approved at runtime. Empty means nobody (secure default). Strangers get a polite refusal (rate-limited), and admins get an approval request with an [Approve] button. Only the id is logged. Admin commands: `/approve`, `/revoke` (also cancels the user's active requests), `/users`. |
| Spam / DoS through messages | **[done]** a per-user token bucket drops excess updates with a rate-limited "slow down" note; a cap on active requests per user; a per-user lock serializes processing. **[residual]** the bucket is in memory and resets on restart; Telegram's own limits still apply. |
| Oversized or odd input reaching the LLM or browser | **[done]** over-long messages are refused before any handler; control and bidi-override characters are stripped and text is NFC-normalized before the dialogue/LLM. Login values are format-checked before the site sees them; invalid ones are re-asked and never submitted. |
| Pressing another user's buttons | **[done]** callbacks carry a request id checked against the user id (covered by a test). |
| Double press = double booking | **[done]** an idempotency key `(user, service, slot)` plus a resume guard that ignores a second press. |

### T2: Malicious website / prompt injection
| Threat | Mitigation |
|---|---|
| Page text tells the LLM to "book / pay / go to evil.com" | **[done]** booking and payment happen only after a Telegram button press. The LLM only returns data (strict schemas); anything else is rejected. The prompt treats page content as data. |
| LLM falsely claims "payment required" or "booked" | **[done]** fees are detected deterministically; a payment claim that contradicts the check, or names no price, is rejected and never paid. Every slot id the agent reports must exist in the page HTML, and a "booked" claim must show its reference in the page text, or it is rejected. |
| Model-written code executing on our machine | **[done]** browser-use is pinned to a version with an **action allowlist** (navigate, click, type, read, done). No JS evaluation, file read/write, upload or search; a test fails if any forbidden action, or a newer code-executing major version, is present. |
| Navigating or exfiltrating to another domain | **[done]** two layers: the agent's own domain allowlist plus a browser route that aborts **every** request to a non-allowlisted host. The host allowlist is checked before any adapter starts. |
| Runaway loop burning quota | **[done]** per-run hard caps on steps and LLM calls, enforced before each request, plus a shared rate limiter. |
| CAPTCHA/OTP solved by the agent | **[done]** never: the agent stops and sends a screenshot to the user. |
| A CAPTCHA screenshot leaks personal data | **[done]** cropped to the CAPTCHA element when one is found; a full-page fallback only when none is found, with a warning that the picture may show part of the page. **[residual]** the picture is stored on Telegram's servers. |
| Browser exploit escaping to the host | **[done]** with the launcher enabled, Chromium never runs in the bot/worker: a dedicated container starts **one fresh Chromium per booking run** and exposes it only through a CDP proxy (capability id per browser, bearer token on the control API). The container is non-root, read-only root filesystem, no volumes, `cap_drop: ALL`, `no-new-privileges`, with RAM/CPU/pid limits and a per-browser lifetime. It sits only on an **internal network with no route to the internet** (verified by an isolation check). **[residual]** Chromium runs with `--no-sandbox` (the container is the sandbox); a real site would need an allowlisting egress proxy; local dev without the launcher still runs Chromium on the host. |
| Cookies leaking between users | **[done]** one fresh browser per booking run with its own temp profile, deleted on close; cookies come only from that user's encrypted session. Covered by tests. |

### T3: Leaked secrets
| Threat | Mitigation |
|---|---|
| Secret committed to git | **[done]** a pre-commit hook runs a custom exact-value check (every `.env` secret, including DB/Redis passwords and every key of the ring) and **gitleaks** (pinned build). A history scan covers all commits. |
| Secret in logs | **[done]** one redaction filter on every handler (bot and Celery): bot/LLM tokens, bearer tokens, credentials in URLs, Fernet tokens, and `password`/`otp`/`token`/`cookie`/`session`/`authorization` values in `key=value`, `key: value` and JSON form, plus cookie values in session dumps; the HTTP client logger is at WARNING. Tests cover every pattern and check that ordinary lines are untouched. |
| `ENCRYPTION_KEY` leaks, so every session can be decrypted | **[done]** the key is used only for data at rest. A key ring (`MultiFernet`: encrypt with the first, decrypt with any) supports rotation; keys can be kept outside `.env` (e.g. a Docker secret). A CLI reports and rotates. The production leak check covers every key in the ring. |
| Secrets pasted in chat with the agent | **[done]** policy: never print, echo or ask for secrets. |
| A known-leaked value gets reconfigured | **[done]** fingerprints (SHA-256 prefixes, no values) of known-leaked secrets are kept, and startup **fails closed** in production if a configured secret matches one. |

### T4: Compromised dependencies
| Threat | Mitigation |
|---|---|
| A malicious or vulnerable package | **[done]** the lockfile pins exact versions and hashes. A security script runs **pip-audit** over the lockfile, **bandit** over the code (MEDIUM/HIGH fails), and a gitleaks history scan. A pinned transitive dependency's advisories are lifted with explicit override constraints and re-checked on upgrade. |
| A heavy LLM-agent dependency pulls in many packages | **[residual]** accepted to keep the library without code execution. Its telemetry, cloud sync and version check are off; its own network calls are blocked at the browser level. |
| A mutable Docker tag | **[done]** every base image is pinned by digest; the browser image installs its Python packages with `--require-hashes`. |

### T5: Network attackers
| Threat | Mitigation |
|---|---|
| Postgres/Redis exposed with a weak or no password | **[done]** published on `127.0.0.1` only; long random passwords (never printed); Redis `requirepass` from a config file; Postgres scram-sha-256; the app role is DML-only (no CREATE), a separate owner role runs migrations; `no-new-privileges` on both. URLs are secret-typed and masked in logs. **[residual]** container env vars are visible to anyone with Docker (root-equivalent) access. |
| mock_site admin API abused | **[done]** exists only in local mode and requires an admin header; returns 404 otherwise. |
| The internal API | **[done]** security headers (nosniff, DENY, strict CSP, no-referrer, HSTS outside local, no `server` header), CORS closed by default, a request-body size limit, debug off, no docs/openapi outside local. Runs on localhost behind HTTPS. |

### T6: LLM mistakes
| Threat | Mitigation |
|---|---|
| A wrong intent leads to a wrong booking | **[done]** the user confirms a summary, then a specific slot, by button. The LLM never decides. |
| Prompt injection through the user's own text | **[done]** user text and history are fenced as untrusted data and forged closing tags are stripped; the output must match a strict schema (forbid-extra, enums, length and date caps), and site/service are forced into the catalog; anything else falls back to a deterministic parse. Neither the user text nor the raw output is logged. Bot replies are fixed hand-written texts, never LLM-written. **[residual]** a cleverly worded message can still steer the parsed intent within the schema; the user sees the summary and confirms by button. |
| LLM provider down | **[done]** fallback models, a circuit breaker, and a deterministic heuristic parse keep the bot usable. |

## 4. Data protection
- **Minimum data**: the Telegram id, display name, language, requests and booking references. No
  passwords, ever. Full name only for the booking form.
- **At rest**: encrypted sessions and every request value in Redis (intent, full name, chat id,
  booking reference) are Fernet-encrypted with the key ring. Prefs and the approved-users set hold
  ids and settings only. Conversations live **only in memory** (never on disk) with a short TTL.
  In Postgres, the booking column and every LangGraph checkpoint blob are encrypted (tested: no
  plaintext name in the blobs); the audit log holds ids and scalars only. **[residual]** key
  rotation re-encrypts files immediately, but Postgres tokens made with an old key stay readable
  while that key is in the ring, so retired keys are kept until the rows expire.
- **Retention**: finished requests expire after a configurable TTL; active requests have none;
  expired ids are pruned from the index. The audit list is capped.
- **Audit log**: an append-only record written as JSON lines, a capped Redis list, and an outbox
  drained into a Postgres table the app role can INSERT/SELECT/DELETE but **not UPDATE**, so past
  entries cannot be rewritten. Events cover access decisions, rate limits, rejected input, logins,
  bookings, payments and data deletion — **ids and scalars only**, no message text, no secrets.
- **`/deletemydata`**: after a confirmation button, cancels active requests and closes their
  browsers, then deletes the user's requests, prefs, conversation, saved sessions (every site),
  graph checkpoints and ledger entries. Only a `data_deleted` audit line (id + counts) remains.
- **Key and data on the same disk** **[residual]**: the encryption key and the encrypted files sit
  on the same disk, so a stolen disk or backup holds both. Fernet protects against leaked files
  (a repo, a log, a copied folder), not full-disk theft. **Recommendation:** full-disk encryption
  (BitLocker / LUKS), and on a server the key comes from the environment or a secret manager,
  never from a file inside a backup.

## 5. What we cannot fully secure (now)
1. **The dev host is the trust boundary.** With the Docker stack the browser runs only in the
   isolated container; host-run dev still runs Chromium on the host, and `.env` is readable by the
   OS user. Mitigation: mock_site only, enforced by the host allowlist.
2. **The Telegram chat itself**: the test-only chat login sends a password through Telegram's
   servers. We delete the message, but Telegram had it. It is restricted to the mock site; real
   sites would use an interactive-login provider where the user logs in themselves.
3. **The LLM sees page content** (not secrets) of the sites we browse, plus the user's chat text
   for intent parsing. On a free tier, provider terms typically allow human review of submitted
   content. **Rule:** before any real site sends page content (or real users' chat text) to the
   LLM, either move to a paid tier or do a documented privacy review and get the owner's approval.
   mock_site content is synthetic, so the free tier is acceptable for it.
4. **Prompt injection can still make the agent misread a page** (wrong slot list). Damage is
   limited because every booking and payment needs a button press and deterministic checks.
5. **The key and the data share a disk** (see section 4). Full-disk encryption is recommended.
6. **CAPTCHA screenshots go through Telegram** and may show personal data; they are cropped to the
   CAPTCHA when possible.
7. **Automating a real site may violate its terms of service** and get the user's account
   suspended or banned. **Rule:** every real site needs, before integration, a review of its terms,
   the owner's approval, and the user's **informed consent** — a clear in-bot message that the
   agent acts on the site in their name, accepted with a button and stored in the audit log.
8. **External booking platforms may deliberately refuse automation** **[residual]**. A controlled,
   low-volume investigation of one real government booking platform found that it rejects every
   automated browser (an HTTP error) while the same host succeeds without automation — a deliberate
   anti-automation control, not a configuration bug. The project's rules forbid evading bot
   protection, so nothing was done to get around it (no stealth flags, no attaching to a real
   browser profile, no private API calls) and no adapter was built. Such a platform stays out of
   the host allowlist; it could be reopened only through an official integration. The Rawdah
   reminder assistant is the supported alternative and never contacts that platform.

## 6. Production checklist (VPS: document only)
- [ ] Secrets rotated and unique per environment; known-leaked values enforced out at startup
- [ ] SSH: keys only (`PasswordAuthentication no`, `PermitRootLogin no`), a non-root deploy user
- [ ] Firewall: allow 22 (ideally from a fixed IP) and 443 only; deny inbound otherwise
- [ ] fail2ban on sshd (and web auth if added)
- [ ] Automatic security updates, a reboot window
- [ ] HTTPS everywhere (Caddy / nginx + Let's Encrypt), HSTS
- [ ] Telegram **webhook** with a `secret_token` (checked on the header) instead of polling; the
      webhook URL is not guessable
- [ ] Secrets from env / a secret manager, never baked into images; separate keys per environment
- [ ] Postgres/Redis on an internal network only (no published ports)
- [ ] Full-disk encryption on the volume that holds sessions, Postgres and backups
- [ ] Encrypted, tested backups kept off-site, with a restore drill
- [ ] Monitoring and alerts: uptime, error rate, LLM spend/quota, denied-access spikes, disk
- [ ] Log retention limit; logs shipped without secrets
- [ ] `APP_ENV=production` (admin API off, monitoring floor enforced)

## 7. Incident response

Roles: **Owner** = the project owner (holds every account: the bot platform, the LLM console, the
server). **Agent** = an AI coding assistant working in this repo; it never sees, prints or asks for
secret values. General first steps for any incident: **contain** (stop the affected process if the
leak can be abused now), **rotate** the secret (the Owner puts the new value into the environment,
never through chat), **restart** everything that reads it, **verify** with the revocation check
script (it reads the old value through a hidden prompt, never stores or prints it) and that the app
works, **look for abuse** in the logs and the provider dashboard, and **record** it privately.

Per-secret runbooks are kept for: a leaked bot token (revoke and reissue on the platform; verify
the old token is rejected and settings/webhook are unchanged), a leaked LLM key (delete and
recreate restricted to the needed API; verify the old key is rejected; review usage/billing), a
leaked `ENCRYPTION_KEY` (rotate the ring, re-encrypt, then **invalidate all sessions** since the
leaked key may already have decrypted copies, and have users log in again), a leaked DB/Redis
password (confirm the service was bound to localhost only, rotate the password, restart, verify the
old one is rejected), and a suspicious user (`/revoke`, review their audit entries, expire any site
session involved).

## 8. Reporting
Security issues: contact the owner directly. Never in a public issue.
