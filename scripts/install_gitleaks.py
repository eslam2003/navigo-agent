"""Install a pinned, checksum-verified gitleaks into .tools/bin (git-ignored).

    uv run python scripts/install_gitleaks.py

The SHA-256 is pinned here (taken from the official release checksums file and re-verified
on 2026-11-29), so a tampered download is refused.
"""

import hashlib
import io
import platform
import sys
import urllib.request
import zipfile
from pathlib import Path

VERSION = "8.30.1"
ASSETS = {  # platform -> (asset name, sha256)
    "Windows-AMD64": (
        f"gitleaks_{VERSION}_windows_x64.zip",
        "d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e",
    ),
}
DEST = Path(__file__).resolve().parents[1] / ".tools" / "bin"


def main() -> int:
    key = f"{platform.system()}-{platform.machine()}"
    if key not in ASSETS:
        print(f"no pinned gitleaks build for {key}; install v{VERSION} and verify its checksum")
        return 1
    name, sha = ASSETS[key]
    url = f"https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/{name}"
    # Constant https URL; the download is verified by SHA-256.
    data = urllib.request.urlopen(url, timeout=120).read()  # nosec B310
    if hashlib.sha256(data).hexdigest() != sha:
        print("CHECKSUM MISMATCH: refusing to install gitleaks")
        return 1
    DEST.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        (DEST / "gitleaks.exe").write_bytes(z.read("gitleaks.exe"))
    print(f"gitleaks {VERSION} installed to {DEST} (checksum OK)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
