from dataclasses import replace

import pytest

from app.config import AppConfig
from app.storage import UserStore, user_key
from home_energy_flow.config_file import ConfigurationConflict
from home_energy_flow.credentials import (
    BuderusCredentials,
    CredentialStore,
    Credentials,
    DeyeCredentials,
    default_credentials_path,
    validate_credentials,
)


def test_user_keys_are_safe_and_isolated():
    assert user_key("local") == "local"
    assert user_key("proxy", "Alice") != user_key("proxy", "alice")
    assert user_key("proxy", "local") != "local"
    assert "/" not in user_key("proxy", "../alice")
    for identity in (None, "", " alice", "alice, bob", "alice\nadmin"):
        with pytest.raises(ValueError):
            user_key("proxy", identity)


def test_separate_user_files_and_revision_conflict(tmp_path):
    alice = UserStore(tmp_path, user_key("proxy", "alice"))
    bob = UserStore(tmp_path, user_key("proxy", "bob"))
    empty, revision = alice.credentials.load()
    assert empty == Credentials()
    assert bob.credentials.load()[0] == Credentials()
    configured = Credentials(buderus=BuderusCredentials("secret", "https://example.test"))
    saved_revision = alice.credentials.save(configured, revision)
    assert saved_revision != revision
    assert alice.credentials.load()[0] == configured
    assert bob.credentials.load()[0] == Credentials()
    with pytest.raises(ConfigurationConflict):
        alice.credentials.save(Credentials(), revision)
    assert "secret" not in repr(configured)
    assert "secret" not in repr(configured.buderus)


def test_view_revision_conflict(tmp_path):
    store = UserStore(tmp_path, "local")
    config, revision = store.read_views()
    assert config == AppConfig(None, ())
    store.write_views(replace(config), revision)
    with pytest.raises(ConfigurationConflict):
        store.write_views(config, revision)


def test_standalone_store_uses_local_app_path(monkeypatch, tmp_path):
    monkeypatch.setenv("HEF_DATA_DIR", str(tmp_path))
    store = CredentialStore()
    assert store.path == default_credentials_path() == tmp_path / "users" / "local" / "credentials.json"
    config, revision = store.load()
    assert config == Credentials()
    store.save(Credentials(buderus=BuderusCredentials("secret", "https://example.test")), revision)
    assert UserStore(tmp_path, "local").credentials.load()[0].buderus.api_key == "secret"


def test_credential_store_roundtrips_both_providers(tmp_path):
    store = CredentialStore(tmp_path / "credentials.json")
    _, revision = store.load()
    saved = Credentials(
        deye=DeyeCredentials("id", "secret", "mail@example.test", "password",
                             "https://deye.example.test", "UTC"),
        buderus=BuderusCredentials("key", "https://bosch.example.test", "Europe/Berlin"),
    )
    next_revision = store.save(saved, revision)
    assert store.load() == (saved, next_revision)
    with pytest.raises(ConfigurationConflict):
        store.save(Credentials(), revision)


def test_library_client_factory_uses_validated_values(monkeypatch):
    import home_energy_flow.credentials as module

    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(module, "DeyeClient", FakeClient)
    config = validate_credentials({"schema_version": 1, "deye": {
        "app_id": "id", "app_secret": "secret", "email": "mail@example.test",
        "password": "password", "base_url": "https://example.test", "timezone": None}})
    assert config.client("deye", cache_size_mb=3) is not None
    assert calls == [{"app_id": "id", "app_secret": "secret", "email": "mail@example.test",
                      "password": "password", "base_url": "https://example.test",
                      "timezone": None, "cache_size_mb": 3}]
    assert config.client("buderus") is None
    assert "secret" not in repr(config.deye)
    assert "password" not in repr(config.deye)
    with pytest.raises(ValueError, match="Unknown provider"):
        config.client("other")


def test_credential_validation_rejects_bad_endpoint_and_schema():
    with pytest.raises(ValueError):
        validate_credentials({"schema_version": 2})
    with pytest.raises(ValueError):
        validate_credentials({"schema_version": 1, "buderus": {
            "api_key": "key", "base_url": "file:///etc/passwd"}})


def test_proxy_mode_rejects_missing_identity(monkeypatch, tmp_path):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("HEF_AUTH_MODE", "proxy")
    monkeypatch.setenv("HEF_DATA_DIR", str(tmp_path))
    app = AppTest.from_file(Path(__file__).resolve().parents[1] / "app" / "app.py")
    app.run()
    assert not app.exception
    assert any("access" in item.value for item in app.error)
    assert not (tmp_path / "users").exists()
