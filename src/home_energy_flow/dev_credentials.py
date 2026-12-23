"""Opt-in helpers for credentials in a local development ``.env`` file.

This module does not load files on import. Existing process environment values
take precedence unless ``override=True`` is requested explicitly.
"""

import os
from pathlib import Path

from .buderus import BuderusClient
from .deye import DeyeClient


def load_dev_env(path: str | Path | None = None, *, override: bool = False) -> dict[str, str]:
    """Load simple ``KEY=value`` entries from the repository's ignored ``.env``.

    Supports blank lines, comments, and matching single or double quotes. This
    intentionally does not implement shell expansion or command execution.
    """
    env_path = Path(path) if path is not None else Path(__file__).resolve().parents[2] / ".env"
    loaded: dict[str, str] = {}
    for line_number, raw_line in enumerate(env_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key or not key.replace("_", "").isalnum():
            raise ValueError(f"Invalid .env entry at {env_path}:{line_number}")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        loaded[key] = value
        if override or key not in os.environ:
            os.environ[key] = value
    return loaded


def deye_from_env() -> DeyeClient:
    """Create a Deye client from the documented ``DEYE_*`` environment keys."""
    return DeyeClient(
        app_id=os.environ["DEYE_APP_ID"],
        app_secret=os.environ["DEYE_APP_SECRET"],
        email=os.environ["DEYE_EMAIL"],
        password=os.environ["DEYE_PASSWORD"],
        base_url=os.environ["DEYE_API_URL"],
        timezone=os.environ.get("DEYE_TIMEZONE") or None,
    )


def buderus_from_env() -> BuderusClient:
    """Create a Bosch Open Web API client from ``BOSCH_*`` environment keys."""
    return BuderusClient(
        api_key=os.environ["BOSCH_API_KEY"],
        base_url=os.environ["BOSCH_API_URL"],
        timezone=os.environ.get("BOSCH_TIMEZONE", "Europe/Berlin"),
    )
