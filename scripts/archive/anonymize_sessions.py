"""Rename legacy session files `{user_id}__{site}.enc` to the hashed scheme `{token}__{site}.enc`,
so no raw user id remains in any file name. Encrypted CONTENTS are untouched.

    uv run python scripts/archive/anonymize_sessions.py          # dry run (prints what would change)
    uv run python scripts/archive/anonymize_sessions.py --apply  # perform the renames

A name is treated as legacy only if its id part is not already a 24-hex token. Idempotent.
"""

import re
import sys
from pathlib import Path

from app.adapters.session_store import user_token
from app.core.config import get_settings

_TOKEN = re.compile(r"^[0-9a-f]{24}$")


def main() -> int:
    apply = "--apply" in sys.argv
    d = Path(get_settings().storage_states_dir)
    if not d.exists():
        print(f"no session dir: {d}")
        return 0
    changed = 0
    for f in sorted(d.glob("*.enc")):
        base = f.name[:-4]
        if "__" not in base:
            continue
        uid, site = base.rsplit("__", 1)
        if _TOKEN.match(uid):
            continue  # already hashed
        target = d / f"{user_token(uid)}__{site}.enc"
        print(f"{'rename' if apply else 'would rename'}: {f.name} -> {target.name}")
        if apply:
            if target.exists():
                target.unlink()
            f.rename(target)
        changed += 1
    print(f"{changed} file(s) {'renamed' if apply else 'to rename'}; run with --apply to do it."
          if changed or not apply else "nothing to do")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
