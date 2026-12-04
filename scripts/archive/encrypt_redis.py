"""One-time migration: encrypt legacy plaintext request values in Redis and apply TTLs.

    uv run python scripts/archive/encrypt_redis.py

Safe to re-run (already encrypted values are re-sealed with the current key). Prints counts only.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import redis

from app.agent.requests import RedisRequestStore
from app.core.config import get_settings


def main() -> int:
    r = redis.Redis.from_url(get_settings().redis_url.get_secret_value(), decode_responses=True)
    keys = r.keys("navigo:req:*")
    legacy = sum(1 for k in keys if (r.get(k) or "").startswith("{"))
    n = RedisRequestStore(r).reseal_all()
    left = sum(1 for k in r.keys("navigo:req:*") if (r.get(k) or "").startswith("{"))
    print(f"requests: {n} re-sealed ({legacy} were plaintext, {left} plaintext left)")
    return 0 if left == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
