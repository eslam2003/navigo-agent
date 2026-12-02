# Nusuk investigation (Phase A)

Status: **stopped. Nusuk refuses automated browsers (HTTP 406, code `01070019`). No adapter
will be written** (see Run 2). Personal use only (the owner's own account).
Nothing here automates any action on Nusuk.

## Method

- `playwright codegen --target python-async -o … --save-har=… https://www.nusuk.sa`, a headed
  browser with a fresh temporary profile. The owner clicked through the flow by hand.
- The raw recording and HAR stay outside the repo (`D:\temp\nusuk-raw`). They may hold
  cookies, tokens and typed values, so delete them after the investigation.
- Only the output of `scripts/redact_recording.py` was read. It drops typed values, e-mails,
  ID/phone-like numbers and long tokens. From the HAR it keeps only method, host, masked path,
  query parameter names, status, mime type, JSON key names and cookie/header names. No values
  were kept.

## Run 1 (2026-11-30): not logged in

Recorded flow (selectors from the redacted recording):

1. `https://www.nusuk.sa/`, then the cookie banner `button "قبول"`, then the close icon on a
   dialog.
2. `button "تسجيل الدخول"`. This opens a service selector on the same page; it is not a login
   form.
3. Card "أفراد — خدمات المواطنين والمقيمين والزوار".
4. Card "الروضة الشريفة — حجز زيارة للروضة الشريفة".
5. `button "المتابعة"`. This opens a **new tab** at
   `https://services.nusuk.sa/nusuk-svc/auth/login`.
6. That tab returned **HTTP 406** with a JSON body. Its `responseDesc` was "عذراً، حدث خطأ ما. يرجى
   التواصل مع فريق الدعم الفني" followed by a request reference, and there was no login page.
   This happened twice in a row (the owner retried).

The site's i18n bundle (`/assets/i18n/ar.json`) has `SERVICE_SELECTOR.RAWDAH` and
`PLATFORM_RAWDAH`, so the website does route Rawdah to a separate platform behind
`services.nusuk.sa`. We have not yet seen that platform, or whether it offers booking on the
web or only points to the app.

### Hosts seen

| Host | Role |
|---|---|
| `www.nusuk.sa` | Angular front end |
| `media.nusuk.sa` | Strapi CMS (`/cms/api/nsk-sa-*`, public content) |
| `services.nusuk.sa` | Services and auth (`/nusuk-svc/auth/login`) |

Third parties: google-analytics, googletagmanager, cloudflareinsights, open-meteo (weather
widget).

### Bot protection and limits observed

- **Cloudflare** on `www.nusuk.sa`: `server: cloudflare`, `cf-ray`, and the cookies
  `__cf_bm` (bot management) and `cf_clearance` (a passed challenge). It also loads the JS
  detection script `/cdn-cgi/challenge-platform/.../jsd/main.js` and posts to `.../jsd/oneshot/...`.
  No visible CAPTCHA appeared in this run.
- Cookie `TS0106e50c`: the `TS01…` pattern is typical of an F5 BIG-IP ASM/Advanced WAF
  (bot defense). This is likely, not confirmed.
- No rate-limit headers from Nusuk itself. The `x-ratelimit-*` headers in the HAR came from
  open-meteo.
- 7 image requests failed with `ERR_BLOCKED_BY_ORB`. This is a browser-side issue and
  irrelevant.

### Open question raised by the 406

The auth endpoint refused the Playwright-launched Chromium. We cannot tell yet whether it is:

- (a) a general outage;
- (b) a refusal of automated or unusual browsers, which is bot protection; or
- (c) a geo or other restriction.

**Next manual check:** the owner repeats steps 1–5 in their normal everyday browser.

- If the login page loads there, the 406 is bot protection against the automated browser.
  Under our rules we stop: we never try to evade bot protection.
- If it fails there too, retry later.

## Run 2 (2026-12-02): root cause of the 406

The owner confirmed that the same flow works in their everyday Chrome. `scripts/nusuk_probe.py`
then sent one request per variant, 6 s apart, from the same machine and the same IP. It used
no login and no cookies carried between variants.

| Variant | `www.nusuk.sa/` | `services.nusuk.sa/nusuk-svc/auth/login` | `navigator.webdriver` |
|---|---|---|---|
| httpx, honest UA, `Accept: */*` | — | **200** HTML (Nusuk SPA shell) | n/a |
| httpx, `Accept: text/html…` (navigation-like) | **200** | **200** HTML | n/a |
| httpx, `Accept: application/json` | — | **200** HTML | n/a |
| Playwright bundled Chromium, headless | **406** JSON | **406** JSON, code `01070019` | true |
| Playwright bundled Chromium, headed | 200 | **406** JSON, code `01070019` | true |
| Playwright + installed Google Chrome (stable), headed | 200 | **406** JSON, code `01070019` | true |
| Owner's everyday Chrome (manual, no automation) | 200 | works (owner report) | false |

Every 406 carries the same body: "عذراً، حدث خطأ ما. يرجى التواصل مع فريق الدعم الفني - 01070019".
All responses pass through Cloudflare (`server: cloudflare`, `cf-ray`).

### Factors ruled out

| Hypothesis | Evidence | Verdict |
|---|---|---|
| HTTP content negotiation (406 = Not Acceptable) | Three different `Accept` headers all get 200. Browsers send the same standard `Accept` as the owner's Chrome. | Ruled out |
| Network, IP, geo-blocking | Same machine and IP: plain HTTP gets 200 and the owner's Chrome works | Ruled out |
| Docker networking | All probes ran on the host. The Docker browser has no internet by design (`browsernet`), so it was never used. | Not involved |
| Browser build, version or missing dependencies | The installed stable Google Chrome gets the same 406 as the bundled Chromium | Ruled out |
| JavaScript not executing | Headed browsers load and run the home page (200) | Ruled out |
| Authentication requirement | The 406 comes before any login form is shown | Ruled out |
| **Automation itself** | Every variant driven by automation (`navigator.webdriver = true`) gets 406 with code `01070019`. Every variant without browser automation succeeds. Headless is refused even on the home page (its UA says `HeadlessChrome`). Headed runs are refused after the home page's Cloudflare JS detection (`/cdn-cgi/challenge-platform/.../jsd`) has run. | **Root cause** |

**Conclusion:** this is not a configuration error on our side. The platform deliberately
refuses automated browsers. Under the owner's rules ("never bypass bot protection; stop when
access is denied"), browser automation of Nusuk **stops here**.

### Approaches evaluated

| Approach | Result |
|---|---|
| Playwright, deterministic adapter | Refused (406 `01070019`) even before login. Not pursued further. |
| browser-use | Same automated browser, so it would get the same refusal. Also excluded by the owner's rule (no LLM for Nusuk). Not run. |
| `InteractiveLoginProvider` (headed browser launched by us) | The owner cannot even reach the login page in it (406). Implementing it would not help. |
| Hiding automation signals (stealth flags, patched `webdriver`, a real-Chrome profile over CDP, a Cloudflare lab to tune them) | **Rejected.** This is evading bot protection. |
| Raw HTTP calls to Nusuk's private APIs with a session copied from the owner's Chrome | **Rejected.** The SPA shell answering plain HTTP is not authorization. Using the private APIs would get around a restriction the platform applies to automated clients. |
| Official API | There is no public API for individuals. The Ministry's "Takamulat" (تكاملات) integration portal (2026) is for government and private entities, with risk assessment and data-sharing agreements. It does not fit a personal bot. |
| Human-in-the-loop (the owner books in the Nusuk app; NaviGo only reminds) | Supported and needs no access to Nusuk. Not built; waiting for the owner's decision. |

Official sources (the Ministry of Hajj e-service page) describe the Rawdah permit as an
app process: log in, choose the service, pick an available date and time, issue the permit. The
app has instant booking and a waitlist when no slots are free (Saudi Gazette, Jan 2025).

## Answers so far

| Question | Answer |
|---|---|
| Does Rawdah booking exist on the website? | The website has a Rawdah entry in its service selector. It hands off to `services.nusuk.sa` login. Not yet seen past login. |
| Pages / buttons | `www.nusuk.sa` → "تسجيل الدخول" → "أفراد" → "الروضة الشريفة" → "المتابعة" → new tab `services.nusuk.sa/nusuk-svc/auth/login` |
| API calls | Only public CMS calls so far, plus `GET /nusuk-svc/auth/login` → 406 |
| Waitlist? | Unknown (not reached) |
| CAPTCHA / bot protection | Cloudflare bot management with JS detection, and likely an F5 WAF. No visible CAPTCHA. Automated browsers are refused with 406 `01070019` (Run 2). |
| Rate limits | None visible yet |

## Rules agreed for Nusuk (to enforce in code if an adapter is approved)

- Only the owner's Telegram ID (`ADMIN_USER_IDS`) may use the Nusuk hosts. Everyone else is
  refused.
- `InteractiveLoginProvider`: the owner logs in in a headed browser, and only the encrypted
  `storage_state` is saved. The password never passes through Telegram or our code.
- Deterministic Playwright only. No browser-use and no LLM. Nothing from Nusuk (content,
  screenshots, personal data) goes to Gemini.
- Never solve or bypass CAPTCHA or bot protection. Stop and tell the owner.
- Monitoring:
  - at least 15 min between checks, plus jitter;
  - a daily cap (about 40 checks);
  - back off for hours on any error, 403, 429 or 406.
- Booking only after the owner presses the Telegram button.
