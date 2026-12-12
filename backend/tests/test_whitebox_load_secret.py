"""White-box tests for app_secrets.load_secret() - one test per independent path.

Paths (see the CFG in the report):
  P1 env var set and long enough          -> returns it
  P2 env var set but too short            -> ValueError
  P3 env var missing, non-SQLite database -> RuntimeError
  P4 env var missing, SQLite, key file exists -> returns the file content
  P5 env var missing, SQLite, no key file -> creates a new key file and returns it
"""
import pytest

from app_secrets import MIN_SECRET_LENGTH, load_secret

ENV = "WB_TEST_SECRET"


@pytest.fixture()
def clean_env(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./unit_test.db")
    return monkeypatch


def test_p1_env_secret_long_enough(clean_env, tmp_path):
    secret = "a" * MIN_SECRET_LENGTH
    clean_env.setenv(ENV, secret)
    assert load_secret(ENV, tmp_path / "key") == secret


def test_p2_env_secret_too_short(clean_env, tmp_path):
    clean_env.setenv(ENV, "a" * (MIN_SECRET_LENGTH - 1))
    with pytest.raises(ValueError, match="at least"):
        load_secret(ENV, tmp_path / "key")


def test_p3_missing_secret_on_production_database(clean_env, tmp_path):
    clean_env.setenv("DATABASE_URL", "postgresql://user:pw@host/db")
    with pytest.raises(RuntimeError, match="is not set"):
        load_secret(ENV, tmp_path / "key")
    assert not (tmp_path / "key").exists()


def test_p4_existing_local_key_file(clean_env, tmp_path):
    key_file = tmp_path / "key"
    key_file.write_text("  stored-local-key-" + "x" * 20 + "\n")
    assert load_secret(ENV, key_file) == "stored-local-key-" + "x" * 20


def test_p5_generates_new_local_key_file(clean_env, tmp_path, capsys):
    key_file = tmp_path / "key"
    secret = load_secret(ENV, key_file)
    assert key_file.read_text() == secret
    assert len(secret) >= MIN_SECRET_LENGTH
    assert "WARNING" in capsys.readouterr().err


# ---- extra cases found while reading the code (boundary / data-flow) ----

def test_boundary_exact_minimum_length_is_accepted(clean_env, tmp_path):
    secret = "b" * MIN_SECRET_LENGTH
    clean_env.setenv(ENV, secret)
    assert load_secret(ENV, tmp_path / "key") == secret


def test_empty_env_var_is_treated_as_missing(clean_env, tmp_path):
    clean_env.setenv(ENV, "")
    assert len(load_secret(ENV, tmp_path / "key")) >= MIN_SECRET_LENGTH


def test_default_database_url_is_sqlite(clean_env, tmp_path):
    clean_env.delenv("DATABASE_URL")
    assert len(load_secret(ENV, tmp_path / "key")) >= MIN_SECRET_LENGTH


@pytest.mark.xfail(strict=True, reason="DEFECT D1: a key file's content is not length-checked")
def test_d1_empty_key_file_must_be_rejected(clean_env, tmp_path):
    key_file = tmp_path / "key"
    key_file.write_text("")
    with pytest.raises(ValueError):
        load_secret(ENV, key_file)
