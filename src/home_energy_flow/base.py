"""Shared models and query behavior."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, TypeAlias
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

from .cache import HistoryCache
from .exceptions import QueryValidationError, UnsupportedParameterError

DateTimeLike: TypeAlias = str | date | datetime | pd.Timestamp
Resolution: TypeAlias = Literal["hour", "day", "month", "year"]
StationType: TypeAlias = Literal[
    "solar", "heat_pump", "battery", "electricity_meter", "ev_charger",
    "heating_system", "other",
]
Aggregation: TypeAlias = Literal["sum", "mean"]
_LOG = logging.getLogger(__name__)


def history_windows(
    start: pd.Timestamp,
    end: pd.Timestamp,
    resolution: Resolution,
    page_sizes: Mapping[Resolution, int],
) -> Iterable[tuple[pd.Timestamp, pd.Timestamp]]:
    """Split an aligned history range into bounded, adjacent provider requests."""
    page_size = page_sizes.get(resolution)
    if page_size is None or page_size <= 0:
        yield start, end
        return
    offset = {
        "hour": lambda value: value + pd.Timedelta(hours=page_size),
        "day": lambda value: value + pd.DateOffset(days=page_size),
        "month": lambda value: value + pd.DateOffset(months=page_size),
        "year": lambda value: value + pd.DateOffset(years=page_size),
    }.get(resolution)
    if offset is None:
        yield start, end
        return
    cursor = start
    while cursor < end:
        boundary = min(offset(cursor), end)
        yield cursor, boundary
        cursor = boundary


def canonical_history_chunks(
    start: pd.Timestamp,
    end: pd.Timestamp,
    resolution: Resolution,
    now: pd.Timestamp,
) -> Iterable[tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp]]:
    """Yield canonical cache bounds and a safe request end for each chunk."""
    if resolution == "hour":
        cursor = start.normalize()
        advance = lambda value: value + pd.DateOffset(days=1)
    elif resolution == "day":
        cursor = pd.Timestamp(start.year, start.month, 1, tz=start.tz)
        advance = lambda value: value + pd.DateOffset(months=1)
    else:
        cursor = pd.Timestamp(start.year, 1, 1, tz=start.tz)
        advance = lambda value: value + pd.DateOffset(years=1)
    while cursor < end:
        next_cursor = advance(cursor)
        if cursor >= now:
            break
        request_end = next_cursor
        if cursor <= now < next_cursor:
            current_end = now.normalize() + pd.DateOffset(days=1)
            request_end = min(next_cursor, current_end)
        if request_end > cursor:
            yield cursor, next_cursor, request_end
        cursor = next_cursor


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

    history_page_sizes: Mapping[Resolution, int] = {}
    history_cache_all_parameters = False

    def __init__(self, *, cache_size_mb: float = 64) -> None:
        if cache_size_mb < 0:
            raise ValueError("cache_size_mb must be non-negative")
        self._history_cache = HistoryCache(int(cache_size_mb * 1024 * 1024))

    def _cache(self) -> HistoryCache:
        cache = getattr(self, "_history_cache", None)
        if cache is None:
            cache = HistoryCache()
            self._history_cache = cache
        return cache

    def cache_info(self) -> dict[str, int | float]:
        """Return approximate instance-local history cache statistics."""
        return self._cache().info()

    def clear_cache(self) -> None:
        """Remove all cached historical chunks for this client."""
        self._cache().clear()

    def _cache_resource(self, parameter_id: str) -> object:
        """Identify the provider resource needed for one standardized parameter."""
        return parameter_id

    @abstractmethod
    def stations(self) -> list[Station]:
        """Return installations accessible to this client."""

    @abstractmethod
    def parameters(self, station_id: str) -> list[Parameter]:
        """Return implemented parameters for an installation."""

    def history(
        self, station_id: str, start: DateTimeLike, end: DateTimeLike,
        resolution: Resolution = "day", parameters: Sequence[str] | None = None,
        *, refresh: bool = False,
    ) -> pd.DataFrame:
        """Fetch history as a local-time wide DataFrame."""
        station = next((s for s in self.stations() if s.id == str(station_id)), None)
        if station is None:
            raise QueryValidationError(f"Unknown station: {station_id}")
        begin, finish = normalize_time(start, station.timezone), normalize_time(end, station.timezone)
        if begin >= finish:
            raise QueryValidationError("start must precede end")
        if resolution not in ("hour", "day", "month", "year"):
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
        history_cache = self._cache()
        cache_hits = cache_misses = api_requests = 0
        refreshed_keys = set()
        refreshed_data = set()
        now = pd.Timestamp.now(tz=station.timezone)
        for effective, keys in groups.items():
            resource_frames: list[pd.DataFrame] = []
            chunks = list(canonical_history_chunks(begin, finish, effective, now))
            resource_groups = [None] if self.history_cache_all_parameters else list(keys)
            for parameter_id in resource_groups:
                resource_key = (
                    None if parameter_id is None else self._cache_resource(parameter_id)
                )
                chunk_frames = []
                for chunk_start, chunk_end, request_end in chunks:
                    cache_key = (
                        str(station_id), effective, chunk_start.isoformat(),
                        chunk_end.isoformat(), resource_key,
                    )
                    if refresh and cache_key not in refreshed_keys:
                        history_cache.remove(cache_key)
                        refreshed_keys.add(cache_key)
                    cached = (
                        history_cache.get(cache_key)
                        if not refresh or cache_key in refreshed_keys and cache_key in refreshed_data
                        else None
                    )
                    if cached is not None:
                        cache_hits += 1
                        if parameter_id is None:
                            chunk_frames.append(cached.reindex(columns=keys))
                        else:
                            chunk_frames.append(
                                cached.reindex(columns=[resource_key]).rename(
                                    columns={resource_key: parameter_id}
                                )
                            )
                        continue
                    cache_misses += 1
                    retrieve_keys = keys if parameter_id is None else [parameter_id]
                    pages = []
                    for page_start, page_end in history_windows(
                        chunk_start, request_end, effective, self.history_page_sizes
                    ):
                        result = self._fetch_history(
                            str(station_id), page_start, page_end, effective, retrieve_keys
                        )
                        api_requests += 1
                        if not isinstance(result, pd.DataFrame):
                            raise QueryValidationError("Provider returned a non-DataFrame history result")
                        if not isinstance(result.index, pd.DatetimeIndex):
                            raise QueryValidationError("Provider history index must be a DatetimeIndex")
                        if result.index.tz is None:
                            result.index = result.index.tz_localize(station.timezone)
                        else:
                            result.index = result.index.tz_convert(station.timezone)
                        result.index.name = "timestamp"
                        result = result.loc[(result.index >= page_start) & (result.index < page_end)]
                        if result.index.has_duplicates:
                            raise QueryValidationError("Provider returned conflicting duplicate timestamps")
                        pages.append(result)
                    combined_chunk = pd.concat(pages).sort_index() if pages else pd.DataFrame()
                    if combined_chunk.index.has_duplicates:
                        raise QueryValidationError("Provider pages overlap at duplicate timestamps")
                    stored = combined_chunk if parameter_id is None else combined_chunk.rename(
                        columns={parameter_id: resource_key}
                    )
                    history_cache.put(
                        cache_key, stored, effective, chunk_start, chunk_end
                    )
                    if refresh:
                        refreshed_data.add(cache_key)
                    chunk_frames.append(
                        combined_chunk.reindex(columns=keys if parameter_id is None else [parameter_id])
                    )
                if chunk_frames:
                    combined_resource = pd.concat(chunk_frames).sort_index()
                    if combined_resource.index.has_duplicates:
                        raise QueryValidationError("Cached chunks overlap at duplicate timestamps")
                    resource_frames.append(combined_resource)
            combined_page = pd.concat(resource_frames, axis=1).sort_index() if resource_frames else pd.DataFrame()
            if combined_page.index.has_duplicates:
                raise QueryValidationError("Cached resources overlap at duplicate timestamps")
            frames.append(combined_page)

        combined = pd.concat(frames, axis=1).sort_index()
        if combined.empty:
            output_keys = [key for keys in groups.values() for key in keys]
            result = pd.DataFrame(
                index=pd.DatetimeIndex([], tz=station.timezone, name="timestamp"),
                columns=output_keys,
                dtype=float,
            )
        elif combined.index.has_duplicates:
            raise QueryValidationError("Provider responses overlap at duplicate timestamps")
        else:
            result = combined.reindex(columns=[key for keys in groups.values() for key in keys])
            result = result.loc[(result.index >= begin) & (result.index < finish)]
        _LOG.debug(
            "History request: %s / %s / %s to %s; chunks=%d cache_hits=%d "
            "cache_misses=%d api_requests=%d rows=%d",
            station.provider, resolution, begin.isoformat(), finish.isoformat(),
            sum(1 for _ in canonical_history_chunks(begin, finish, resolution, now)),
            cache_hits, cache_misses, api_requests, len(result),
        )
        return result.copy(deep=True)

    @staticmethod
    def _effective_resolution(
        requested: Resolution, parameter: Parameter
    ) -> Resolution | None:
        """Return the requested package-level interval when the parameter supports it."""
        return requested if requested in parameter.resolutions else None

    @staticmethod
    def _validate_alignment(
        start: pd.Timestamp, end: pd.Timestamp, resolution: Resolution
    ) -> None:
        midnight = datetime.min.time()
        aligned = {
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
