"""Redact a Playwright codegen recording + HAR before anyone (or any LLM) reads them.

    python scripts/redact_recording.py RAW_DIR OUT_DIR

RAW_DIR holds `recording.py` (codegen output) and `session.har` (--save-har). Both may contain
passwords, OTPs, cookies, tokens and personal data, so they must stay outside the repo and be
deleted after use. This script writes to OUT_DIR:

- `recording.redacted.py`: every typed value (fill/type/press_sequentially) replaced, plus
  e-mails, phone/ID-like digit runs and long tokens anywhere in the script.
- `har-summary.md`: one line per request with method, host, path (ids masked), query parameter
  NAMES, status and mime type. Request/response JSON bodies are reduced to their key names.
  No header values, no cookie values, no body values. Separately lists cookie NAMES, notable
  response headers (rate limits, bot protection, CDN) and anything CAPTCHA-like.
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

R = "<REDACTED>"

_TYPED = re.compile(
    r"""(\.(?:fill|type|press_sequentially|set_input_files)\(\s*)(["'])(?:\\.|(?!\2).)*\2""", re.S
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_DIGITS = re.compile(r"(?<!\w)\+?\d[\d\s-]{6,}\d(?!\w)")  # phones, national IDs, OTPs, passports
_TOKEN = re.compile(r"[A-Za-z0-9_\-]{32,}")  # JWT parts, session ids, hashes
_SEGMENT_ID = re.compile(r"^(?:\d+|[0-9a-fA-F-]{16,}|[A-Za-z0-9_\-]{24,})$")

INTERESTING_HEADERS = (
    "retry-after",
    "x-ratelimit",
    "ratelimit",
    "server",
    "x-cdn",
    "cf-ray",
    "cf-mitigated",
    "x-akamai",
    "akamai",
    "x-iinfo",
    "x-cache",
    "x-amz-cf",
    "x-azure-ref",
    "content-security-policy",
)
CAPTCHA_HINTS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "challenge",
    "arkose",
    "funcaptcha",
    "geetest",
    "_abck",
    "bm_sz",
    "akam",
    "incap",
    "__cf_bm",
    "datadome",
    "perimeterx",
    "_px",
    "kasada",
    "shape",
)


def scrub(text: str) -> str:
    text = _EMAIL.sub(R, text)
    text = _DIGITS.sub(R, text)
    return _TOKEN.sub(R, text)


def redact_script(src: str) -> str:
    src = _TYPED.sub(lambda m: f'{m.group(1)}"{R}"', src)
    return scrub(src)


def mask_path(path: str) -> str:
    return "/".join(":id" if _SEGMENT_ID.match(p) else scrub(p) for p in path.split("/"))


def json_keys(text: str | None, depth: int = 2) -> str:
    if not text:
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        return "(non-JSON)"

    def walk(v, d):
        if isinstance(v, dict):
            if d == 0:
                return "{…}"
            return "{" + ", ".join(f"{scrub(k)}: {walk(x, d - 1)}" for k, x in v.items()) + "}"
        if isinstance(v, list):
            return f"[{walk(v[0], d) if v else ''}]×{len(v)}"
        return type(v).__name__

    return walk(data, depth)


def summarize_har(har: dict) -> str:
    entries = har.get("log", {}).get("entries", [])
    lines = ["# HAR summary (redacted)", "", f"{len(entries)} requests", ""]
    hosts = Counter()
    cookies: set[str] = set()
    headers: dict[str, set[str]] = {}
    captcha: set[str] = set()
    status = Counter()
    lines.append(
        "| # | method | host | path | query names | status | type | req keys | resp keys |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for i, e in enumerate(entries, 1):
        req, resp = e.get("request", {}), e.get("response", {})
        u = urlsplit(req.get("url", ""))
        hosts[u.hostname] += 1
        st = resp.get("status")
        status[st] += 1
        mime = (resp.get("content", {}).get("mimeType") or "").split(";")[0]
        for c in req.get("cookies", []) + resp.get("cookies", []):
            cookies.add(c.get("name", ""))
        for h in req.get("headers", []) + resp.get("headers", []):
            name = h.get("name", "").lower()
            if name == "cookie":
                cookies.update(p.split("=", 1)[0].strip() for p in h.get("value", "").split(";"))
            if name == "set-cookie":
                cookies.add(h.get("value", "").split("=", 1)[0].strip())
        for h in resp.get("headers", []):
            name = h.get("name", "").lower()
            if any(name.startswith(x) for x in INTERESTING_HEADERS):
                # Values of these headers are infrastructure info, not personal data; still scrub.
                headers.setdefault(name, set()).add(scrub(h.get("value", ""))[:120])
        blob = (req.get("url", "") + " " + " ".join(cookies)).lower()
        for hint in CAPTCHA_HINTS:
            if hint in blob:
                captcha.add(hint)
        is_api = mime in ("application/json", "text/json") or "/api" in u.path
        if not is_api and mime not in ("text/html",) and st and st < 400:
            continue  # skip static assets in the table (still counted above)
        q = ",".join(sorted({k for k, _ in parse_qsl(u.query, keep_blank_values=True)}))
        post = req.get("postData", {}) or {}
        rk = json_keys(post.get("text")) if post else ""
        sk = json_keys(resp.get("content", {}).get("text")) if is_api else ""
        cells = [str(i), req.get("method", ""), u.hostname or "", mask_path(u.path), scrub(q)]
        cells += [str(st), mime, rk, sk]
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    lines += ["", "## Hosts", ""] + [f"- {h}: {n}" for h, n in hosts.most_common()]
    lines += ["", "## Status codes", ""] + [f"- {s}: {n}" for s, n in sorted(status.items())]
    lines += ["", "## Cookie names (values never kept)", ""] + [
        f"- {scrub(c)}" for c in sorted(cookies) if c
    ]
    lines += ["", "## Notable response headers", ""]
    for name, vals in sorted(headers.items()):
        lines.append(f"- {name}: {' / '.join(sorted(vals))[:300]}")
    lines += ["", "## CAPTCHA / bot-protection hints", ""]
    lines += [f"- {h}" for h in sorted(captcha)] or ["- none found"]
    return "\n".join(lines) + "\n"


def main() -> int:
    raw, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rec = raw / "recording.py"
    if rec.exists():
        text = redact_script(rec.read_text(encoding="utf-8"))
        (out / "recording.redacted.py").write_text(text, encoding="utf-8")
        print("wrote recording.redacted.py")
    har = raw / "session.har"
    if har.exists():
        data = json.loads(har.read_text(encoding="utf-8"))
        (out / "har-summary.md").write_text(summarize_har(data), encoding="utf-8")
        print("wrote har-summary.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
