"""Phase 1 - Contingency plan for Risk 10 (Loss of User and Reservation Data).

create_backup()        saves a snapshot of a SQLite database file and keeps the 7 newest.
backup_database()      saves a snapshot of whichever database the app uses
                       (PostgreSQL in production) as a SQLite file, so the
                       failover below can open it. Keeps the 7 newest.
start_backup_job()     runs backup_database() at startup and then on a timer.
latest_backup()        returns the newest snapshot, or None.
activate_db_failover() tries the main database 3 times (waiting 1s, 2s, 4s).
                       If it is still down, it opens the newest snapshot in
                       read-only mode so users can still view their bookings.
"""

import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger("db_failover")

KEEP_BACKUPS = 7


def _is_alive(engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError:
        return False


def create_backup(sqlite_path: str, backup_dir: str = "backups", keep: int = KEEP_BACKUPS) -> str:
    """Copy the SQLite database to backup_dir and delete all but the newest `keep` copies."""
    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = os.path.join(backup_dir, f"backup_{stamp}.db")
    src = sqlite3.connect(sqlite_path)
    dst = sqlite3.connect(target)
    with dst:
        src.backup(dst)  # safe copy, even while the app is running
    src.close()
    dst.close()

    _prune(backup_dir, keep)
    logger.info("Backup saved to %s", target)
    return target


def _prune(backup_dir: str, keep: int):
    for old in sorted(Path(backup_dir).glob("backup_*.db"))[:-keep]:
        old.unlink()


def backup_database(engine, metadata, backup_dir: str = "backups", keep: int = KEEP_BACKUPS) -> str:
    """Save a snapshot of the app's database, whatever kind it is.

    A SQLite file is copied with create_backup(). Any other database
    (PostgreSQL) is copied table by table into a new SQLite file, so no
    pg_dump program is needed on the server. Passenger data is written through
    the same encrypted column types, so it is encrypted in the snapshot too.
    """
    if engine.dialect.name == "sqlite":
        if not engine.url.database or engine.url.database == ":memory:":
            raise ValueError("An in-memory SQLite database cannot be backed up")
        return create_backup(engine.url.database, backup_dir, keep)

    Path(backup_dir).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = os.path.join(backup_dir, f"backup_{stamp}.db")
    partial = target + ".partial"  # renamed when complete, so a half-written file is never used
    snapshot = create_engine(f"sqlite:///{partial}")
    try:
        metadata.create_all(bind=snapshot)
        # One read-only transaction, so every table is copied as of the same moment.
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as src, \
                snapshot.begin() as dst:
            for table in metadata.sorted_tables:
                rows = src.execute(table.select())
                while batch := rows.mappings().fetchmany(1000):
                    dst.execute(table.insert(), [dict(row) for row in batch])
    except BaseException:
        snapshot.dispose()
        Path(partial).unlink(missing_ok=True)
        raise
    snapshot.dispose()
    os.replace(partial, target)
    _prune(backup_dir, keep)
    logger.info("Backup saved to %s", target)
    return target


def start_backup_job(engine, metadata):
    """Back up now and then every BACKUP_INTERVAL_HOURS, in a background thread.

    Settings (environment variables):
      BACKUP_ENABLED         "false" turns the job off (default: on)
      BACKUP_DIR             where snapshots go (default: backups)
      BACKUP_INTERVAL_HOURS  time between snapshots (default: 24)

    A failed backup is logged and tried again next time; it never stops the app.
    Returns the thread (call thread.stop.set() to end it), or None when the
    job is turned off.
    """
    if os.getenv("BACKUP_ENABLED", "true").lower() in {"0", "false", "no", "off"}:
        return None
    backup_dir = os.getenv("BACKUP_DIR", "backups")
    interval = max(float(os.getenv("BACKUP_INTERVAL_HOURS", "24")), 0.01) * 3600

    stop = threading.Event()

    def run():
        while not stop.is_set():
            try:
                backup_database(engine, metadata, backup_dir)
            except Exception:  # a backup problem must never take the app down
                logger.exception("Backup failed; will try again at the next interval")
            stop.wait(interval)

    thread = threading.Thread(target=run, name="db-backup", daemon=True)
    thread.stop = stop  # set it to end the job (the app does this on shutdown)
    thread.start()
    return thread


def latest_backup(backup_dir: str = "backups"):
    snapshots = sorted(Path(backup_dir).glob("backup_*.db"))
    return str(snapshots[-1]) if snapshots else None


def activate_db_failover(
    primary_url: str,
    backup_dir: str = "backups",
    max_retries: int = 3,
    base_delay: float = 1.0,
) -> dict:
    """
    Contingency plan entry point.
    Returns {"engine": Engine, "mode": "primary" | "backup-readonly",
             "source": str, "attempts": int}
    Raises RuntimeError if neither the primary nor a backup is available.
    """
    primary = create_engine(primary_url, pool_pre_ping=True)

    # Step 1: retry the primary with exponential back-off (1s, 2s, 4s ...)
    for attempt in range(1, max_retries + 1):
        if _is_alive(primary):
            logger.info("Primary DB reachable (attempt %d).", attempt)
            return {"engine": primary, "mode": "primary",
                    "source": primary_url, "attempts": attempt}
        logger.warning("Primary DB down (attempt %d/%d).", attempt, max_retries)
        if attempt < max_retries:
            time.sleep(base_delay * 2 ** (attempt - 1))

    # Step 2: fall back to the newest backup snapshot, read-only
    snapshot = latest_backup(backup_dir)
    if snapshot is None:
        logger.critical("Primary DB down AND no backup found.")
        raise RuntimeError("Database unavailable and no backup snapshot exists.")

    working_copy = snapshot + ".readonly"
    shutil.copyfile(snapshot, working_copy)  # never touch the original snapshot
    backup_engine = create_engine(
        f"sqlite:///file:{os.path.abspath(working_copy)}?mode=ro&uri=true",
        connect_args={"check_same_thread": False},
    )
    if not _is_alive(backup_engine):
        raise RuntimeError("Backup snapshot is corrupted or unreadable.")

    logger.critical("FAILOVER ACTIVE: serving read-only data from %s", snapshot)
    return {"engine": backup_engine, "mode": "backup-readonly",
            "source": snapshot, "attempts": max_retries}
