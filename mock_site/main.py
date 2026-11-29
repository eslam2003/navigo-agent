"""Mock booking site: login -> fake OTP -> services -> slots -> booking form -> confirmation.

Admin API (header `X-Admin-Token: $ADMIN_TOKEN`) adds or removes slots and toggles CAPTCHA, so
monitoring and pause flows can be tested. It exists only when APP_ENV=local (404 otherwise).
This is the ONLY site the agent may target during development.

Run: uv run uvicorn mock_site.main:app --port 8001
"""

import logging
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from mock_site.settings import get_mock_settings
from mock_site.state import STATE, Booking

log = logging.getLogger("mock_site")
SESSION_COOKIE = "mb_session"
PRE_COOKIE = "mb_pre"

app = FastAPI(title="MockBook")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def render(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def current_user(mb_session: Annotated[str | None, Cookie()] = None) -> str | None:
    return STATE.user_for(mb_session)


def to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


# ---------------------------------------------------------------- auth


@app.get("/", response_class=HTMLResponse)
def index(user: Annotated[str | None, Depends(current_user)]):
    return RedirectResponse("/services" if user else "/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html", captcha=STATE.captcha_enabled, error=None)


@app.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    captcha: Annotated[str | None, Form()] = None,
):
    if STATE.captcha_enabled and captcha != "human":
        return render(
            request, "login.html", 400, captcha=True, error="Please complete the CAPTCHA."
        )
    if STATE.users.get(username) != password:
        return render(
            request, "login.html", 401, captcha=STATE.captcha_enabled, error="Invalid credentials."
        )
    otp = f"{secrets.randbelow(1_000_000):06d}"
    pre = secrets.token_urlsafe(16)
    STATE.pending_otp[pre] = (username, otp)
    STATE.last_otp[username] = otp
    log.warning("MOCK OTP for %s: %s", username, otp)  # simulates the SMS
    resp = RedirectResponse("/otp", status_code=303)
    resp.set_cookie(PRE_COOKIE, pre, httponly=True)
    return resp


@app.get("/otp", response_class=HTMLResponse)
def otp_page(request: Request, mb_pre: Annotated[str | None, Cookie()] = None):
    if not mb_pre or mb_pre not in STATE.pending_otp:
        return to_login()
    return render(request, "otp.html", error=None)


@app.post("/otp", response_class=HTMLResponse)
def otp_submit(
    request: Request,
    code: Annotated[str, Form()],
    mb_pre: Annotated[str | None, Cookie()] = None,
):
    if not mb_pre or mb_pre not in STATE.pending_otp:
        return to_login()
    username, expected = STATE.pending_otp[mb_pre]
    if code.strip() != expected:
        return render(request, "otp.html", 401, error="Wrong code.")
    del STATE.pending_otp[mb_pre]
    resp = RedirectResponse("/services", status_code=303)
    resp.set_cookie(SESSION_COOKIE, STATE.new_session(username), httponly=True)
    resp.delete_cookie(PRE_COOKIE)
    return resp


@app.get("/logout")
def logout(mb_session: Annotated[str | None, Cookie()] = None):
    STATE.sessions.pop(mb_session or "", None)
    resp = to_login()
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ---------------------------------------------------------------- booking


@app.get("/services", response_class=HTMLResponse)
def services(request: Request, user: Annotated[str | None, Depends(current_user)]):
    if not user:
        return to_login()
    return render(request, "services.html", user=user, services=STATE.services.values())


@app.get("/services/{code}/slots", response_class=HTMLResponse)
def slots(request: Request, code: str, user: Annotated[str | None, Depends(current_user)]):
    if not user:
        return to_login()
    svc = STATE.services.get(code)
    if not svc:
        raise HTTPException(404, "Unknown service")
    return render(request, "slots.html", user=user, service=svc, slots=STATE.free_slots(code))


@app.get("/book/{slot_id}", response_class=HTMLResponse)
def book_form(request: Request, slot_id: str, user: Annotated[str | None, Depends(current_user)]):
    if not user:
        return to_login()
    slot = STATE.slots.get(slot_id)
    if not slot or slot.booked_ref:
        return render(
            request, "error.html", 409, user=user, message="This slot is no longer available."
        )
    return render(
        request, "book.html", user=user, slot=slot, service=STATE.services[slot.service], error=None
    )


@app.post("/book/{slot_id}", response_class=HTMLResponse)
def book_submit(
    request: Request,
    slot_id: str,
    user: Annotated[str | None, Depends(current_user)],
    full_name: Annotated[str, Form()],
    confirm_payment: Annotated[str | None, Form()] = None,
):
    if not user:
        return to_login()
    slot = STATE.slots.get(slot_id)
    if not slot or slot.booked_ref:
        return render(
            request, "error.html", 409, user=user, message="This slot is no longer available."
        )
    svc = STATE.services[slot.service]
    if svc.fee and confirm_payment != "yes":
        return render(
            request,
            "book.html",
            400,
            user=user,
            slot=slot,
            service=svc,
            error="You must confirm the payment.",
        )
    ref = "MB-" + secrets.token_hex(3).upper()
    slot.booked_ref = ref
    STATE.bookings[ref] = Booking(ref, user, slot.id, full_name, bool(svc.fee), datetime.now())
    return render(request, "confirmation.html", user=user, ref=ref, slot=slot, service=svc)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ---------------------------------------------------------------- admin (testing only)


def require_admin(x_admin_token: Annotated[str | None, Header()] = None) -> None:
    settings = get_mock_settings()
    if not settings.admin_enabled:
        raise HTTPException(404, "Not Found")  # admin API doesn't exist outside APP_ENV=local
    expected = settings.admin_token.get_secret_value()  # type: ignore[union-attr]
    if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
        raise HTTPException(401, "Bad admin token")


admin = Depends(require_admin)


class SlotIn(BaseModel):
    service: str
    start: datetime | None = None
    in_minutes: int | None = None


def slot_out(s) -> dict:
    return {"id": s.id, "service": s.service, "start": s.start.isoformat(), "booked": s.booked_ref}


@app.get("/admin/slots", dependencies=[admin])
def admin_list_slots():
    return [slot_out(s) for s in sorted(STATE.slots.values(), key=lambda s: s.start)]


@app.post("/admin/slots", dependencies=[admin], status_code=201)
def admin_add_slot(
    body: SlotIn | None = None,
    service: str | None = None,
    in_minutes: int | None = None,
):
    """JSON body, or query params (?service=visa&in_minutes=60) for shell-friendly curl."""
    if body is None:
        if not service:
            raise HTTPException(422, "service is required")
        body = SlotIn(service=service, in_minutes=in_minutes)
    if body.service not in STATE.services:
        raise HTTPException(404, "Unknown service")
    start = body.start or datetime.now().replace(second=0, microsecond=0) + timedelta(
        minutes=body.in_minutes if body.in_minutes is not None else 24 * 60
    )
    return slot_out(STATE.add_slot(body.service, start))


@app.delete("/admin/slots/{slot_id}", dependencies=[admin])
def admin_delete_slot(slot_id: str):
    if STATE.slots.pop(slot_id, None) is None:
        raise HTTPException(404, "No such slot")
    return {"deleted": slot_id}


@app.delete("/admin/services/{code}/slots", dependencies=[admin])
def admin_clear_service(code: str):
    ids = [i for i, s in STATE.slots.items() if s.service == code and not s.booked_ref]
    for i in ids:
        del STATE.slots[i]
    return {"deleted": len(ids)}


@app.get("/admin/otp/{username}", dependencies=[admin])
def admin_last_otp(username: str):
    if username not in STATE.last_otp:
        raise HTTPException(404, "No OTP issued")
    return {"username": username, "otp": STATE.last_otp[username]}


@app.post("/admin/captcha", dependencies=[admin])
def admin_captcha(enabled: bool):
    STATE.captcha_enabled = enabled
    return {"captcha_enabled": enabled}


@app.post("/admin/expire-sessions", dependencies=[admin])
def admin_expire_sessions():
    n = len(STATE.sessions)
    STATE.sessions.clear()
    return {"expired": n}


@app.get("/admin/bookings", dependencies=[admin])
def admin_bookings():
    return [
        {"ref": b.ref, "user": b.username, "slot": b.slot_id, "name": b.full_name, "paid": b.paid}
        for b in STATE.bookings.values()
    ]


@app.post("/admin/reset", dependencies=[admin])
def admin_reset(seed: bool = True):
    STATE.reset(seed_slots=seed)
    return {"reset": True, "seeded": seed}
