"""Pre-commit guard: fail if any secret value from .env appears in staged files.

Install: git config core.hooksPath .githooks
"""

import subprocess
import sys
from pathlib import Path

SECRET_KEYS = {"TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "ENCRYPTION_KEY", "ADMIN_TOKEN"}


def load_secrets(env_file: Path) -> list[str]:
    if not env_file.exists():
        return []
    values = []
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split("=", 1)
        v = v.split("#", 1)[0].strip().strip("'\"")
        if k.strip() in SECRET_KEYS and len(v) >= 12:
            values.append(v)
    return values


def main() -> int:
    secrets = load_secrets(Path(".env"))
    if not secrets:
        return 0
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    bad = []
    for name in staged:
        if name == ".env":
            bad.append(f"{name} (must never be committed)")
            continue
        blob = subprocess.run(["git", "show", f":{name}"], capture_output=True, check=False).stdout
        text = blob.decode("utf-8", errors="ignore")
        if any(s in text for s in secrets):
            bad.append(name)
    if bad:
        print("SECRET LEAK BLOCKED in:", *bad, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
