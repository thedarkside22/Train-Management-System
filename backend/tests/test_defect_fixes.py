"""Regression tests for the defects fixed after Phase 3 (F2, F3, F4, D2, D3, D4).

Each test is named after the defect it guards. The F4 tests need real row
locks, which SQLite does not have, so they only run on PostgreSQL (the
"PostgreSQL" job in CI sets TEST_DATABASE_URL).
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from database import SessionLocal, engine
from models import (
    LoginAttempt,
    Reservation,
    ReservationStatus,
    Schedule,
    User,
    UserRole,
)
from routes import auth_routes

PASSWORD = "Password1"
needs_postgres = pytest.mark.skipif(
    engine.dialect.name != "postgresql", reason="row locks need PostgreSQL (SQLite ignores them)"
)


# ---------- helpers ----------

def _train(client, headers, seats=50):
    r = client.post("/api/trains/", headers=headers, json={
        "name": "T1", "train_type": "Metro", "total_seats": seats, "status": "active"})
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
        "phone": "0501234567", "email": f"rider{national_id[-4:]}x{national_id[:2]}@example.com"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _book(client, headers, pid, sid):
    return client.post("/api/reservations/", headers=headers,
                       json={"passenger_id": pid, "schedule_id": sid})


def _move_trip_to_yesterday(schedule_id):
    db = SessionLocal()
    db.query(Schedule).filter(Schedule.id == schedule_id).update(
        {Schedule.departure_date: date.today() - timedelta(days=1)})
    db.commit()
    db.close()


def _login(client, username, password):
    return client.post("/api/auth/login", data={"username": username, "password": password})


# ---------- F2: public registration never creates an admin ----------

def test_f2_role_in_register_request_is_ignored(client):
    r = client.post("/api/auth/register", json={
        "username": "eve", "email": "eve@example.com", "password": PASSWORD,
        "full_name": "Eve", "role": "admin"})
    assert r.status_code == 201
    assert r.json()["role"] == "staff"
    db = SessionLocal()
    assert db.query(User).filter(User.username == "eve").one().role == UserRole.STAFF
    db.close()
    token = _login(client, "eve", PASSWORD).json()["access_token"]
    stats = client.get("/api/dashboard/stats", headers={"Authorization": f"Bearer {token}"})
    assert stats.status_code == 403


def test_f2_create_admin_script(client, monkeypatch, capsys):
    import create_admin

    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    assert create_admin.main(["--username", "boss", "--email", "boss@example.com",
                              "--full-name", "The Boss"]) == 0
    assert _login(client, "boss", PASSWORD).json()["role"] == "admin"

    # weak password is refused, same rules as registration
    monkeypatch.setenv("ADMIN_PASSWORD", "weak")
    assert create_admin.main(["--username", "boss2", "--email", "boss2@example.com",
                              "--full-name", "Second Boss"]) == 1

    client.post("/api/auth/register", json={
        "username": "sara", "email": "sara@example.com", "password": PASSWORD, "full_name": "Sara"})
    assert create_admin.main(["--username", "sara", "--promote"]) == 0
    assert _login(client, "sara", PASSWORD).json()["role"] == "admin"

    capsys.readouterr()
    assert create_admin.main(["--list"]) == 0
    listed = capsys.readouterr().out
    assert "boss" in listed and "sara" in listed and "boss2" not in listed


# ---------- F3: national IDs are masked ----------

def test_f3_national_id_masked_everywhere_except_admin_single_view(
        client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    pid = _rider(client, staff_headers, "1012345678")
    ref = _book(client, staff_headers, pid, sid).json()["booking_reference"]
    full, masked = "1012345678", "******5678"

    def get(path, headers=staff_headers):
        r = client.get(path, headers=headers)
        assert r.status_code == 200, r.text
        return r

    for headers in (staff_headers, admin_headers):
        listing = get("/api/passengers/", headers)
        assert listing.json()["items"][0]["national_id"] == masked
        reservations = get("/api/reservations/", headers)
        assert reservations.json()["items"][0]["passenger_national_id"] == masked
        history = get(f"/api/passengers/{pid}/bookings", headers)
        assert history.json()["passenger"]["national_id"] == masked
        for r in (listing, reservations, history, get(f"/api/reservations/ref/{ref}", headers)):
            assert full not in r.text

    # Lookup by national ID still works (the booking screen depends on it).
    found = get(f"/api/passengers/national-id/{full}").json()
    assert found["id"] == pid and found["national_id"] == masked
    assert get(f"/api/passengers/?search={full}").json()["total"] == 1

    assert get(f"/api/passengers/{pid}").json()["national_id"] == masked
    assert get(f"/api/passengers/{pid}", admin_headers).json()["national_id"] == full


# ---------- D2: booking again after a cancellation ----------

def test_d2_rebook_after_cancel_and_duplicate_still_refused(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers, seats=5))
    pid = _rider(client, staff_headers)

    for _ in range(3):  # book -> cancel, several times over
        r = _book(client, staff_headers, pid, sid)
        assert r.status_code == 201, r.text
        assert _book(client, staff_headers, pid, sid).status_code == 409  # still one active booking
        rid = client.get(f"/api/reservations/ref/{r.json()['booking_reference']}",
                         headers=staff_headers).json()["id"]
        assert client.delete(f"/api/reservations/{rid}", headers=staff_headers).status_code == 200

    assert _book(client, staff_headers, pid, sid).status_code == 201
    seats = client.get(f"/api/schedules/{sid}", headers=staff_headers).json()["available_seats"]
    assert seats == 4


def test_d2_database_refuses_a_second_active_booking(client, admin_headers, staff_headers):
    """The unique index, not only the route's check, stops a duplicate."""
    from sqlalchemy.exc import IntegrityError

    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    pid = _rider(client, staff_headers)
    assert _book(client, staff_headers, pid, sid).status_code == 201

    db = SessionLocal()
    user_id = db.query(User).first().id
    db.add(Reservation(passenger_id=pid, schedule_id=sid, booking_reference="TRN-DUPE01",
                       status=ReservationStatus.CONFIRMED, price_paid=1.0, booked_by_user_id=user_id))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    # a cancelled duplicate is allowed
    db.add(Reservation(passenger_id=pid, schedule_id=sid, booking_reference="TRN-DUPE02",
                       status=ReservationStatus.CANCELLED, price_paid=1.0, booked_by_user_id=user_id))
    db.commit()
    db.close()


# ---------- D3: completed status ----------

def test_d3_past_trip_becomes_completed_and_cannot_be_cancelled(client, admin_headers, staff_headers):
    tid = _train(client, admin_headers)
    past, future = _schedule(client, admin_headers, tid, 5), _schedule(client, admin_headers, tid, 6)
    pid = _rider(client, staff_headers)
    past_ref = _book(client, staff_headers, pid, past).json()["booking_reference"]
    assert _book(client, staff_headers, pid, future).status_code == 201
    _move_trip_to_yesterday(past)

    done = client.get("/api/reservations/", headers=staff_headers, params={"status": "completed"}).json()
    assert [r["booking_reference"] for r in done["items"]] == [past_ref]
    active = client.get("/api/reservations/", headers=staff_headers, params={"status": "confirmed"}).json()
    assert active["total"] == 1

    rid = done["items"][0]["id"]
    seats_before = client.get(f"/api/schedules/{past}", headers=staff_headers).json()["available_seats"]
    r = client.delete(f"/api/reservations/{rid}", headers=staff_headers)
    assert r.status_code == 409 and "completed" in r.json()["detail"]
    assert client.get(f"/api/schedules/{past}", headers=staff_headers).json()["available_seats"] == seats_before

    summary = client.get(f"/api/passengers/{pid}/bookings", headers=staff_headers).json()["summary"]
    assert (summary["confirmed"], summary["completed"], summary["cancelled"]) == (1, 1, 0)
    assert summary["total_spent"] == 200.0


def test_d3_completed_trips_still_count_as_revenue(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers), price=150.0)
    _book(client, staff_headers, _rider(client, staff_headers), sid)
    before = client.get("/api/dashboard/stats", headers=admin_headers).json()
    _move_trip_to_yesterday(sid)
    after = client.get("/api/dashboard/stats", headers=admin_headers).json()

    assert (before["confirmed_reservations"], before["completed_reservations"]) == (1, 0)
    assert (after["confirmed_reservations"], after["completed_reservations"]) == (0, 1)
    for key in ("revenue_today", "revenue_this_week", "revenue_total", "bookings_today", "total_reservations"):
        assert after[key] == before[key], key
    assert after["revenue_total"] == 150.0


def test_d3_cannot_book_a_trip_that_already_left(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers))
    _move_trip_to_yesterday(sid)
    r = _book(client, staff_headers, _rider(client, staff_headers), sid)
    assert r.status_code == 400 and "departed" in r.json()["detail"]


# ---------- D4: login lockout ----------

def test_d4_locks_after_five_failures_and_unlocks_after_fifteen_minutes(client, staff_token, monkeypatch):
    for _ in range(auth_routes.MAX_FAILED_LOGINS):
        assert _login(client, "staff1", "Wrong1234").status_code == 401

    locked = _login(client, "staff1", PASSWORD)  # right password, still refused
    assert locked.status_code == 429
    assert locked.headers["Retry-After"] == str(auth_routes.LOCKOUT_MINUTES * 60)
    assert "15 minute" in locked.json()["detail"]
    # the account's email is the same counter
    assert _login(client, "staff1@example.com", PASSWORD).status_code == 429

    real_now = auth_routes._utcnow
    monkeypatch.setattr(auth_routes, "_utcnow", lambda: real_now() + timedelta(minutes=14))
    assert _login(client, "staff1", PASSWORD).status_code == 429
    monkeypatch.setattr(auth_routes, "_utcnow", lambda: real_now() + timedelta(minutes=16))
    assert _login(client, "staff1", PASSWORD).status_code == 200


def test_d4_success_resets_the_counter(client, staff_token):
    for _ in range(auth_routes.MAX_FAILED_LOGINS - 1):
        assert _login(client, "staff1", "Wrong1234").status_code == 401
    assert _login(client, "staff1", PASSWORD).status_code == 200
    db = SessionLocal()
    assert db.query(LoginAttempt).count() == 0  # the counter row is removed on success
    db.close()
    for _ in range(auth_routes.MAX_FAILED_LOGINS - 1):
        assert _login(client, "staff1", "Wrong1234").status_code == 401
    assert _login(client, "staff1", PASSWORD).status_code == 200


def test_d4_old_failures_stop_counting(client, staff_token, monkeypatch):
    for _ in range(auth_routes.MAX_FAILED_LOGINS - 1):
        assert _login(client, "staff1", "Wrong1234").status_code == 401
    real_now = auth_routes._utcnow
    monkeypatch.setattr(auth_routes, "_utcnow", lambda: real_now() + timedelta(minutes=16))
    assert _login(client, "staff1", "Wrong1234").status_code == 401  # 1st of a new series, not the 5th
    assert _login(client, "staff1", PASSWORD).status_code == 200


def test_d4_unknown_names_are_locked_too_and_do_not_affect_others(client, staff_token):
    for _ in range(auth_routes.MAX_FAILED_LOGINS):
        assert _login(client, "ghost", "Wrong1234").status_code == 401
    assert _login(client, "ghost", "Wrong1234").status_code == 429
    assert _login(client, "staff1", PASSWORD).status_code == 200


# ---------- F4: concurrent booking and cancelling (PostgreSQL only) ----------

@needs_postgres
def test_f4_last_seat_is_sold_only_once(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers, seats=1))
    riders = [_rider(client, staff_headers, f"10{n:08d}") for n in range(1, 13)]

    with ThreadPoolExecutor(max_workers=len(riders)) as pool:
        codes = list(pool.map(lambda pid: _book(client, staff_headers, pid, sid).status_code, riders))

    assert sorted(codes) == [201] + [400] * (len(riders) - 1)
    assert client.get(f"/api/schedules/{sid}", headers=staff_headers).json()["available_seats"] == 0
    booked = client.get("/api/reservations/", headers=staff_headers, params={"status": "confirmed"})
    assert booked.json()["total"] == 1


@needs_postgres
def test_f4_same_passenger_booking_twice_at_once_gets_one_ticket(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers, seats=10))
    pid = _rider(client, staff_headers)

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda _: _book(client, staff_headers, pid, sid).status_code, range(8)))

    assert sorted(codes) == [201] + [409] * 7
    assert client.get(f"/api/schedules/{sid}", headers=staff_headers).json()["available_seats"] == 9


@needs_postgres
def test_f4_cancelling_twice_at_once_returns_the_seat_once(client, admin_headers, staff_headers):
    sid = _schedule(client, admin_headers, _train(client, admin_headers, seats=10))
    ref = _book(client, staff_headers, _rider(client, staff_headers), sid).json()["booking_reference"]
    rid = client.get(f"/api/reservations/ref/{ref}", headers=staff_headers).json()["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(
            lambda _: client.delete(f"/api/reservations/{rid}", headers=staff_headers).status_code,
            range(8)))

    assert sorted(codes) == [200] + [409] * 7
    assert client.get(f"/api/schedules/{sid}", headers=staff_headers).json()["available_seats"] == 10


@needs_postgres
def test_d4_parallel_guesses_cannot_slip_past_the_limit(client, staff_token):
    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = list(pool.map(lambda _: _login(client, "staff1", "Wrong1234").status_code, range(20)))
    assert codes.count(401) == auth_routes.MAX_FAILED_LOGINS
    assert codes.count(429) == 20 - auth_routes.MAX_FAILED_LOGINS


# ---------- second list: deletes, past dates, seat counts, token lifetime ----------

def test_schedule_or_train_with_bookings_cannot_be_deleted(client, admin_headers, staff_headers):
    tid = _train(client, admin_headers)
    sid = _schedule(client, admin_headers, tid)
    empty = _schedule(client, admin_headers, tid, days_ahead=11)
    ref = _book(client, staff_headers, _rider(client, staff_headers), sid).json()["booking_reference"]

    r = client.delete(f"/api/schedules/{sid}", headers=admin_headers)
    assert r.status_code == 409 and "1 reservation" in r.json()["detail"]
    r = client.delete(f"/api/trains/{tid}", headers=admin_headers)
    assert r.status_code == 409 and "1 reservation" in r.json()["detail"]
    assert client.get(f"/api/reservations/ref/{ref}", headers=staff_headers).status_code == 200

    # a cancelled booking is still a record worth keeping
    rid = client.get(f"/api/reservations/ref/{ref}", headers=staff_headers).json()["id"]
    client.delete(f"/api/reservations/{rid}", headers=staff_headers)
    assert client.delete(f"/api/schedules/{sid}", headers=admin_headers).status_code == 409

    # nothing booked: deleting still works
    assert client.delete(f"/api/schedules/{empty}", headers=admin_headers).status_code == 200


def test_train_without_bookings_can_still_be_deleted(client, admin_headers):
    tid = _train(client, admin_headers)
    _schedule(client, admin_headers, tid)
    r = client.delete(f"/api/trains/{tid}", headers=admin_headers)
    assert r.status_code == 200 and r.json()["deleted_schedules"] == 1


def test_schedule_cannot_be_created_or_moved_into_the_past(client, admin_headers):
    tid = _train(client, admin_headers)
    body = {"train_id": tid, "origin": "Riyadh", "destination": "Jeddah",
            "departure_date": (date.today() - timedelta(days=1)).isoformat(),
            "departure_time": "08:00:00", "arrival_time": "12:00:00", "ticket_price": 100}
    r = client.post("/api/schedules/", headers=admin_headers, json=body)
    assert r.status_code == 400 and "past" in r.json()["detail"]

    body["departure_date"] = date.today().isoformat()  # today is allowed
    assert client.post("/api/schedules/", headers=admin_headers, json=body).status_code == 201

    sid = _schedule(client, admin_headers, tid)
    r = client.put(f"/api/schedules/{sid}", headers=admin_headers,
                   json={"departure_date": (date.today() - timedelta(days=3)).isoformat()})
    assert r.status_code == 400
    # other edits to a trip that has already left are not blocked
    _move_trip_to_yesterday(sid)
    assert client.put(f"/api/schedules/{sid}", headers=admin_headers,
                      json={"ticket_price": 120}).status_code == 200


def test_changing_train_seats_updates_its_schedules(client, admin_headers, staff_headers):
    tid = _train(client, admin_headers, seats=10)
    busy, quiet = _schedule(client, admin_headers, tid, 5), _schedule(client, admin_headers, tid, 6)
    for n in range(3):
        assert _book(client, staff_headers, _rider(client, staff_headers, f"10{n:08d}"), busy).status_code == 201

    def seats(sid):
        s = client.get(f"/api/schedules/{sid}", headers=staff_headers).json()
        return s["available_seats"], s["total_seats"]

    assert client.put(f"/api/trains/{tid}", headers=admin_headers, json={"total_seats": 20}).status_code == 200
    assert seats(busy) == (17, 20) and seats(quiet) == (20, 20)

    assert client.put(f"/api/trains/{tid}", headers=admin_headers, json={"total_seats": 3}).status_code == 200
    assert seats(busy) == (0, 3) and seats(quiet) == (3, 3)

    r = client.put(f"/api/trains/{tid}", headers=admin_headers, json={"total_seats": 2})
    assert r.status_code == 409 and "3 booked" in r.json()["detail"]
    assert seats(busy) == (0, 3) and seats(quiet) == (3, 3)

    # renaming does not touch seats
    assert client.put(f"/api/trains/{tid}", headers=admin_headers, json={"name": "T9"}).status_code == 200
    assert seats(busy) == (0, 3)


def test_login_token_lasts_sixty_minutes(client, staff_token):
    import jwt

    from auth import ACCESS_TOKEN_EXPIRE_MINUTES

    assert ACCESS_TOKEN_EXPIRE_MINUTES == 60
    claims = jwt.decode(staff_token, options={"verify_signature": False})
    lifetime = claims["exp"] - __import__("time").time()
    assert 59 * 60 < lifetime <= 60 * 60
