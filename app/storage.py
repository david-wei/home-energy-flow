"""Web deployment settings, user identity, and user-scoped view files."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from app.config import AppConfig, validate_config
from home_energy_flow.config_file import RevisionedJsonFile
from home_energy_flow.credentials import CredentialStore, default_data_dir


@dataclass(frozen=True)
class Deployment:
    auth_mode: str
    user_header: str
    data_dir: Path
    cache_size_mb: float

    @classmethod
    def from_env(cls) -> Deployment:
        mode = os.getenv("HEF_AUTH_MODE", "local").strip().lower()
        if mode not in ("local", "proxy"):
            raise ValueError("HEF_AUTH_MODE must be local or proxy")
        header = os.getenv("HEF_USER_HEADER", "Remote-User").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]+", header):
            raise ValueError("HEF_USER_HEADER is invalid")
        data_dir = default_data_dir()
        budget = float(os.getenv("HEF_CACHE_SIZE_MB", "64"))
        if not 0 <= budget <= 4096:
            raise ValueError("HEF_CACHE_SIZE_MB must be between 0 and 4096")
        return cls(mode, header, data_dir, budget)


def user_key(mode: str, identity: str | None = None) -> str:
    if mode == "local":
        return "local"
    if mode != "proxy" or not isinstance(identity, str) or not identity or identity != identity.strip():
        raise ValueError("Missing or invalid authenticated user identity")
    if len(identity) > 512 or not identity.isprintable() or any(char.isspace() for char in identity) or "," in identity:
        raise ValueError("Invalid authenticated user identity")
    return "proxy-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def views_payload(config: AppConfig) -> dict:
    return {"schema_version": 1, "default_view": config.default_view,
            "views": [{"id": view.id, "name": view.name,
                       "stations": [asdict(ref) for ref in view.stations],
                       "location": asdict(view.location)} for view in config.views]}


class UserStore:
    def __init__(self, data_dir: Path, key: str):
        self.directory = data_dir / "users" / key
        self.views = RevisionedJsonFile(self.directory / "views.json")
        self.credentials = CredentialStore(self.directory / "credentials.json")

    def read_views(self) -> tuple[AppConfig, str]:
        raw, revision = self.views.read({"schema_version": 1, "default_view": None, "views": []})
        return validate_config(raw), revision

    def write_views(self, config: AppConfig, expected_revision: str) -> str:
        payload = views_payload(config)
        validate_config(payload)
        return self.views.write(payload, expected_revision)
