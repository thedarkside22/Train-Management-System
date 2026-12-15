"""Phase 1 - Tests for the Risk 10 contingency function (activate_db_failover)."""

import sqlite3

import pytest
from sqlalchemy import text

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
        with pytest.raises(Exception):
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
