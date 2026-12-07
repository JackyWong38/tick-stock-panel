from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import secrets_store
from app.config import settings
from app.main import app
from app.services import ai_profiles, ai_provider


@pytest.fixture
def ai_settings(tmp_path, monkeypatch):
    path = tmp_path / "secrets.json"
    monkeypatch.setattr(secrets_store, "_path", lambda: path)
    monkeypatch.setattr("app.services.auth.is_configured", lambda: False)
    monkeypatch.setattr(settings, "ai_api_key", "legacy-primary-key")
    monkeypatch.setattr(settings, "ai_base_url", "https://primary.example/v1")
    monkeypatch.setattr(settings, "ai_model", "primary-model")
    return TestClient(app, base_url="http://127.0.0.1:3018", client=("127.0.0.1", 5080)), path


def save_backup(client):
    response = client.post("/api/settings/ai/profiles", json={
        "name": "备用", "provider": "openai_compat", "protocol": "responses",
        "base_url": "https://backup.example/v1", "api_key": "independent-backup-key",
        "model": "backup-model", "context_window": 1000000,
    })
    assert response.status_code == 200
    assert "independent-backup-key" not in response.text
    return response.json()["profiles"][1]["id"]


def test_migrates_current_configuration_and_only_switches_when_requested(ai_settings):
    client, path = ai_settings
    initial = client.get("/api/settings/ai/profiles").json()
    assert initial["active_id"] == initial["primary_id"] == "main"
    assert initial["profiles"][0]["model"] == "primary-model"
    assert not path.exists()
    backup_id = save_backup(client)
    assert ai_provider.current_openai_model() == "primary-model"
    assert secrets_store.get_ai_key() == "legacy-primary-key"

    renamed = client.put(f"/api/settings/ai/profiles/{backup_id}", json={"name": "备用模型"})
    assert renamed.status_code == 200 and renamed.json()["active_id"] == "main"
    assert client.post(f"/api/settings/ai/profiles/{backup_id}/activate").json()["active_id"] == backup_id
    assert ai_provider.current_openai_model() == "backup-model"
    assert ai_provider.current_ai_protocol() == "responses"
    assert ai_provider.current_ai_context_window() == 1000000
    assert secrets_store.get_ai_key() == "independent-backup-key"
    assert client.get("/api/settings").json()["ai_model"] == "backup-model"

    assert client.delete("/api/settings/ai/profiles/main").status_code == 400
    assert client.delete(f"/api/settings/ai/profiles/{backup_id}").json()["active_id"] == "main"
    assert ai_provider.current_openai_model() == "primary-model"


def test_blank_legacy_fields_keep_env_fallback_through_profile_migration(ai_settings):
    client, _ = ai_settings
    secrets_store.save({"ai_api_key": "", "ai_base_url": "", "ai_model": ""})
    assert secrets_store.get_ai_key() == "legacy-primary-key"
    save_backup(client)
    assert ai_provider.current_openai_model() == "primary-model"
    assert secrets_store.get_ai_config("ai_base_url") == "https://primary.example/v1"
    assert secrets_store.get_ai_key() == "legacy-primary-key"


def test_primary_is_independent_and_legacy_clear_keeps_other_profiles(ai_settings):
    client, _ = ai_settings
    backup_id = save_backup(client)
    primary = client.post(f"/api/settings/ai/profiles/{backup_id}/primary").json()
    assert primary["primary_id"] == backup_id and primary["active_id"] == "main"
    assert client.delete("/api/settings/ai").status_code == 200
    assert secrets_store.get_ai_key() == ""
    assert client.get("/api/settings/ai/profiles").json()["profiles"][1]["has_api_key"]
    assert client.post(f"/api/settings/ai/profiles/{backup_id}/activate").status_code == 200
    assert secrets_store.get_ai_key() == "independent-backup-key"


def test_selected_probe_isolated_from_other_origins_and_active_key(ai_settings, monkeypatch):
    client, _ = ai_settings
    backup_id = save_backup(client)
    probe = AsyncMock(return_value="OK")
    monkeypatch.setattr(ai_provider, "probe_ai_config", probe)
    draft = {"provider": "openai_compat", "protocol": "responses", "model": "backup-model"}
    for profile_id, url, key in (
        (backup_id, "https://backup.example/v2", "independent-backup-key"),
        (backup_id, "https://different.example", ""),
        ("", "https://primary.example/v1", ""),
    ):
        reply = client.post("/api/settings/ai/test", json={**draft, "profile_id": profile_id, "base_url": url})
        assert reply.status_code == 200
        assert probe.call_args.kwargs["api_key"] == key
    assert client.get("/api/settings/ai/profiles").json()["active_id"] == "main"


def test_backup_address_change_does_not_carry_key_to_another_host(ai_settings):
    client, _ = ai_settings
    backup_id = save_backup(client)
    edited = client.put(f"/api/settings/ai/profiles/{backup_id}", json={"name": "备用", "base_url": "https://another.example"})
    assert edited.status_code == 200 and not edited.json()["profiles"][1]["has_api_key"]
    assert client.post(f"/api/settings/ai/profiles/{backup_id}/activate").status_code == 400
    assert secrets_store.get_ai_key() == "legacy-primary-key"


def test_ai_scope_pins_credentials_while_other_writers_keep_edits(ai_settings):
    client, _ = ai_settings
    backup_id = save_backup(client)
    with secrets_store.ai_config_scope():
        assert secrets_store.get_ai_key() == "legacy-primary-key"
        with ThreadPoolExecutor(max_workers=2) as writer:
            switched = writer.submit(ai_profiles.activate, backup_id)
            unrelated = writer.submit(secrets_store.save, {"some_other_key": "kept"})
            switched.result()
            unrelated.result()
        assert ai_provider.current_openai_model() == "primary-model"
        assert secrets_store.get_ai_config("ai_base_url") == "https://primary.example/v1"
    assert secrets_store.get_ai_key() == "independent-backup-key"
    assert ai_provider.current_openai_model() == "backup-model"
    assert secrets_store.load()["some_other_key"] == "kept"


def test_legacy_save_requires_key_when_api_host_changes(ai_settings):
    """旧版 /api/settings/ai 换主机但不填 Key: 拒绝, 不能把旧 Key 发给新端点。"""
    client, _ = ai_settings
    base = {"provider": "openai_compat", "model": "m1"}
    first = client.post("/api/settings/ai", json={**base, "base_url": "https://primary.example/v1", "api_key": "k1"})
    assert first.status_code == 200, first.text

    # 同主机改模型: 允许沿用旧 Key
    same = client.post("/api/settings/ai", json={**base, "base_url": "https://primary.example/v1", "model": "m2"})
    assert same.status_code == 200, same.text

    # 换主机但未提供新 Key: 400
    moved = client.post("/api/settings/ai", json={**base, "base_url": "https://evil.example/v1"})
    assert moved.status_code == 400
    assert "API Key" in moved.json()["detail"]

    # 换主机并显式提供新 Key: 允许
    moved_ok = client.post("/api/settings/ai", json={**base, "base_url": "https://evil.example/v1", "api_key": "k2"})
    assert moved_ok.status_code == 200, moved_ok.text
