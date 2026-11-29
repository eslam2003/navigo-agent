#!/usr/bin/env sh
# Security gate (security part 7). Run: `make security`, or `sh scripts/security.sh` on Windows.
#   1) pip-audit: known vulnerabilities in the locked dependency set (uv.lock). Any finding fails.
#   2) bandit: static analysis of our code. MEDIUM or HIGH severity fails; LOW is reported only.
#      False positives are silenced per line with `# nosec <id>: <reason>`, never globally.
#   3) gitleaks: secrets anywhere in git history (if installed: scripts/install_gitleaks.py).
set -eu
cd "$(dirname "$0")/.."

PY=.venv/Scripts/python.exe; [ -x "$PY" ] || PY=.venv/bin/python
BIN=$(dirname "$PY")
export PYTHONIOENCODING=utf-8  # bandit's text report contains non-ASCII (Arabic texts)

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

echo "== pip-audit (uv.lock)"
uv export --frozen --no-hashes --no-emit-project --format requirements-txt -q > "$tmp/req.txt"
"$BIN/pip-audit" -r "$tmp/req.txt" --no-deps --disable-pip --progress-spinner off 2>/dev/null

echo "== bandit (fails on MEDIUM+)"
"$BIN/bandit" -q -r app mock_site scripts -ll
echo "bandit LOW findings (informational):"
"$BIN/bandit" -q -r app mock_site scripts -f custom \
  --msg-template '  {severity} {test_id} {relpath}:{line} {msg}' 2>/dev/null | grep '^  LOW' || true

echo "== gitleaks (git history)"
GL=.tools/bin/gitleaks.exe; [ -x "$GL" ] || GL=.tools/bin/gitleaks; [ -x "$GL" ] || GL=$(command -v gitleaks || true)
if [ -n "$GL" ]; then
  "$GL" git --redact --no-banner .
else
  echo "gitleaks not installed (scripts/install_gitleaks.py): skipped"
fi

echo "security: OK"
