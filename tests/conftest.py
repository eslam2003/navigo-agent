import os

import pytest
from cryptography.fernet import Fernet

# Tests must never depend on the developer's real .env secrets.
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST_TOKEN_NOT_REAL_xxxxxxxxxxxxxxxxxxxx")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("ENCRYPTION_KEY", Fernet.generate_key().decode())


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live test; set RUN_LIVE=1")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
