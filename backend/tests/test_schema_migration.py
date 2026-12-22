"""Upgrading a database created before the D2/D3 fixes (see schema_migration.py)."""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from database import Base
from database import engine as app_engine
from schema_migration import OLD_CONSTRAINT, migrate_schema

# The reservations table exactly as older versions created it on SQLite.
LEGACY_SQLITE = """
CREATE TABLE reservations (
    id INTEGER NOT NULL,
    passenger_id INTEGER NOT NULL,
    schedule_id INTEGER NOT NULL,
    booking_reference VARCHAR(20) NOT NULL,
    status VARCHAR(9) NOT NULL,
    price_paid FLOAT NOT NULL,
    booked_by_user_id INTEGER NOT NULL,
    booked_at DATETIME DEFAULT (CURRENT_TIMESTAMP),
    cancelled_at DATETIME,
    PRIMARY KEY (id),
    CONSTRAINT unique_passenger_schedule UNIQUE (passenger_id, schedule_id)
)
"""
INSERT = ("INSERT INTO reservations (id, passenger_id, schedule_id, booking_reference, status, "
          "price_paid, booked_by_user_id) VALUES (:id, :p, :s, :ref, :status, 100, 1)")
ROWS = [
    {"id": 1, "p": 1, "s": 1, "ref": "TRN-AAAAAA", "status": "CANCELLED"},
    {"id": 2, "p": 2, "s": 1, "ref": "TRN-BBBBBB", "status": "CONFIRMED"},
]


def _check_upgraded(engine):
    """Old rows are intact, a cancelled passenger can rebook, an active one cannot."""
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, booking_reference, CAST(status AS VARCHAR) FROM reservations ORDER BY id")).all()
        assert [tuple(r) for r in rows] == [(1, "TRN-AAAAAA", "CANCELLED"), (2, "TRN-BBBBBB", "CONFIRMED")]
        names = {uc["name"] for uc in inspect(conn).get_unique_constraints("reservations")}
        assert OLD_CONSTRAINT not in names
        assert "uq_active_booking" in {i["name"] for i in inspect(conn).get_indexes("reservations")}

    with engine.begin() as conn:  # passenger 1 cancelled, so may book the same trip again
        conn.execute(text(INSERT), {"id": 3, "p": 1, "s": 1, "ref": "TRN-CCCCCC", "status": "CONFIRMED"})
        conn.execute(text("UPDATE reservations SET status = 'COMPLETED' WHERE id = 3"))
    # passenger 2 still has an active booking
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text(INSERT), {"id": 4, "p": 2, "s": 1, "ref": "TRN-DDDDDD", "status": "CONFIRMED"})


def test_sqlite_legacy_table_is_rebuilt_without_losing_rows(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.execute(text(LEGACY_SQLITE))
        conn.execute(text("CREATE INDEX ix_reservations_id ON reservations (id)"))
        conn.execute(text(
            "CREATE UNIQUE INDEX ix_reservations_booking_reference ON reservations (booking_reference)"))
        conn.execute(text(INSERT), ROWS)

    migrate_schema(engine)
    migrate_schema(engine)  # running it again changes nothing

    _check_upgraded(engine)
    with engine.connect() as conn:
        assert "reservations_old" not in inspect(conn).get_table_names()
    engine.dispose()


def test_migration_does_nothing_on_an_up_to_date_database(client):
    migrate_schema(app_engine)
    with app_engine.connect() as conn:
        assert "uq_active_booking" in {i["name"] for i in inspect(conn).get_indexes("reservations")}


@pytest.mark.skipif(app_engine.dialect.name != "postgresql", reason="PostgreSQL only")
def test_postgresql_legacy_database_is_upgraded_in_place():
    """Put the test database back into the shape production has today, then upgrade it."""
    Base.metadata.drop_all(bind=app_engine)
    Base.metadata.create_all(bind=app_engine)
    with app_engine.begin() as conn:
        conn.execute(text("DROP INDEX uq_active_booking"))
        conn.execute(text("ALTER TABLE reservations ALTER COLUMN status TYPE VARCHAR USING status::text"))
        conn.execute(text("DROP TYPE reservationstatus"))
        conn.execute(text("CREATE TYPE reservationstatus AS ENUM ('CONFIRMED', 'CANCELLED', 'PENDING')"))
        conn.execute(text(
            "ALTER TABLE reservations ALTER COLUMN status TYPE reservationstatus USING status::reservationstatus"))
        conn.execute(text(
            f"ALTER TABLE reservations ADD CONSTRAINT {OLD_CONSTRAINT} UNIQUE (passenger_id, schedule_id)"))
        # rows the foreign keys need
        conn.execute(text("INSERT INTO users (id, username, email, hashed_password, full_name, role) "
                          "VALUES (1, 'u', 'u@example.com', 'x', 'U', 'STAFF')"))
        conn.execute(text("INSERT INTO trains (id, name, train_type, total_seats, status) "
                          "VALUES (1, 'T', 'Metro', 10, 'ACTIVE')"))
        conn.execute(text("INSERT INTO schedules (id, train_id, origin, destination, departure_date, "
                          "departure_time, arrival_time, available_seats, ticket_price) "
                          "VALUES (1, 1, 'A', 'B', '2030-01-01', '08:00', '09:00', 9, 100)"))
        for pid in (1, 2):
            conn.execute(text("INSERT INTO passengers (id, full_name, national_id, national_id_hash, phone, phone_hash) "
                              "VALUES (:i, 'P', 'x', :h, 'x', 'x')"), {"i": pid, "h": f"h{pid}"})
        conn.execute(text(INSERT), ROWS)

    migrate_schema(app_engine)
    migrate_schema(app_engine)

    _check_upgraded(app_engine)
