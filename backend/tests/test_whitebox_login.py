"""White-box tests for routes.auth_routes.login() - one test per independent path.

Paths (see the CFG in the report):
  P1 unknown username/email                  -> 401 (password never checked)
  P2 known user, wrong password              -> 401
  P3 known user, right password, deactivated -> 403
  P4 known user, right password, active      -> 200 and a token
"""
from database import SessionLocal
from models import User

GOOD = "Password1"


def _register(client, username="wb_user"):
    r = client.post("/api/auth/register", json={
        "username": username, "email": f"{username}@example.com",
        "password": GOOD, "full_name": "WB User", "role": "staff",
    })
    assert r.status_code == 201
    return username


def _login(client, username, password):
    return client.post("/api/auth/login", data={"username": username, "password": password})


def test_p1_unknown_user(client):
    r = _login(client, "nobody", GOOD)
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid username or password"


def test_p2_wrong_password(client):
    name = _register(client)
    r = _login(client, name, "WrongPass9")
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid username or password"


def test_p3_deactivated_account(client):
    name = _register(client)
    db = SessionLocal()
    db.query(User).filter(User.username == name).update({User.is_active: False})
    db.commit()
    db.close()
    r = _login(client, name, GOOD)
    assert r.status_code == 403
    assert r.json()["detail"] == "Account deactivated"


def test_p4_successful_login(client):
    name = _register(client)
    r = _login(client, name, GOOD)
    assert r.status_code == 200
    body = r.json()
    assert body["username"] == name and body["role"] == "staff"
    assert body["access_token"].count(".") == 2  # header.payload.signature


# ---- extra cases (same paths, different data) ----

def test_login_by_email_is_case_insensitive_and_trimmed(client):
    name = _register(client)
    r = _login(client, f"  {name.upper()}@EXAMPLE.COM ", GOOD)
    assert r.status_code == 200


def test_wrong_password_and_unknown_user_give_same_message(client):
    name = _register(client)
    a = _login(client, name, "WrongPass9").json()
    b = _login(client, "nobody", GOOD).json()
    assert a == b
