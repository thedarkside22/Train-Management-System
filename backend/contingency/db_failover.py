"""Phase 1 - Contingency plan for Risk 10 (Loss of User and Reservation Data).

create_backup()        saves a snapshot of the SQLite database and keeps the 7 newest.
latest_backup()        returns the newest snapshot, or None.
activate_db_failover() tries the main database 3 times (waiting 1s, 2s, 4s).
                       If it is still down, it opens the newest snapshot in
                       read-only mode so users can still view their bookings.
"""

import logging
import os
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text

logger = logging.getLogger("db_failover")

KEEP_BACKUPS = 7


def _is_alive(engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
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

    snapshots = sorted(Path(backup_dir).glob("backup_*.db"))
    for old in snapshots[:-keep]:
        old.unlink()
    logger.info("Backup saved to %s", target)
    return target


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
