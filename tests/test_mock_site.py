import re

import pytest
from fastapi.testclient import TestClient

from mock_site.main import app
from mock_site.state import STATE

ADMIN = {"X-Admin-Token": "admin"}


@pytest.fixture
def client():
    STATE.reset()
    with TestClient(app) as c:
        yield c


def login(c: TestClient, user="demo", pw="demo123"):
    r = c.post("/login", data={"username": user, "password": pw})
    assert r.status_code == 200 and "verification code" in r.text.lower()
    otp = c.get(f"/admin/otp/{user}", headers=ADMIN).json()["otp"]
    r = c.post("/otp", data={"code": otp})
    assert r.status_code == 200 and "Services" in r.text
    return r


def test_requires_login(client):
    r = client.get("/services", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_bad_password(client):
    r = client.post("/login", data={"username": "demo", "password": "nope"})
    assert r.status_code == 401


def test_wrong_otp(client):
    client.post("/login", data={"username": "demo", "password": "demo123"})
    r = client.post("/otp", data={"code": "000000x"})
    assert r.status_code == 401


def test_full_booking_flow(client):
    login(client)
    r = client.get("/services/passport/slots")
    ids = re.findall(r'data-slot-id="(\w+)"', r.text)
    assert len(ids) == 3
    r = client.post(f"/book/{ids[0]}", data={"full_name": "Demo User"})
    assert r.status_code == 200
    ref = re.search(r'data-testid="booking-ref">(MB-\w+)<', r.text).group(1)
    assert ref in [b["ref"] for b in client.get("/admin/bookings", headers=ADMIN).json()]
    # slot is gone from the list and cannot be booked twice
    assert ids[0] not in client.get("/services/passport/slots").text
    assert client.post(f"/book/{ids[0]}", data={"full_name": "x"}).status_code == 409


def test_paid_service_requires_payment_confirmation(client):
    login(client)
    slot = client.post("/admin/slots", headers=ADMIN, json={"service": "visa", "in_minutes": 60})
    sid = slot.json()["id"]
    assert client.post(f"/book/{sid}", data={"full_name": "D"}).status_code == 400
    r = client.post(f"/book/{sid}", data={"full_name": "D", "confirm_payment": "yes"})
    assert r.status_code == 200 and "MB-" in r.text


def test_admin_add_remove_slots_for_monitoring(client):
    login(client)
    assert 'data-testid="no-slots"' in client.get("/services/visa/slots").text
    sid = client.post("/admin/slots", headers=ADMIN, json={"service": "visa"}).json()["id"]
    assert sid in client.get("/services/visa/slots").text
    client.delete(f"/admin/slots/{sid}", headers=ADMIN)
    assert 'data-testid="no-slots"' in client.get("/services/visa/slots").text


def test_admin_requires_token(client):
    assert client.get("/admin/slots").status_code == 401


def test_captcha_blocks_login(client):
    client.post("/admin/captcha", params={"enabled": True}, headers=ADMIN)
    page = client.get("/login").text
    assert 'data-testid="captcha"' in page
    r = client.post("/login", data={"username": "demo", "password": "demo123"})
    assert r.status_code == 400


def test_expire_sessions(client):
    login(client)
    client.post("/admin/expire-sessions", headers=ADMIN)
    r = client.get("/services", follow_redirects=False)
    assert r.status_code == 303
