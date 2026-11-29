"""Guard against committing secrets: any secret VALUE from .env in staged files (pre-commit) or
anywhere in the git history (--history). Values are never printed.

Install the hook: git config core.hooksPath .githooks   (the hook also runs gitleaks)
Full history:     uv run python scripts/check_secrets.py --history
"""

import subprocess
import sys
from pathlib import Path

SECRET_KEYS = {
    "TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "ENCRYPTION_KEY", "ENCRYPTION_KEYS", "ADMIN_TOKEN",
    "POSTGRES_PASSWORD", "POSTGRES_APP_PASSWORD", "REDIS_PASSWORD",
}  # fmt: skip


def load_secrets(env_file: Path) -> list[str]:
    if not env_file.exists():
        return []
    values = []
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split("=", 1)
        v = v.split("#", 1)[0].strip().strip("'\"")
        if k.strip() in SECRET_KEYS:
            # key rings (ENCRYPTION_KEYS=new,old): every key is a secret on its own
            values += [part.strip() for part in v.split(",") if len(part.strip()) >= 12]
    return values


def scan_history(secrets: list[str]) -> list[str]:
    """Commits (short hashes) whose patch contains a secret value, across all refs."""
    log = subprocess.run(
        ["git", "log", "--all", "-p", "--no-color", "--format=@@COMMIT %h"],
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8", errors="ignore")
    hits = []
    for chunk in log.split("@@COMMIT ")[1:]:
        commit = chunk.split("\n", 1)[0].strip()
        if any(s in chunk for s in secrets):
            hits.append(commit)
    return hits


def main() -> int:
    secrets = load_secrets(Path(".env"))
    if not secrets:
        return 0
    if "--history" in sys.argv:
        hits = scan_history(secrets)
        print(f"history: {len(secrets)} secret values checked, "
              f"{'FOUND in commits: ' + ', '.join(hits) if hits else 'none found'}")  # fmt: skip
        return 1 if hits else 0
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
