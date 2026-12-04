# Archived scripts

One-off / maintenance scripts that have already done their job or have no caller in the running
system. They are kept for reference and reproducibility, not wired into the app, hooks, CI, Docker
or packaging. Run them manually only if you know you need them.

| Script | What it was for | Status |
|---|---|---|
| `encrypt_redis.py` | One-off migration that re-encrypted legacy plaintext Redis request values with the Fernet key ring. | **Done** (migration already run; 0 plaintext values left). Keep as a reference for the encryption-at-rest work. |
| `anonymize_sessions.py` | One-off migration that renamed legacy session files `{telegram_id}__{site}.enc` to the hashed scheme `{token}__{site}.enc` (so no personal id appears in a path). | **Done** (sessions migrated). The hashing now happens automatically in `app/adapters/session_store.py`. |
| `record_leak.py` | Maintainer helper to append a secret's fingerprint to `security/leaked_fingerprints.json` during an incident. | Not wired to anything; kept in case another incident needs a fingerprint recorded by hand. |

Nothing in `app/`, `tests/`, `.githooks/`, `docker-compose.yml`, `Makefile` or `pyproject.toml`
imports or invokes these. Moving them here changed no runtime behavior.
