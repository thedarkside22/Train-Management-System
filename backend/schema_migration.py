"""
schema_migration.py - Upgrades for databases created by older versions.

Base.metadata.create_all() only creates tables that are missing; it never
changes a table that already exists. main.py therefore calls this on every
startup, after create_all(). Each step checks first and does nothing when the
database is already up to date, so running it again is harmless.

1. adds the COMPLETED value to the reservation status type (PostgreSQL)
2. replaces the old "one booking per passenger per trip, ever" constraint with
   a unique index over CONFIRMED bookings only, so a passenger can book again
   after cancelling
"""

from contextlib import contextmanager

from sqlalchemy import inspect, text

OLD_CONSTRAINT = "unique_passenger_schedule"
ACTIVE_BOOKING_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_active_booking "
    "ON reservations (passenger_id, schedule_id) WHERE status = 'CONFIRMED'"
)


STARTUP_LOCK_ID = 815001  # any fixed number; only this app uses it


@contextmanager
def startup_lock(engine):
    """Let one process at a time create and upgrade tables on PostgreSQL.

    Two app instances starting together would otherwise run the same DDL at
    once and one of them would crash with a deadlock or "already exists".
    The second one waits here, then finds nothing left to do.
    """
    if engine.dialect.name != "postgresql":
        yield
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("SELECT pg_advisory_lock(:id)"), {"id": STARTUP_LOCK_ID})
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": STARTUP_LOCK_ID})


def migrate_schema(engine):
    if engine.dialect.name == "postgresql":
        _migrate_postgresql(engine)
    elif engine.dialect.name == "sqlite":
        _migrate_sqlite(engine)


def _migrate_postgresql(engine):
    # A new enum value cannot be used in the transaction that adds it, so it is
    # added on its own autocommit connection before anything else runs.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ALTER TYPE reservationstatus ADD VALUE IF NOT EXISTS 'COMPLETED'"))

    with engine.begin() as conn:
        # The index is created before the old constraint is dropped, so there is
        # never a moment without a uniqueness rule.
        conn.execute(text(ACTIVE_BOOKING_INDEX))
        conn.execute(text(f"ALTER TABLE reservations DROP CONSTRAINT IF EXISTS {OLD_CONSTRAINT}"))


def _migrate_sqlite(engine):
    """SQLite cannot drop a constraint, so the table is rebuilt once (local development only)."""
    from models import Reservation

    with engine.begin() as conn:
        names = {uc.get("name") for uc in inspect(conn).get_unique_constraints("reservations")}
        if OLD_CONSTRAINT not in names:
            conn.execute(text(ACTIVE_BOOKING_INDEX))
            return

        columns = ", ".join(c["name"] for c in inspect(conn).get_columns("reservations"))
        for index in inspect(conn).get_indexes("reservations"):
            conn.execute(text(f'DROP INDEX IF EXISTS "{index["name"]}"'))
        conn.execute(text("ALTER TABLE reservations RENAME TO reservations_old"))
        Reservation.__table__.create(conn)
        conn.execute(text(f"INSERT INTO reservations ({columns}) SELECT {columns} FROM reservations_old"))
        conn.execute(text("DROP TABLE reservations_old"))
