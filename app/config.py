"""Validated JSON persistence for shared installation views."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "views.json"


@dataclass(frozen=True)
class StationRef:
    provider: str
    station_id: str


@dataclass(frozen=True)
class Location:
    name: str
    latitude: float
    longitude: float
    timezone: str


@dataclass(frozen=True)
class View:
    id: str
    name: str
    stations: tuple[StationRef, ...]
    location: Location


@dataclass(frozen=True)
class AppConfig:
    default_view: str | None
    views: tuple[View, ...]


def validate_config(raw: Any) -> AppConfig:
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("Unsupported or invalid view configuration schema")
    entries = raw.get("views")
    if not isinstance(entries, list):
        raise TypeError("views must be a list")
    views: list[View] = []
    ids: set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            raise TypeError("Each view must be an object")
        view_id, name = item.get("id"), item.get("name")
        if not isinstance(view_id, str) or not view_id or view_id in ids:
            raise ValueError("View IDs must be non-empty and unique")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("View names must not be empty")
        ids.add(view_id)
        refs_raw = item.get("stations", [])
        if not isinstance(refs_raw, list):
            raise TypeError("stations must be a list")
        refs = tuple(StationRef(str(ref["provider"]), str(ref["station_id"])) for ref in refs_raw)
        if any(not ref.provider or not ref.station_id for ref in refs):
            raise ValueError("Station references require provider and station_id")
        if len(set(refs)) != len(refs):
            raise ValueError("Station references must be unique within a view")
        loc = item.get("location")
        if not isinstance(loc, dict):
            raise TypeError("Each view requires a location")
        try:
            location = Location(
                str(loc["name"]), float(loc["latitude"]), float(loc["longitude"]),
                str(loc["timezone"]),
            )
            if not -90 <= location.latitude <= 90 or not -180 <= location.longitude <= 180:
                raise ValueError
            ZoneInfo(location.timezone)
            if not location.name.strip():
                raise ValueError
        except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Invalid view location; check coordinates and IANA timezone") from exc
        views.append(View(view_id, name.strip(), refs, location))
    default = raw.get("default_view")
    if default is not None and default not in ids:
        raise ValueError("default_view must reference a configured view")
    return AppConfig(default, tuple(views))


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        return AppConfig(None, ())
    return validate_config(json.loads(path.read_text(encoding="utf-8")))


def save_config(config: AppConfig, path: Path = CONFIG_PATH) -> None:
    validated = validate_config({
        "schema_version": 1,
        "default_view": config.default_view,
        "views": [
            {"id": v.id, "name": v.name, "stations": [asdict(s) for s in v.stations],
             "location": asdict(v.location)} for v in config.views
        ],
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="views-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({
                "schema_version": 1, "default_view": validated.default_view,
                "views": [
                    {"id": v.id, "name": v.name, "stations": [asdict(s) for s in v.stations],
                     "location": asdict(v.location)} for v in validated.views
                ],
            }, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def new_view_id() -> str:
    return uuid4().hex[:12]


def location_from_city(name: str, latitude: float, longitude: float, timezone: str) -> Location:
    """Build and validate a manually selected view location."""
    return Location(name.strip(), float(latitude), float(longitude), timezone)
