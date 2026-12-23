"""Shared models and query behavior."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, TypeAlias
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

from .exceptions import QueryValidationError, UnsupportedParameterError

DateTimeLike: TypeAlias = str | date | datetime | pd.Timestamp
Resolution: TypeAlias = Literal["native", "hour", "day", "month", "year"]
StationType: TypeAlias = Literal[
    "solar", "heat_pump", "battery", "electricity_meter", "ev_charger",
    "heating_system", "other",
]
Aggregation: TypeAlias = Literal["sum", "mean"]
_RESOLUTION_ORDER: dict[str, int] = {"hour": 0, "day": 1, "month": 2, "year": 3}


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    provider: str
    type: StationType
    timezone: str
    model: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class Parameter:
    id: str
    name: str
    unit: str
    aggregation: Aggregation
    resolutions: tuple[Resolution, ...]
    description: str | None = None


def normalize_time(value: DateTimeLike, timezone: str) -> pd.Timestamp:
    """Parse and localize a date/time, rejecting DST gaps and overlaps."""
    try:
        zone = ZoneInfo(timezone)
        result = pd.Timestamp(value)
        if result.tzinfo is None:
            result = result.tz_localize(zone, ambiguous="raise", nonexistent="raise")
        else:
            result = result.tz_convert(zone)
        return result
    except Exception as exc:
        if not isinstance(exc, (ValueError, TypeError, ZoneInfoNotFoundError, pd.errors.OutOfBoundsDatetime)) and type(exc).__name__ not in {"AmbiguousTimeError", "NonExistentTimeError"}:
            raise
        raise QueryValidationError(f"Invalid date/time or timezone: {value!r} ({timezone})") from exc


class EnergyClient(ABC):
    """Provider-independent read-only historical data interface."""

    @abstractmethod
    def stations(self) -> list[Station]:
        """Return installations accessible to this client."""

    @abstractmethod
    def parameters(self, station_id: str) -> list[Parameter]:
        """Return implemented parameters for an installation."""

    def history(
        self, station_id: str, start: DateTimeLike, end: DateTimeLike,
        resolution: Resolution = "day", parameters: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """Fetch history as a local-time wide DataFrame."""
        station = next((s for s in self.stations() if s.id == str(station_id)), None)
        if station is None:
            raise QueryValidationError(f"Unknown station: {station_id}")
        begin, finish = normalize_time(start, station.timezone), normalize_time(end, station.timezone)
        if begin >= finish:
            raise QueryValidationError("start must precede end")
        if resolution not in ("native", "hour", "day", "month", "year"):
            raise QueryValidationError(f"Invalid resolution: {resolution}")
        available = {p.id: p for p in self.parameters(str(station_id))}
        explicit = parameters is not None
        requested = list(available) if parameters is None else list(parameters)
        if len(set(requested)) != len(requested):
            raise QueryValidationError("parameters must not contain duplicates")

        groups: dict[Resolution, list[str]] = {}
        for key in requested:
            parameter = available.get(key)
            if parameter is None:
                raise UnsupportedParameterError(f"Unsupported parameter: {key}")
            effective = self._effective_resolution(resolution, parameter)
            if effective is None:
                if explicit:
                    raise UnsupportedParameterError(
                        f"Parameter {key!r} does not support resolution {resolution!r}"
                    )
                continue
            self._validate_alignment(begin, finish, effective)
            groups.setdefault(effective, []).append(key)

        if not groups:
            raise UnsupportedParameterError(
                f"No available parameters support resolution {resolution!r}"
            )

        frames = []
        for effective, keys in groups.items():
            result = self._fetch_history(str(station_id), begin, finish, effective, keys)
            if not isinstance(result, pd.DataFrame):
                raise QueryValidationError("Provider returned a non-DataFrame history result")
            if not isinstance(result.index, pd.DatetimeIndex):
                raise QueryValidationError("Provider history index must be a DatetimeIndex")
            if result.index.tz is None:
                result.index = result.index.tz_localize(station.timezone)
            else:
                result.index = result.index.tz_convert(station.timezone)
            result.index.name = "timestamp"
            result = result.loc[(result.index >= begin) & (result.index < finish)]
            if result.index.has_duplicates:
                raise QueryValidationError("Provider returned conflicting duplicate timestamps")
            frames.append(result.reindex(columns=keys))

        combined = pd.concat(frames, axis=1).sort_index()
        if combined.empty:
            raise QueryValidationError("Provider returned no measurements")
        if combined.index.has_duplicates:
            raise QueryValidationError("Provider responses overlap at duplicate timestamps")
        return combined.reindex(columns=[key for keys in groups.values() for key in keys])

    @staticmethod
    def _effective_resolution(
        requested: Resolution, parameter: Parameter
    ) -> Resolution | None:
        """Resolve public resolution to one supported API interval for a parameter."""
        if requested != "native":
            return requested if requested in parameter.resolutions else None
        if "native" in parameter.resolutions:
            return "native"
        supported = [r for r in parameter.resolutions if r in _RESOLUTION_ORDER]
        if not supported:
            return None
        return min(supported, key=_RESOLUTION_ORDER.__getitem__)

    @staticmethod
    def _validate_alignment(
        start: pd.Timestamp, end: pd.Timestamp, resolution: Resolution
    ) -> None:
        midnight = datetime.min.time()
        aligned = {
            "native": True,
            "hour": all(
                value.minute == value.second == value.microsecond == value.nanosecond == 0
                for value in (start, end)
            ),
            "day": start.time() == end.time() == midnight,
            "month": start.day == end.day == 1 and start.time() == end.time() == midnight,
            "year": (
                start.month == end.month == start.day == end.day == 1
                and start.time() == end.time() == midnight
            ),
        }
        if not aligned[resolution]:
            raise QueryValidationError(f"Boundaries must align to {resolution} intervals")

    @abstractmethod
    def _fetch_history(self, station_id: str, start: pd.Timestamp, end: pd.Timestamp,
                       resolution: Resolution, parameters: list[str]) -> pd.DataFrame:
        """Fetch provider data after shared validation."""
