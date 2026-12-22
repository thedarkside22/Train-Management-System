"""Phase 1 - Tests for the Risk 10 contingency function (activate_db_failover)."""

import sqlite3

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from contingency.db_failover import activate_db_failover, create_backup


def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE reservations (id INTEGER PRIMARY KEY, ref TEXT)")
    con.execute("INSERT INTO reservations (ref) VALUES ('TRN-ABC123')")
    con.commit()
    con.close()


def test_primary_is_used_when_it_works(tmp_path):
    db = tmp_path / "main.db"
    _make_db(db)
    result = activate_db_failover(f"sqlite:///{db}", backup_dir=str(tmp_path / "b"), base_delay=0)
    assert result["mode"] == "primary"
    assert result["attempts"] == 1


def test_falls_back_to_backup_and_blocks_writes(tmp_path):
    db = tmp_path / "main.db"
    _make_db(db)
    create_backup(str(db), backup_dir=str(tmp_path / "b"))
    down = "postgresql://user:pass@127.0.0.1:1/none"  # nothing listens on port 1
    result = activate_db_failover(down, backup_dir=str(tmp_path / "b"), base_delay=0)
    assert result["mode"] == "backup-readonly"
    with result["engine"].connect() as conn:
        assert conn.execute(text("SELECT ref FROM reservations")).scalar() == "TRN-ABC123"
        with pytest.raises(OperationalError):  # read-only database
            conn.execute(text("INSERT INTO reservations (ref) VALUES ('X')"))


def test_error_when_no_backup_exists(tmp_path):
    down = "postgresql://user:pass@127.0.0.1:1/none"
    with pytest.raises(RuntimeError):
        activate_db_failover(down, backup_dir=str(tmp_path / "empty"), base_delay=0)


def test_only_the_7_newest_backups_are_kept(tmp_path):
    db = tmp_path / "main.db"
    _make_db(db)
    for _ in range(9):
        create_backup(str(db), backup_dir=str(tmp_path / "b"))
    assert len(list((tmp_path / "b").glob("backup_*.db"))) == 7


# ---------- backing up the app's own database (any kind) ----------

def test_backup_database_snapshot_opens_in_failover(client, admin_headers, tmp_path):
    """Works on SQLite and, in the PostgreSQL CI job, on PostgreSQL."""
    from contingency.db_failover import backup_database
    from database import Base, engine

    r = client.post("/api/passengers/", headers=admin_headers, json={
        "full_name": "Sara Khalid", "national_id": "1012345678", "phone": "0501234567"})
    assert r.status_code == 201
    backups = str(tmp_path / "b")

    snapshot = backup_database(engine, Base.metadata, backup_dir=backups)

    raw = sqlite3.connect(snapshot)
    assert raw.execute("SELECT username FROM users").fetchall() == [("admin1",)]
    name, stored_id = raw.execute("SELECT full_name, national_id FROM passengers").fetchone()
    raw.close()
    assert name == "Sara Khalid"
    assert "1012345678" not in stored_id  # still encrypted in the snapshot

    down = "postgresql://user:pass@127.0.0.1:1/none"
    result = activate_db_failover(down, backup_dir=backups, base_delay=0)
    assert result["mode"] == "backup-readonly"
    with result["engine"].connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM passengers")).scalar() == 1


def test_backup_database_keeps_only_the_newest(client, tmp_path):
    from contingency.db_failover import backup_database
    from database import Base, engine

    backups = tmp_path / "b"
    made = [backup_database(engine, Base.metadata, backup_dir=str(backups), keep=2) for _ in range(4)]
    left = sorted(str(p) for p in backups.glob("*"))
    assert left == made[-2:]  # and no ".partial" files


def test_backup_job_runs_at_startup_and_can_be_turned_off(client, tmp_path, monkeypatch):
    import time

    from contingency.db_failover import latest_backup, start_backup_job
    from database import Base, engine

    monkeypatch.setenv("BACKUP_ENABLED", "false")
    assert start_backup_job(engine, Base.metadata) is None

    monkeypatch.setenv("BACKUP_ENABLED", "true")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "b"))
    thread = start_backup_job(engine, Base.metadata)
    assert thread.daemon
    for _ in range(100):
        if latest_backup(str(tmp_path / "b")):
            break
        time.sleep(0.1)
    thread.stop.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert latest_backup(str(tmp_path / "b")) is not None
