"""Application settings. The ONLY place secrets are read from the environment."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram
    telegram_bot_token: SecretStr
    telegram_bot_username: str = "NaviGoAgentXBot"

    # LLM
    llm_provider: Literal["gemini"] = "gemini"
    gemini_api_key: SecretStr
    gemini_model: str = "gemini-3.8-flash"
    # Tried in order after GEMINI_MODEL when it stays overloaded (503) or rate-limited (429).
    gemini_fallback_models: list[str] = ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"]
    gemini_timeout_seconds: float = 45.0
    # Free tier is tight: serialize calls and keep a minimum gap between them.
    llm_max_concurrency: int = 1
    llm_min_interval_seconds: float = 4.0
    llm_max_retries: int = 2  # per model

    # Infra
    # URLs carry passwords -> SecretStr. Generate them with scripts/gen_secret.py --compose-urls.
    # DATABASE_URL = least-privilege app role (DML only); DATABASE_ADMIN_URL = owner (migrations).
    database_url: SecretStr = SecretStr("postgresql+asyncpg://navigo_app@localhost:5432/booking")
    database_admin_url: SecretStr | None = None
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")

    # Security
    # Used ONLY for data at rest. Key ring for rotation: ENCRYPTION_KEYS (comma-separated, newest
    # first) or a file (ENCRYPTION_KEYS_FILE, one key per line, outside .env). ENCRYPTION_KEY is
    # the fallback.
    encryption_key: SecretStr | None = None
    encryption_keys: SecretStr | None = None
    encryption_keys_file: str | None = None

    def encryption_key_ring(self) -> list[str]:
        """Keys newest first. Never log the result."""
        if self.encryption_keys_file:
            from pathlib import Path

            text = Path(self.encryption_keys_file).read_text(encoding="utf-8")
            return [k.strip() for k in text.splitlines() if k.strip()]
        if self.encryption_keys is not None:
            ring = [k.strip() for k in self.encryption_keys.get_secret_value().split(",")]
            ring = [k for k in ring if k]
            if ring:  # empty (e.g. `ENCRYPTION_KEYS=` from compose) falls back to ENCRYPTION_KEY
                return ring
        return [self.encryption_key.get_secret_value()] if self.encryption_key else []

    storage_states_dir: str = "storage_states"
    # Session files are named by a hash of the user id, so no personal id ever appears in a path.
    # Override with a stable random value (SESSION_ID_SALT) to make the hash non-reversible.
    session_id_salt: str = "navigo-session"

    # Environment: "local" unlocks the mock-site admin API and short monitoring intervals.
    app_env: Literal["local", "production"] = "production"

    # Monitoring
    monitor_min_interval_seconds: int = 300
    monitor_jitter_ratio: float = 0.2
    monitor_max_backoff_seconds: int = 3600
    monitor_max_checks_per_scan: int = 20

    @property
    def monitor_interval_seconds(self) -> int:
        """Effective per-request interval. Outside local mode it can never go below 300s."""
        floor = 10 if self.app_env == "local" else 300
        return max(self.monitor_min_interval_seconds, floor)

    # Mock site (the only site allowed until the owner approves others)
    mock_site_url: str = "http://localhost:8001"
    allowed_site_hosts: list[str] = ["localhost", "127.0.0.1", "mock_site"]

    # Bot access (security part 2). IDs as "1,2" or "[1, 2]". Admins are always allowed.
    allowed_user_ids: Annotated[list[int], NoDecode] = []
    admin_user_ids: Annotated[list[int], NoDecode] = []
    user_rate_per_minute: float = 20.0
    user_rate_burst: int = 6
    max_active_requests_per_user: int = 3
    max_message_chars: int = 1000

    @field_validator("allowed_user_ids", "admin_user_ids", mode="before")
    @classmethod
    def _ids(cls, v):
        if isinstance(v, str):
            v = v.strip().strip("[]")
            return [int(x) for x in v.replace(" ", "").split(",") if x]
        return v

    # Data retention (security part 6)
    conversation_ttl_seconds: int = 30 * 60
    finished_request_ttl_days: int = 30
    audit_retention_days: int = 365

    # Rawdah reminder assistant (never contacts Nusuk; only schedules Telegram messages).
    # Times the user types ("٩ الصبح") are interpreted in this timezone.
    reminder_timezone: str = "Africa/Cairo"
    # Pre-visit lead times (hours before the confirmed permit), largest first.
    reminder_previsit_offsets_hours: list[float] = [3.0, 1.0]
    reminder_max_per_user: int = 20
    reminder_horizon_days: int = 120  # reject reminders further out than this
    reminder_scan_seconds: float = 30.0  # how often the worker checks for due reminders

    # Persistence (Phase 7). "postgres": graph checkpoints, booking ledger and audit log live in
    # Postgres and survive restarts. "memory": in-process only (tests, quick local runs).
    persistence: Literal["postgres", "memory"] = "postgres"
    # A ledger claim older than this is treated as abandoned (crash mid-booking) and can be
    # re-claimed. Must exceed the longest booking step.
    ledger_claim_ttl_seconds: int = 900

    # Internal API (app/api): closed CORS by default, small request bodies.
    api_cors_origins: list[str] = []
    api_max_body_bytes: int = 64 * 1024

    # Browser
    browser_headless: bool = True
    # Isolated browsers (security part 4): when set, Chromium runs in the hardened browser
    # container and adapters attach over CDP via the launcher. Unset = local Chromium (dev).
    browser_launcher_url: str | None = None
    browser_launcher_token: SecretStr | None = None

    # Adapter selection: Playwright is the default for sites that have a deterministic adapter;
    # browser-use only when forced (ADAPTER_MODE=browser_use, or per user with /mode).
    # The monitoring worker always uses the deterministic adapter (no LLM calls per check).
    adapter_mode: Literal["playwright", "browser_use"] = "playwright"
    # browser-use (Phase 6). Gemini free tier: cheapest working model, hard caps per booking run.
    browser_use_model: str = "gemini-3.5-flash-lite"
    browser_use_max_steps: int = 15  # agent steps per booking run (all tasks together)
    browser_use_max_llm_calls: int = 18  # model requests per run (steps + delivery repairs)
    browser_use_task_max_steps: int = 6  # per single task (login / list slots / book)
    browser_use_task_timeout_seconds: float = 180.0

    # Duffel flights (Stage 4: SEARCH + DISPLAY + TEST-mode order — see
    # docs/duffel-integration-plan.md). TEST MODE ONLY: the token MUST start with "duffel_test_".
    # A live (duffel_live_) token is refused on construction unless duffel_live_enabled is True,
    # and a live order additionally needs an explicit real-money confirmation. Never log the token.
    duffel_test_token: SecretStr | None = None
    duffel_base_url: str = "https://api.duffel.com"
    duffel_version: str = "v2"
    duffel_timeout_seconds: float = 30.0
    duffel_max_offers_shown: int = 5
    # HARD live gate: default False -> a paid (live) order is impossible. Only the owner flips this,
    # and even then a live order still needs a second explicit "real money" confirmation in code.
    duffel_live_enabled: bool = False

    # Restaurant discovery via OpenStreetMap (Overpass + Nominatim). DISCOVERY ONLY: never books.
    # Both endpoints are KEYLESS (no API key, no billing, no credit card). Nominatim REQUIRES a
    # descriptive User-Agent (names the app only, no personal data). OSM has no ratings/price.
    osm_overpass_url: str = "https://overpass-api.de/api/interpreter"
    # Secondary Overpass instance tried automatically when the primary is busy/unreachable
    # (429/502/503/504/timeout/connect error). Both are keyless; NEVER point either at a mirror
    # that requires bypassing bot protection. Set to "" to disable failover.
    osm_overpass_fallback_url: str = "https://maps.mail.ru/osm/tools/overpass/api/interpreter"
    # Extra public Overpass mirrors (comma-separated), tried after the primary + fallback and
    # rotated between calls. Empty by default: the public mirrors surveyed were unusable — dead DNS
    # (overpass.osm.jp), a hard 403 (overpass.openstreetmap.fr), an empty database that returns
    # HTTP 200 with zero elements (overpass.osm.ch), or an anti-bot interstitial we must not bypass
    # (kumi.systems, private.coffee). Add one here only if it is keyless, returns real data, and
    # needs no bot-protection bypass. All keyless; NONE may require bypassing bot protection.
    osm_overpass_mirrors: str = ""
    # When every endpoint is busy, retry the whole set this many times with a short backoff.
    osm_overpass_attempts: int = 2
    osm_overpass_backoff_seconds: float = 0.5
    osm_nominatim_url: str = "https://nominatim.openstreetmap.org"
    osm_user_agent: str = "NaviGo-Bot/1.0 (portfolio project; restaurant discovery)"
    osm_language: str = "ar"
    osm_max_results: int = 8
    # Overall client timeout (geocode). Each Overpass attempt uses the shorter per-attempt timeout
    # below so retrying across several busy mirrors stays bounded instead of hanging.
    osm_timeout_seconds: float = 35.0
    osm_overpass_timeout_seconds: float = 12.0


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
