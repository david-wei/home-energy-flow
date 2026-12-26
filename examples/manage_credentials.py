"""Interactive manager for the library's local provider credential file.

Run ``python examples/manage_credentials.py`` after installing home-energy-flow.
Use ``--file PATH`` to manage an explicitly selected credential file.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import replace
from pathlib import Path

from home_energy_flow import (
    ConfigurationConflict,
    CredentialStore,
    Credentials,
    EnergyDataError,
    default_credentials_path,
    provider_specs,
    validate_credentials,
)
from home_energy_flow.credentials import credentials_payload


def show_status(store: CredentialStore, config: Credentials) -> None:
    print(f"\nCredential file: {store.path.resolve()}")
    if store.path.resolve() != default_credentials_path().resolve():
        print(f"Default local file: {default_credentials_path().resolve()}")
    print(f"File exists: {'yes' if store.path.is_file() else 'no'}")
    if os.getenv("HEF_DATA_DIR"):
        print("Data directory: HEF_DATA_DIR override")
    for spec in provider_specs():
        print(f"{spec.label}: {'configured' if getattr(config, spec.key) else 'not configured'}")


def edit_provider(config: Credentials, provider: str) -> Credentials:
    """Prompt for one provider; blank answers retain existing values."""
    spec = next(item for item in provider_specs() if item.key == provider)
    payload = credentials_payload(config)
    current = payload[provider] or {}
    proposed = dict(current)
    print(f"\nConfigure {spec.label}. Leave a field blank to keep its saved value.")
    print("Input is visible while typing, including secret fields.")
    for item in spec.fields:
        saved = " (saved; Enter keeps)" if current.get(item.name) else ""
        default = f" [{item.default}]" if item.default and not saved and not item.secret else ""
        prompt = f"{item.label}{saved}{default}: "
        answer = input(prompt).strip()
        if answer:
            proposed[item.name] = answer
        elif item.has_default and item.name not in proposed:
            proposed[item.name] = item.default
    payload[provider] = proposed
    return validate_credentials(payload)


def test_provider(config: Credentials, provider: str) -> None:
    spec = next(item for item in provider_specs() if item.key == provider)
    client = None
    try:
        client = config.client(provider)
        if client is None:
            print(f"{spec.label} is not configured.")
            return
        stations = client.stations()
        print(f"Connection succeeded: {len(stations)} station(s) found.")
    except (EnergyDataError, OSError, TypeError, ValueError) as exc:
        print(f"Connection failed ({type(exc).__name__}). Check the saved values and endpoint.")
    finally:
        if client is not None:
            client.close()


def show_fields(config: Credentials, provider: str, *, reveal: bool = False) -> None:
    """Display every field, hiding saved values until explicitly revealed."""
    spec = next(item for item in provider_specs() if item.key == provider)
    saved = getattr(config, provider)
    print(f"\n{spec.label} fields:")
    for item in spec.fields:
        value = getattr(saved, item.name) if saved is not None else None
        display = str(value) if reveal and value not in (None, "") else (
            "********" if value not in (None, "") else "(not set)")
        print(f"  {item.label}: {display}")


def provider_menu(store: CredentialStore, provider: str) -> int | None:
    """Return to the top menu, or return an exit status on EOF or error."""
    spec = next(item for item in provider_specs() if item.key == provider)
    revealed = False
    while True:
        try:
            config, revision = store.load()
        except (OSError, TypeError, ValueError) as exc:
            print(f"Could not read the credential file ({type(exc).__name__}).")
            return 1
        show_fields(config, provider, reveal=revealed)
        print(f"\n1 {'Hide' if revealed else 'Show'} all fields")
        print("2 Edit fields   3 Test on API   4 Remove credentials   0 Back")
        try:
            choice = input("Choice: ").strip()
            if choice == "0":
                return None
            if choice == "1":
                revealed = not revealed
            elif choice == "2":
                updated = edit_provider(config, spec.key)
                if updated == config:
                    print("No changes to save.")
                    continue
                store.save(updated, revision)
                revealed = False
                print(f"{spec.label} saved.")
            elif choice == "3":
                test_provider(config, spec.key)
            elif choice == "4":
                if getattr(config, spec.key) is None:
                    print("Provider is already unconfigured.")
                    continue
                if input(f"Type REMOVE to delete {spec.label} credentials: ").strip() != "REMOVE":
                    print("Removal canceled.")
                    continue
                store.save(replace(config, **{spec.key: None}), revision)
                revealed = False
                print(f"{spec.label} removed.")
            else:
                print("Choose one of the listed numbers.")
        except ConfigurationConflict:
            revealed = False
            print("The file changed in another session. Review the current status and retry.")
        except (OSError, TypeError, ValueError, TimeoutError) as exc:
            print(f"Could not save credentials: {exc}")
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            return 0


def run(store: CredentialStore) -> int:
    while True:
        try:
            config, _ = store.load()
        except (OSError, TypeError, ValueError) as exc:
            print(f"Could not read the credential file ({type(exc).__name__}).")
            return 1
        show_status(store, config)
        specs = provider_specs()
        print("\nSelect a credential set:")
        for index, spec in enumerate(specs, start=1):
            print(f"{index} {spec.label}")
        print("0 Exit")
        try:
            choice = input("Choice: ").strip()
            if choice == "0":
                return 0
            if choice.isdecimal() and 1 <= int(choice) <= len(specs):
                result = provider_menu(store, specs[int(choice) - 1].key)
                if result is not None:
                    return result
            else:
                print("Choose one of the listed numbers.")
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, help="Credential file to manage (default: local user file)")
    parser.add_argument("--status", action="store_true", help="Show path and provider status, then exit")
    args = parser.parse_args(argv)
    store = CredentialStore(args.file)
    if not args.status:
        return run(store)
    try:
        config, _ = store.load()
    except (OSError, TypeError, ValueError) as exc:
        print(f"Could not read the credential file ({type(exc).__name__}).")
        return 1
    show_status(store, config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
