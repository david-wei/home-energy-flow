from examples import manage_credentials
from home_energy_flow import CredentialStore, Credentials, DeyeCredentials


def test_terminal_manager_add_edit_and_remove(monkeypatch, tmp_path, capsys):
    path = tmp_path / "credentials.json"
    answers = iter(["1", "2", "id", "secret-value", "mail@example.test", "password",
                    "https://deye.example.test", "UTC", "0", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert manage_credentials.main(["--file", str(path)]) == 0
    stored, _ = CredentialStore(path).load()
    assert stored.deye.app_secret == "secret-value"
    assert "Input is visible while typing" in capsys.readouterr().out

    answers = iter(["1", "2", "", "", "", "", "https://new.example.test", "", "0", "0"])
    assert manage_credentials.main(["--file", str(path)]) == 0
    stored, _ = CredentialStore(path).load()
    assert stored.deye.app_secret == "secret-value"
    assert stored.deye.base_url == "https://new.example.test"

    answers = iter(["1", "4", "REMOVE", "0", "0"])
    assert manage_credentials.main(["--file", str(path)]) == 0
    assert CredentialStore(path).load()[0].deye is None


def test_terminal_manager_status_does_not_create_file(tmp_path, capsys):
    path = tmp_path / "credentials.json"
    assert manage_credentials.main(["--file", str(path), "--status"]) == 0
    output = capsys.readouterr().out
    assert str(path) in output
    assert "not configured" in output
    assert not path.exists()


def test_provider_fields_start_masked_and_can_be_revealed_then_hidden(monkeypatch, tmp_path, capsys):
    path = tmp_path / "credentials.json"
    store = CredentialStore(path)
    store.save(Credentials(deye=DeyeCredentials(
        "id-value", "secret-value", "mail@example.test", "password-value",
        "https://deye.example.test", "UTC",
    )), "missing")
    answers = iter(["1", "1", "1", "0", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert manage_credentials.main(["--file", str(path)]) == 0
    output = capsys.readouterr().out
    before_reveal, after_reveal = output.split("1 Hide all fields", 1)
    assert "App secret: ********" in before_reveal
    assert "Account email: ********" in before_reveal
    assert "API URL: ********" in before_reveal
    assert "App secret: secret-value" in before_reveal
    assert "Account email: mail@example.test" in before_reveal
    assert "API URL: https://deye.example.test" in before_reveal
    assert "App secret: ********" in after_reveal


def test_provider_menu_exposes_api_test_action(monkeypatch, tmp_path):
    calls = []
    answers = iter(["2", "3", "0", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(manage_credentials, "test_provider",
                        lambda _config, provider: calls.append(provider))
    assert manage_credentials.main(["--file", str(tmp_path / "credentials.json")]) == 0
    assert calls == ["buderus"]
