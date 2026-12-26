"""Provider credential schema, local persistence, and client construction."""

from __future__ import annotations

import os
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, get_args, get_type_hints
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from platformdirs import user_data_path

from .buderus import BuderusClient
from .config_file import RevisionedJsonFile
from .deye import DeyeClient


@dataclass(frozen=True)
class DeyeCredentials:
    app_id: str = field(repr=False, metadata={"label": "App ID", "secret": True})
    app_secret: str = field(repr=False, metadata={"label": "App secret", "secret": True})
    email: str = field(repr=False, metadata={"label": "Account email"})
    password: str = field(repr=False, metadata={"label": "Password", "secret": True})
    base_url: str = field(repr=False, metadata={"label": "API URL", "format": "url"})
    timezone: str | None = field(default=None, metadata={"label": "IANA timezone (optional)",
                                                        "format": "timezone"})


@dataclass(frozen=True)
class BuderusCredentials:
    api_key: str = field(repr=False, metadata={"label": "API key", "secret": True})
    base_url: str = field(repr=False, metadata={"label": "API URL", "format": "url"})
    timezone: str = field(default="Europe/Berlin", metadata={"label": "IANA timezone",
                                                             "format": "timezone"})


@dataclass(frozen=True)
class Credentials:
    deye: DeyeCredentials | None = field(default=None, repr=False, metadata={"label": "Deye Cloud"})
    buderus: BuderusCredentials | None = field(default=None, repr=False,
                                               metadata={"label": "Bosch Home Comfort"})

    def client(self, provider: str, *, cache_size_mb: float = 64) -> DeyeClient | BuderusClient | None:
        """Construct one provider client from this validated configuration."""
        validated = validate_credentials(credentials_payload(self))
        if provider == "deye":
            return (DeyeClient(**vars(validated.deye), cache_size_mb=cache_size_mb)
                    if validated.deye else None)
        if provider == "buderus":
            return (BuderusClient(**vars(validated.buderus), cache_size_mb=cache_size_mb)
                    if validated.buderus else None)
        raise ValueError("Unknown provider")


@dataclass(frozen=True)
class CredentialField:
    name: str
    label: str
    secret: bool
    has_default: bool
    default: str | None


@dataclass(frozen=True)
class ProviderSpec:
    key: str
    label: str
    fields: tuple[CredentialField, ...]
    model: type


def provider_specs() -> tuple[ProviderSpec, ...]:
    """Public prompt metadata derived from the typed credential models."""
    hints = get_type_hints(Credentials)
    result = []
    for provider in fields(Credentials):
        model = next(item for item in get_args(hints[provider.name]) if item is not type(None))
        definitions = tuple(
            CredentialField(
                name=item.name,
                label=item.metadata.get("label", item.name.replace("_", " ").capitalize()),
                secret=item.metadata.get("secret", False),
                has_default=item.default is not MISSING,
                default=item.default if item.default is not MISSING else None,
            )
            for item in fields(model)
        )
        result.append(ProviderSpec(provider.name, provider.metadata["label"], definitions, model))
    return tuple(result)


def _url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("API URL is required")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("API URL must be an HTTP(S) URL without embedded credentials")
    return value.strip()


def _timezone(value: Any, *, optional: bool = False) -> str | None:
    if optional and value in (None, ""):
        return None
    if not isinstance(value, str):
        raise TypeError("A valid IANA timezone is required")
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("A valid IANA timezone is required") from exc
    return value


def _required(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} is required")
    return value.strip()


def validate_credentials(raw: Any) -> Credentials:
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("Unsupported credential schema")
    specs = provider_specs()
    if set(raw) - {"schema_version", *(spec.key for spec in specs)}:
        raise ValueError("Unknown credential fields")
    providers = {}
    for spec in specs:
        item = raw.get(spec.key)
        if item is None:
            providers[spec.key] = None
            continue
        definitions = fields(spec.model)
        if not isinstance(item, dict) or set(item) - {part.name for part in definitions}:
            raise ValueError(f"Invalid {spec.label} configuration")
        values = {}
        for part in definitions:
            value = item.get(part.name, part.default if part.default is not MISSING else None)
            if part.metadata.get("format") == "url":
                values[part.name] = _url(value)
            elif part.metadata.get("format") == "timezone":
                values[part.name] = _timezone(value, optional=part.default is None)
            else:
                values[part.name] = _required(item, part.name)
        providers[spec.key] = spec.model(**values)
    return Credentials(**providers)


def credentials_payload(config: Credentials) -> dict[str, Any]:
    return {"schema_version": 1, **{
        spec.key: asdict(value) if (value := getattr(config, spec.key)) else None
        for spec in provider_specs()
    }}


def default_data_dir() -> Path:
    """Application-managed files, optionally redirected by the administrator."""
    return (Path(os.environ["HEF_DATA_DIR"]).expanduser() if os.getenv("HEF_DATA_DIR")
            else user_data_path("home-energy-flow", appauthor=False))


def default_credentials_path() -> Path:
    """The same local-user file used by the web app in local mode."""
    return default_data_dir() / "users" / "local" / "credentials.json"


class CredentialStore:
    def __init__(self, path: str | Path | None = None):
        self.file = RevisionedJsonFile(path if path is not None else default_credentials_path())

    @property
    def path(self) -> Path:
        return self.file.path

    def revision(self) -> str:
        return self.file.revision()

    def load(self) -> tuple[Credentials, str]:
        raw, revision = self.file.read({"schema_version": 1})
        return validate_credentials(raw), revision

    def save(self, config: Credentials, expected_revision: str) -> str:
        payload = credentials_payload(config)
        validate_credentials(payload)
        return self.file.write(payload, expected_revision)
