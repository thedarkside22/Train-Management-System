"""Phase 3 - Black-box tests, part 1 (FR-01 accounts, FR-02 reservations, FR-03 trips and routes).

Each test is named after its test case ID in the Phase 3 document (BB-ACC-xx, BB-BKG-xx, BB-TRP-xx).
The cases were designed from the requirements only (equivalence partitioning, boundary value
analysis and a decision table) and are run through the public HTTP API.
"""

from datetime import date, timedelta

import pytest

PASSWORD = "Password1"


# ---------- helpers ----------

def _register(client, username="ali_01", email=None, password=PASSWORD):
    return client.post("/api/auth/register", json={
        "username": username,
        "email": email or f"{username}@example.com",
        "password": password,
        "full_name": "Ali Ahmed",
    })


def _rider(national_id="1012345678"):
    return {"full_name": "Sara Khalid", "national_id": national_id,
            "phone": "0501234567", "email": f"p{national_id}@example.com"}


def _train(client, headers, name, seats):
    r = client.post("/api/trains/", headers=headers, json={
        "name": name, "train_type": "Metro", "total_seats": seats, "status": "active"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _schedule(client, headers, train_id, origin="Riyadh", destination="Jeddah",
              days_ahead=10, dep_time="08:00:00"):
    r = client.post("/api/schedules/", headers=headers, json={
        "train_id": train_id, "origin": origin, "destination": destination,
        "departure_date": (date.today() + timedelta(days=days_ahead)).isoformat(),
        "departure_time": dep_time, "arrival_time": "12:00:00", "ticket_price": 150.0})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _add_rider(client, headers, national_id):
    r = client.post("/api/passengers/", headers=headers, json=_rider(national_id))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _book(client, headers, pid, sid):
    return client.post("/api/reservations/", headers=headers, json={"passenger_id": pid, "schedule_id": sid})


def _seats(client, headers, sid):
    return client.get(f"/api/schedules/{sid}", headers=headers).json()["available_seats"]


# =====================================================================
# FR-01  User accounts  (staff accounts + rider records)
# =====================================================================

def test_bb_acc_01_valid_registration(client):
    r = _register(client)
    assert r.status_code == 201 and r.json()["role"] == "staff"


def test_bb_acc_02_password_7_chars_rejected(client):
    assert _register(client, password="Passw01").status_code == 422


def test_bb_acc_03_password_8_chars_accepted(client):
    assert _register(client, password="Passwo01").status_code == 201


def test_bb_acc_04_register_rider_valid(client, staff_headers):
    r = client.post("/api/passengers/", headers=staff_headers, json=_rider("1012345678"))
    assert r.status_code == 201 and r.json()["national_id"] == "1012345678"


def test_bb_acc_05_national_id_9_digits(client, staff_headers):
    r = client.post("/api/passengers/", headers=staff_headers, json=_rider("101234567"))
    assert r.status_code == 422


# =====================================================================
# FR-02  Request and manage trip reservations  (decision table)
# =====================================================================

@pytest.fixture()
def booking_setup(client, admin_headers, staff_headers):
    big = _train(client, admin_headers, "Metro Line 1", seats=50)
    small = _train(client, admin_headers, "Metro Line 2", seats=1)
    return {
        "s_big": _schedule(client, admin_headers, big),
        "s_small": _schedule(client, admin_headers, small, destination="Dammam"),
        "p1": _add_rider(client, staff_headers, "1000000001"),
        "p2": _add_rider(client, staff_headers, "1000000002"),
    }


def test_bb_bkg_01_rule1_valid_booking(client, staff_headers, booking_setup):
    b = booking_setup
    r = _book(client, staff_headers, b["p1"], b["s_big"])
    assert r.status_code == 201
    assert r.json()["booking_reference"].startswith("TRN-") and r.json()["remaining_seats"] == 49


def test_bb_bkg_02_rule2_unknown_rider(client, staff_headers, booking_setup):
    assert _book(client, staff_headers, 9999, booking_setup["s_big"]).status_code == 404


def test_bb_bkg_03_rule3_unknown_trip(client, staff_headers, booking_setup):
    assert _book(client, staff_headers, booking_setup["p1"], 9999).status_code == 404


def test_bb_bkg_04_rule4_last_seat_then_full(client, staff_headers, booking_setup):
    b = booking_setup
    first = _book(client, staff_headers, b["p1"], b["s_small"])
    second = _book(client, staff_headers, b["p2"], b["s_small"])
    assert first.status_code == 201 and first.json()["remaining_seats"] == 0
    assert second.status_code == 400 and _seats(client, staff_headers, b["s_small"]) == 0


def test_bb_bkg_05_rule5_same_rider_same_trip(client, staff_headers, booking_setup):
    b = booking_setup
    _book(client, staff_headers, b["p1"], b["s_big"])
    r = _book(client, staff_headers, b["p1"], b["s_big"])
    assert r.status_code == 409 and _seats(client, staff_headers, b["s_big"]) == 49


# =====================================================================
# FR-03  Discover available trips and routes
# =====================================================================

@pytest.fixture()
def trips(client, admin_headers, staff_headers):
    t1 = _train(client, admin_headers, "Metro Line 1", seats=50)
    t2 = _train(client, admin_headers, "Metro Line 2", seats=1)
    a = _schedule(client, admin_headers, t1, "Riyadh", "Jeddah", days_ahead=5, dep_time="08:00:00")
    b = _schedule(client, admin_headers, t1, "Riyadh", "Dammam", days_ahead=6, dep_time="09:00:00")
    c = _schedule(client, admin_headers, t2, "Jeddah", "Madinah", days_ahead=5, dep_time="10:00:00")
    _book(client, staff_headers, _add_rider(client, staff_headers, "1000000003"), c)  # trip C is now full
    return {"a": a, "b": b, "c": c}


def _search(client, headers, **params):
    return client.get("/api/schedules/", headers=headers, params=params)


def test_bb_trp_01_list_all_trips_sorted(client, staff_headers, trips):
    r = _search(client, staff_headers)
    assert r.status_code == 200
    assert [s["id"] for s in r.json()["items"]] == [trips["a"], trips["c"], trips["b"]]


def test_bb_trp_02_origin_and_destination(client, staff_headers, trips):
    r = _search(client, staff_headers, origin="Riyadh", destination="Jeddah")
    assert r.json()["total"] == 1 and r.json()["items"][0]["id"] == trips["a"]


def test_bb_trp_03_available_only_hides_full_trip(client, staff_headers, trips):
    r = _search(client, staff_headers, available_only="true")
    assert r.json()["total"] == 2 and trips["c"] not in {s["id"] for s in r.json()["items"]}


def test_bb_trp_04_per_page_101(client, staff_headers, trips):
    assert _search(client, staff_headers, per_page=101).status_code == 422
