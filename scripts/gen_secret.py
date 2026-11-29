"""Generate secrets straight into .env. Prints variable NAMES only, never values.

    uv run python scripts/gen_secret.py POSTGRES_PASSWORD POSTGRES_APP_PASSWORD REDIS_PASSWORD
    uv run python scripts/gen_secret.py --compose-urls          # DATABASE_URL, REDIS_URL, ...
    uv run python scripts/gen_secret.py ENCRYPTION_KEYS --fernet --prepend   # key rotation
    uv run python scripts/gen_secret.py REDIS_PASSWORD --force               # rotate a password

Existing values are kept unless --force (replace) or --prepend (new,old key ring).
"""

import argparse
import secrets
import sys
from pathlib import Path

ENV = Path(__file__).resolve().parents[1] / ".env"


def read_env(path: Path) -> tuple[list[str], dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    values = {}
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip()
    return lines, values


def write_env(path: Path, lines: list[str], updates: dict[str, str]) -> None:
    done = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else None
        if key in updates and not line.lstrip().startswith("#"):
            out.append(f"{key}={updates[key]}")
            done.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def new_value(fernet: bool) -> str:
    if fernet:
        from cryptography.fernet import Fernet

        return Fernet.generate_key().decode()
    return secrets.token_urlsafe(32)  # URL-safe: usable inside connection URLs


def compose_urls(v: dict[str, str], host: str) -> dict[str, str]:
    missing = [k for k in ("POSTGRES_PASSWORD", "POSTGRES_APP_PASSWORD", "REDIS_PASSWORD")
               if not v.get(k)]  # fmt: skip
    if missing:
        sys.exit(f"generate these first: {', '.join(missing)}")
    db = f"{host}:5432/booking"
    return {
        "DATABASE_URL": f"postgresql+asyncpg://navigo_app:{v['POSTGRES_APP_PASSWORD']}@{db}",
        "DATABASE_ADMIN_URL": f"postgresql+asyncpg://booking:{v['POSTGRES_PASSWORD']}@{db}",
        "REDIS_URL": f"redis://:{v['REDIS_PASSWORD']}@{host}:6379/0",
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("names", nargs="*")
    p.add_argument("--fernet", action="store_true", help="a Fernet key instead of a password")
    p.add_argument("--force", action="store_true", help="replace an existing value")
    p.add_argument("--prepend", action="store_true", help="key ring: NAME=new,old")
    p.add_argument("--compose-urls", action="store_true")
    p.add_argument("--host", default="localhost")
    p.add_argument("--env", type=Path, default=ENV)
    a = p.parse_args()

    lines, values = read_env(a.env)
    updates: dict[str, str] = {}
    for name in a.names:
        old = values.get(name, "")
        if old and not (a.force or a.prepend):
            print(f"{name}: exists, kept (use --force to replace)")
            continue
        new = new_value(a.fernet)
        updates[name] = f"{new},{old}" if a.prepend and old else new
        print(f"{name}: {'rotated (new key first)' if a.prepend and old else 'generated'}")
    if a.compose_urls:
        urls = compose_urls({**values, **updates}, a.host)
        updates.update(urls)
        print(f"{', '.join(urls)}: written")
    if updates:
        write_env(a.env, lines, updates)


if __name__ == "__main__":
    main()
