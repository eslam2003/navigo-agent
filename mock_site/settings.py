"""Mock site settings. Admin endpoints exist only when APP_ENV=local and ADMIN_TOKEN is set."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MockSiteSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "production"
    admin_token: SecretStr | None = None

    @property
    def admin_enabled(self) -> bool:
        return self.app_env == "local" and bool(
            self.admin_token and self.admin_token.get_secret_value()
        )


@lru_cache
def get_mock_settings() -> MockSiteSettings:
    return MockSiteSettings()
