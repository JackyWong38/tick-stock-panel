from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.services import auth


@pytest.fixture(autouse=True)
def isolated_auth_store(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr("app.config._ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(auth, "_sessions", {})
    monkeypatch.setattr(auth, "_configured_cache", None)
    return tmp_path / "user_data" / "auth.json"


def _backup(password, sessions):
    salt, password_hash = auth._hash_password(password)
    return {"password_hash": password_hash, "password_salt": salt, "sessions": sessions}


def test_invalidation_replaces_sessions_after_external_write(isolated_auth_store):
    auth.set_password("old-password")
    old_token = auth.verify_and_create_session("old-password")
    assert old_token is not None
    now = auth.time.time()
    new_data = _backup("new-password", {"new-token": now + 60, "expired-token": now - 1})
    isolated_auth_store.write_text(json.dumps(new_data), encoding="utf-8")

    auth.invalidate_runtime_caches()

    assert not auth.is_valid_session(old_token)
    assert auth.is_valid_session("new-token")
    assert not auth.is_valid_session("expired-token")
    assert json.loads(isolated_auth_store.read_text())["sessions"] == {"new-token": now + 60}
    assert auth.verify_and_create_session("old-password") is None
    assert auth.verify_and_create_session("new-password") is not None


def test_backup_replaces_sessions_and_preserves_unexpired_backup_tokens(isolated_auth_store):
    auth.set_password("old-password")
    old_token = auth.verify_and_create_session("old-password")
    assert old_token is not None
    now = auth.time.time()
    new_data = _backup("new-password", {"new-token": now + 60, "expired-token": now - 1})

    auth.restore_from_backup(new_data)

    assert auth.is_configured()
    assert not auth.is_valid_session(old_token)
    assert auth.is_valid_session("new-token")
    assert not auth.is_valid_session("expired-token")
    written = json.loads(isolated_auth_store.read_text())
    assert written == {**new_data, "sessions": {"new-token": now + 60}}
    assert auth.verify_and_create_session("old-password") is None
    assert auth.verify_and_create_session("new-password") is not None


def test_legacy_backup_without_sessions_is_valid(isolated_auth_store):
    data = _backup("backup-password", {})
    del data["sessions"]
    auth.restore_from_backup(data)
    assert json.loads(isolated_auth_store.read_text())["sessions"] == {}
    assert auth.verify_and_create_session("backup-password") is not None


@pytest.mark.parametrize("change", [
    {"password_hash": "not-a-hash"},
    {"password_hash": 123},
    {"password_salt": "a" * 30},
    {"password_salt": "z" * 32},
    {"sessions": []},
    {"sessions": {"bad-token": float("inf")}},
    {"sessions": {"bad-token": float("nan")}},
    {"sessions": {"bad-token": float("-inf")}},
    {"sessions": {"bad-token": True}},
    {"sessions": {"bad-token": "9999999999"}},
    {"sessions": {"bad-token": 10**400}},
    {"sessions": {"": 9999999999}},
])
def test_invalid_backup_preserves_file_and_sessions(isolated_auth_store, change):
    auth.set_password("old-password")
    old_token = auth.verify_and_create_session("old-password")
    assert old_token is not None
    old_file = isolated_auth_store.read_bytes()
    new_data = {**_backup("new-password", {}), **change}

    with pytest.raises(ValueError):
        auth.restore_from_backup(new_data)

    assert isolated_auth_store.read_bytes() == old_file
    assert auth.is_configured()
    assert auth.is_valid_session(old_token)


@pytest.mark.parametrize("operation", ["password", "restore"])
def test_login_verified_before_password_change_cannot_create_session(monkeypatch, isolated_auth_store, operation):
    auth.set_password("old-password")
    verified = threading.Event()
    proceed = threading.Event()
    original_verify = auth._verify_password

    def pause_after_verification(*args):
        result = original_verify(*args)
        verified.set()
        assert proceed.wait(timeout=5)
        return result

    monkeypatch.setattr(auth, "_verify_password", pause_after_verification)
    with ThreadPoolExecutor(max_workers=2) as pool:
        login = pool.submit(auth.verify_and_create_session, "old-password")
        assert verified.wait(timeout=5)
        try:
            if operation == "password":
                auth.set_password("new-password")
            else:
                auth.restore_from_backup(_backup("new-password", {}))
        finally:
            proceed.set()
        assert login.result(timeout=5) is None

    assert json.loads(isolated_auth_store.read_text())["sessions"] == {}


@pytest.mark.parametrize("operation", ["password", "restore", "login", "logout"])
def test_failed_credential_write_keeps_memory_and_disk_consistent(
    monkeypatch, isolated_auth_store, operation,
):
    auth.set_password("old-password")
    old_token = auth.verify_and_create_session("old-password")
    assert old_token is not None
    old_file = isolated_auth_store.read_bytes()
    old_sessions = auth._sessions.copy()
    new_data = _backup("new-password", {})

    def fail_save(_data):
        raise OSError("simulated credential write failure")

    monkeypatch.setattr(auth, "_save", fail_save)
    operations = {
        "password": lambda: auth.set_password("new-password"),
        "restore": lambda: auth.restore_from_backup(new_data),
        "login": lambda: auth.verify_and_create_session("old-password"),
        "logout": lambda: auth.revoke_session(old_token),
    }
    with pytest.raises(OSError):
        operations[operation]()

    assert isolated_auth_store.read_bytes() == old_file
    assert auth._sessions == old_sessions
    assert auth.is_configured()
    assert auth.is_valid_session(old_token)


@pytest.mark.parametrize("content", ["{broken", "[]", "{}", '{"password_hash":"invalid"}'])
def test_damaged_file_blocks_login_bootstrap_and_initial_setup(monkeypatch, isolated_auth_store, content):
    isolated_auth_store.parent.mkdir(parents=True)
    isolated_auth_store.write_text(content, encoding="utf-8")
    original = isolated_auth_store.read_bytes()
    monkeypatch.setattr(settings, "auth_password", "environment-password")
    auth.invalidate_runtime_caches()
    assert auth.is_configured()
    assert auth.verify_and_create_session("environment-password") is None
    assert not auth.bootstrap_from_env()
    assert not auth.initialize_password("initial-password")
    assert isolated_auth_store.read_bytes() == original


def test_unreadable_store_invalidates_sessions_and_cannot_be_overwritten(monkeypatch, isolated_auth_store):
    auth.set_password("old-password")
    token = auth.verify_and_create_session("old-password")
    before = isolated_auth_store.read_bytes()
    path_type = type(isolated_auth_store)
    original_read = path_type.read_text

    def fail_read(path, *args, **kwargs):
        if path == isolated_auth_store:
            raise PermissionError("simulated credential read failure")
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "read_text", fail_read)
    auth.revoke_session(token)
    assert not auth.is_valid_session(token)
    assert auth.is_configured()
    assert not auth.initialize_password("new-password")
    assert auth.verify_and_create_session("old-password") is None
    assert isolated_auth_store.read_bytes() == before


def test_expiration_at_exact_boundary_is_invalid(monkeypatch, isolated_auth_store):
    now = 1_700_000_000.0
    monkeypatch.setattr(auth.time, "time", lambda: now)
    auth.restore_from_backup(_backup("backup-password", {"token": now + 1}))
    now += 1
    assert not auth.is_valid_session("token")
    assert json.loads(isolated_auth_store.read_text())["sessions"] == {}


def test_damaged_credentials_fail_closed_in_api(monkeypatch, isolated_auth_store):
    from app.api import auth as api

    isolated_auth_store.parent.mkdir(parents=True)
    isolated_auth_store.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(api, "_fail_counter", {})
    monkeypatch.setattr(api, "_is_local_setup", lambda _request: True)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        assert client.get("/api/auth/status").json() == {"configured": True, "authenticated": False}
        assert client.post("/api/auth/login", json={"password": "old-password"}).status_code == 401
        assert client.post("/api/auth/setup", json={"password": "new-password"}).status_code == 409
    assert isolated_auth_store.read_text() == "{}"
    # A valid, explicitly selected backup can repair the damaged store.
    auth.restore_from_backup(_backup("restored-password", {}))
    assert auth.verify_and_create_session("restored-password") is not None


def test_change_password_api_keeps_rate_limit_and_clears_sessions(monkeypatch, isolated_auth_store):
    from app.api import auth as api

    auth.set_password("old-password")
    token = auth.verify_and_create_session("old-password")
    another_token = auth.verify_and_create_session("old-password")
    old_file = isolated_auth_store.read_bytes()
    monkeypatch.setattr(api, "_fail_counter", {})
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        headers = {"Cookie": f"{api.COOKIE_NAME}={token}"}
        bad = client.post("/api/auth/change-password", json={
            "old_password": "wrong-password", "new_password": "new-password",
        }, headers=headers)
        assert bad.status_code == 401
        assert isolated_auth_store.read_bytes() == old_file
        assert auth.is_valid_session(token)
        assert auth.is_valid_session(another_token)
        assert len(api._fail_counter) == 1
        success = client.post("/api/auth/change-password", json={
            "old_password": "old-password", "new_password": "new-password",
        }, headers=headers)
        assert success.status_code == 200
        assert success.json()["ok"] is True
        assert api._fail_counter == {}
    assert not auth.is_valid_session(token)
    assert not auth.is_valid_session(another_token)
    assert json.loads(isolated_auth_store.read_text())["sessions"] == {}
    assert auth.verify_and_create_session("old-password") is None
    assert auth.verify_and_create_session("new-password") is not None


def test_change_password_race_with_restore_cannot_overwrite_new_credentials(monkeypatch, isolated_auth_store):
    from app.api import auth as api

    auth.set_password("old-password")
    token = auth.verify_and_create_session("old-password")
    verified = threading.Event()
    proceed = threading.Event()
    original_hash = auth._hash_password

    def pause_before_commit(password, *args):
        result = original_hash(password, *args)
        if password == "attempted-change":
            verified.set()
            assert proceed.wait(timeout=5)
        return result

    monkeypatch.setattr(auth, "_hash_password", pause_before_commit)
    monkeypatch.setattr(api, "_fail_counter", {})
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        change = pool.submit(client.post, "/api/auth/change-password", json={
            "old_password": "old-password", "new_password": "attempted-change",
        }, headers={"Cookie": f"{api.COOKIE_NAME}={token}"})
        assert verified.wait(timeout=5)
        try:
            auth.restore_from_backup(_backup("restored-password", {}))
        finally:
            proceed.set()
        response = change.result(timeout=5)
    assert response.status_code == 401
    assert auth.verify_and_create_session("attempted-change") is None
    assert auth.verify_and_create_session("restored-password") is not None
