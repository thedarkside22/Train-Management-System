"""Phase 3 - Black-box tests, part 2.

FR-04 payments (ticket price and refund), FR-05 trip tracking and
NFR-01 data security and privacy. NFR-02 (multi-platform) is checked by hand
on real devices, so it has no code here.

Each test is named after its case ID in the Phase 3 report (BB-PAY-xx,
BB-TRK-xx, BB-SEC-xx). The cases come from the requirements only and are sent
through the public HTTP API, the same way the website calls it.

A case that found a defect is marked xfail with the defect ID. The pipeline
stays green, and the mark is removed once the defect is fixed.
"""

from datetime import date, timedelta

import pytest

PASSWORD = "Password1"


# ---------- helpers ----------

def _train(client, headers, name="T1", seats=50):
    r = client.post("/api/trains/", headers=headers, json={
        "name": name, "train_type": "Metro", "total_seats": seats, "status": "active"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _schedule(client, headers, train_id, days_ahead=10, price=100.0):
    r = client.post("/api/schedules/", headers=headers, json={
        "train_id": train_id, "origin": "Riyadh", "destination": "Jeddah",
        "departure_date": (date.today() + timedelta(days=days_ahead)).isoformat(),
        "departure_time": "08:00:00", "arrival_time": "12:00:00", "ticket_price": price})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _rider(client, headers, national_id="1012345678"):
    r = client.post("/api/passengers/", headers=headers, json={
        "full_name": "Sara Khalid", "national_id": national_id,
        "phone": "0501234567", "email": f"p{national_id}@example.com"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _book(client, headers, pid, sid):
    return client.post("/api/reservations/", headers=headers,
                       json={"passenger_id": pid, "schedule_id": sid})


def _reservation_id(client, headers, ref):
    return client.get(f"/api/reservations/ref/{ref}", headers=headers).json()["id"]


def _register(client, username, password=PASSWORD, email=None, **extra):
    body = {"username": username, "email": email or f"{username}@example.com",
            "password": password, "full_name": "Test User"}
    body.update(extra)
    return client.post("/api/auth/register", json=body)


# ---------- FR-04: payments (ticket price and refund) ----------

def test_bb_pay_01_ticket_price_recorded(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers), price=100.0)
    pid = _rider(client, staff_headers)
    r = _book(client, staff_headers, pid, sid)
    assert r.status_code == 201
    assert r.json()["price_paid"] == 100.0


@pytest.mark.parametrize("days_ahead, pct, amount", [
    pytest.param(7, 1.0, 100.0, id="BB-PAY-02-7days"),
    pytest.param(6, 0.75, 75.0, id="BB-PAY-02-6days"),
    pytest.param(3, 0.75, 75.0, id="BB-PAY-03-3days"),
    pytest.param(2, 0.5, 50.0, id="BB-PAY-03-2days"),
    pytest.param(1, 0.5, 50.0, id="BB-PAY-04-1day"),
    pytest.param(0, 0.0, 0.0, id="BB-PAY-04-0days"),
])
def test_bb_pay_02_to_04_refund_boundaries(client, admin_headers, staff_headers,
                                          days_ahead, pct, amount):
    sid = _schedule(client, admin_headers, _train(client, admin_headers), days_ahead=days_ahead)
    pid = _rider(client, staff_headers)
    ref = _book(client, staff_headers, pid, sid).json()["booking_reference"]
    r = client.delete(f"/api/reservations/{_reservation_id(client, staff_headers, ref)}",
                      headers=staff_headers)
    assert r.status_code == 200, r.text
    assert r.json()["refund_percentage"] == pct
    assert r.json()["refund_amount"] == amount


def test_bb_pay_05_second_cancel_gives_no_second_refund(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    pid = _rider(client, staff_headers)
    ref = _book(client, staff_headers, pid, sid).json()["booking_reference"]
    rid = _reservation_id(client, staff_headers, ref)
    assert client.delete(f"/api/reservations/{rid}", headers=staff_headers).status_code == 200
    assert client.delete(f"/api/reservations/{rid}", headers=staff_headers).status_code == 409


# ---------- FR-05: track and complete trips ----------

def test_bb_trk_01_lookup_by_reference(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    pid = _rider(client, staff_headers)
    ref = _book(client, staff_headers, pid, sid).json()["booking_reference"]
    r = client.get(f"/api/reservations/ref/{ref}", headers=staff_headers)
    assert r.status_code == 200
    assert r.json()["status"] == "confirmed"
    assert client.get("/api/reservations/ref/TRN-000000", headers=staff_headers).status_code == 404


def test_bb_trk_02_status_changes_to_cancelled(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    pid = _rider(client, staff_headers)
    ref = _book(client, staff_headers, pid, sid).json()["booking_reference"]
    client.delete(f"/api/reservations/{_reservation_id(client, staff_headers, ref)}",
                  headers=staff_headers)
    assert client.get(f"/api/reservations/ref/{ref}", headers=staff_headers).json()["status"] == "cancelled"
    assert client.get(f"/api/schedules/{sid}", headers=staff_headers).json()["available_seats"] == 50


def test_bb_trk_03_rider_history_lists_all_trips(client, admin_headers, staff_headers):
    tid = _train(client, admin_headers)
    s1 = _schedule(client, admin_headers, tid, days_ahead=10)
    s2 = _schedule(client, admin_headers, tid, days_ahead=12)
    pid = _rider(client, staff_headers)
    _book(client, staff_headers, pid, s1)
    _book(client, staff_headers, pid, s2)
    r = client.get(f"/api/passengers/{pid}/bookings", headers=staff_headers)
    assert r.status_code == 200
    assert r.json()["summary"]["total_bookings"] == 2
    assert len(r.json()["bookings"]) == 2


@pytest.mark.xfail(reason="D2: booking again after a cancellation returns HTTP 500")
def test_bb_trk_04_book_again_after_cancel(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    pid = _rider(client, staff_headers)
    ref = _book(client, staff_headers, pid, sid).json()["booking_reference"]
    client.delete(f"/api/reservations/{_reservation_id(client, staff_headers, ref)}",
                  headers=staff_headers)
    assert _book(client, staff_headers, pid, sid).status_code == 201


@pytest.mark.xfail(reason="D3: there is no completed status, so finished trips cannot be tracked")
def test_bb_trk_05_list_completed_trips(client, staff_headers):
    r = client.get("/api/reservations/", headers=staff_headers, params={"status": "completed"})
    assert r.status_code == 200


# ---------- NFR-01: data security and privacy ----------

def test_bb_sec_01_private_data_needs_login(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/passengers/1").status_code == 401


def test_bb_sec_02_staff_cannot_open_admin_dashboard(client, staff_headers):
    assert client.get("/api/dashboard/stats", headers=staff_headers).status_code == 403


@pytest.mark.xfail(reason="F2 (Phase 2): public registration accepts role admin")
def test_bb_sec_03_public_register_cannot_create_admin(client):
    r = _register(client, "eve", role="admin")
    assert r.status_code == 422 or r.json().get("role") == "staff"


@pytest.mark.xfail(reason="D4: no limit on failed logins")
def test_bb_sec_04_login_blocked_after_many_failures(client, staff_token):
    for _ in range(12):
        client.post("/api/auth/login", data={"username": "staff1", "password": "Wrong1234"})
    r = client.post("/api/auth/login", data={"username": "staff1", "password": PASSWORD})
    assert r.status_code == 429


@pytest.mark.parametrize("username, password, email, expected", [
    pytest.param("user_01", "password1", "u1@example.com", 422, id="no_capital"),
    pytest.param("user_02", "PASSWORD1", "u2@example.com", 422, id="no_small_letter"),
    pytest.param("user_03", "Passwordd", "u3@example.com", 422, id="no_digit"),
    pytest.param("user_04", "Password1", "ali.example.com", 422, id="email_no_at"),
    pytest.param("user_05", "Password1", "ali@", 422, id="email_no_domain"),
    pytest.param("user_06", "Password1", "ali@example.com", 201, id="all_valid"),
])
def test_bb_sec_05_input_rules(client, username, password, email, expected):
    assert _register(client, username, password=password, email=email).status_code == expected


@pytest.mark.xfail(reason="F3 (Phase 2): every logged-in account sees full national IDs")
def test_bb_sec_06_national_id_hidden_in_passenger_list(client, staff_headers):
    _rider(client, staff_headers, national_id="1012345678")
    items = client.get("/api/passengers/", headers=staff_headers).json()["items"]
    assert "1012345678" not in str(items)
