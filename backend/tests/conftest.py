"""Shared pytest fixtures. Spins up an isolated SQLite DB per test session."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

# tests/ -> backend/
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Fixed keys for the test run, so tests never read or create real key files.
os.environ["DATA_ENCRYPTION_KEY"] = "test-only-encryption-key-do-not-use-in-production"
os.environ["SECRET_KEY"] = "test-only-jwt-signing-key-do-not-use-in-production"
# The app would otherwise start a backup thread for every test client.
os.environ["BACKUP_ENABLED"] = "false"


# The database is chosen here, at import time, because test modules import
# `database` while pytest collects them - before any fixture runs. Choosing it
# later would leave the engine pointing at the real train_system.db.
#
# Default: a throwaway SQLite file. Set TEST_DATABASE_URL to run the same tests
# on PostgreSQL instead (CI does this, because SQLite ignores row locks). The
# tests wipe whichever database they are given.
_TEMP_DB = None
if os.getenv("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
else:
    _fd, _TEMP_DB = tempfile.mkstemp(suffix=".db")
    os.close(_fd)
    os.environ["DATABASE_URL"] = f"sqlite:///{_TEMP_DB}"


@pytest.fixture(scope="session", autouse=True)
def _isolated_db():
    """Remove the throwaway SQLite file when the test run ends."""
    yield
    if _TEMP_DB:
        try:
            os.remove(_TEMP_DB)
        except OSError:
            pass


@pytest.fixture()
def client(_isolated_db):
    from fastapi.testclient import TestClient

    from database import Base, engine
    from main import app

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    with TestClient(app) as c:
        yield c


def _register_and_login(client, role: str = "admin", username: str = "admin1") -> str:
    # Public registration only makes staff accounts, so the user is written
    # straight to the database, the same way create_admin.py does it.
    from auth import hash_password
    from database import SessionLocal
    from models import User, UserRole

    db = SessionLocal()
    try:
        db.add(User(
            username=username, email=f"{username}@example.com",
            hashed_password=hash_password("Password1"),
            full_name="Test User", role=UserRole(role),
        ))
        db.commit()
    finally:
        db.close()
    resp = client.post(
        "/api/auth/login",
        data={"username": username, "password": "Password1"},
    )
    return resp.json()["access_token"]


@pytest.fixture()
def admin_token(client) -> str:
    return _register_and_login(client, "admin", "admin1")


@pytest.fixture()
def staff_token(client) -> str:
    return _register_and_login(client, "staff", "staff1")


@pytest.fixture()
def admin_headers(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


@pytest.fixture()
def staff_headers(staff_token):
    return {"Authorization": f"Bearer {staff_token}"}
