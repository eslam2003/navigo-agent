"""Record the CURRENTLY configured secrets as leaked (fingerprints only).

    uv run python scripts/archive/record_leak.py 2026-11-28 telegram_bot_token gemini_api_key

Reads the values from .env via get_settings(), stores only fingerprints (see app.core.startup)
in security/leaked_fingerprints.json, and prints nothing derived from them. After that, any
process started with APP_ENV=production refuses to run until those secrets are rotated.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.core.startup import CHECKED, LEAKS_FILE, _values, fingerprint, load_leaks


def main(argv: list[str]) -> int:
    if len(argv) < 3 or any(n not in CHECKED for n in argv[2:]):
        print(f"usage: record_leak.py <YYYY-MM-DD> {{{'|'.join(CHECKED)}}}...")
        return 2
    date, names = argv[1], argv[2:]
    s = get_settings()
    leaks = load_leaks()
    incident = next((i for i in leaks["incidents"] if i["date"] == date), None)
    if incident is None:
        incident = {"date": date, "fingerprints": {}}
        leaks["incidents"].append(incident)
    for name in names:
        prints = incident["fingerprints"].setdefault(name, [])
        for value in _values(s, name):
            fp = fingerprint(value)
            if fp not in prints:
                prints.append(fp)
        print(f"{name}: recorded for incident {date}")
    LEAKS_FILE.parent.mkdir(exist_ok=True)
    LEAKS_FILE.write_text(json.dumps(leaks, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
