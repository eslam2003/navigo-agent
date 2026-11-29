import os

import pytest
from cryptography.fernet import Fernet

# Offline tests must never depend on the developer's real .env secrets.
# Live tests (RUN_LIVE=1) read the real values from .env via pydantic-settings.
os.environ["APP_ENV"] = "local"
os.environ["ADMIN_TOKEN"] = "test-admin-token"

if os.environ.get("RUN_LIVE") != "1":
    os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TEST_TOKEN_NOT_REAL_xxxxxxxxxxxxxxxxxxxx"
    os.environ["GEMINI_API_KEY"] = "test-gemini-key"
    os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live test; set RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
