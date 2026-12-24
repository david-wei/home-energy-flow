"""Historical daily weather queries using the Open-Meteo Archive API."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Self

import pandas as pd
import requests

from .base import (
    DateTimeLike,
    Parameter,
    Resolution,
    Station,
    canonical_history_chunks,
    history_windows,
    normalize_time,
)
from .cache import HistoryCache
from .exceptions import (
    APIConnectionError,
    APIResponseError,
    AuthenticationError,
    QueryValidationError,
    RateLimitError,
    UnsupportedParameterError,
)

_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class WeatherLocation:
    """A selectable location returned by Open-Meteo geocoding."""

    id: int
    name: str
    latitude: float
    longitude: float
    timezone: str | None
    country: str | None = None
    country_code: str | None = None
    admin1: str | None = None


class WeatherClient:
    """Query daily historical temperature and sunshine for one coordinate.

    Temperatures are daily means at 2 m, in degrees Celsius. Sunshine is the
    provider's WMO-style daily sunshine duration converted from seconds to
    hours. The provider returns reanalysis-based historical estimates.
    """

    history_page_sizes: ClassVar[dict[str, int]] = {"hour": 744, "day": 366}

    def __init__(
        self,
        latitude: float,
        longitude: float,
        timezone: str,
        *,
        timeout: float = 30,
        session: requests.Session | None = None,
        cache_size_mb: float = 64,
    ) -> None:
        if not -90 <= latitude <= 90:
            raise ValueError("latitude must be between -90 and 90")
        if not -180 <= longitude <= 180:
            raise ValueError("longitude must be between -180 and 180")
        if not timezone:
            raise ValueError("timezone must be an IANA timezone name")
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.timezone = timezone
        self._timeout = timeout
        self._session = session or requests.Session()
        if cache_size_mb < 0:
            raise ValueError("cache_size_mb must be non-negative")
        self._history_cache = HistoryCache(int(cache_size_mb * 1024 * 1024))
        self.location_name: str | None = None
        self.country_code: str | None = None
        self.admin1: str | None = None

    def stations(self) -> list[Station]:
        """Expose this configured location through the common station model."""
        name = self.location_name or f"Weather at {self.latitude:.4f}, {self.longitude:.4f}"
        return [Station("weather", name, "weather", "other", self.timezone,
                        description="Open-Meteo historical reanalysis")]

    def parameters(self, station_id: str = "weather") -> list[Parameter]:
        """Return the supported historical variables for this weather source."""
        if station_id != "weather":
            raise QueryValidationError(f"Unknown weather station: {station_id}")
        return [
            Parameter("outdoor_temperature", "Outdoor temperature", "°C", "mean",
                      ("hour", "day"), "2 m temperature; daily values are means."),
            Parameter("sunshine_hours", "Sunshine duration", "h", "sum",
                      ("hour", "day"), "Daily WMO-style sunshine duration; hourly values refer to preceding hour."),
        ]

    @classmethod
    def search_cities(
        cls,
        city: str,
        *,
        country_code: str | None = None,
        admin1: str | None = None,
        timeout: float = 30,
        session: requests.Session | None = None,
    ) -> list[WeatherLocation]:
        """Return exact city-name matches for the user to select from.

        Use the returned :class:`WeatherLocation` with ``from_location`` to
        construct an unambiguous weather client without another geocoding call.
        """
        city = city.strip()
        if not city:
            raise ValueError("city must not be empty")
        if country_code is not None and (
            len(country_code) != 2 or not country_code.isalpha()
        ):
            raise ValueError("country_code must be a two-letter ISO country code")
        owns_session = session is None
        http = session or requests.Session()
        params: dict[str, str | int] = {"name": city, "count": 100, "language": "en"}
        if country_code is not None:
            params["countryCode"] = country_code.upper()
        try:
            payload = cls._get_json(http, _GEOCODING_URL, params, timeout, "Open-Meteo geocoding")
        finally:
            if owns_session:
                http.close()
        results = payload.get("results", []) if isinstance(payload, Mapping) else []
        if not isinstance(results, list):
            raise APIResponseError("Unexpected Open-Meteo geocoding response")
        matches = []
        for item in results:
            if not isinstance(item, Mapping):
                raise APIResponseError("Unexpected Open-Meteo city result")
            if str(item.get("name", "")).casefold() != city.casefold():
                continue
            if country_code and str(item.get("country_code", "")).casefold() != country_code.casefold():
                continue
            if admin1 and str(item.get("admin1", "")).casefold() != admin1.casefold():
                continue
            try:
                matches.append(
                    WeatherLocation(
                        id=int(item["id"]),
                        name=str(item["name"]),
                        latitude=float(item["latitude"]),
                        longitude=float(item["longitude"]),
                        timezone=str(item["timezone"]) if item.get("timezone") else None,
                        country=str(item["country"]) if item.get("country") else None,
                        country_code=(str(item["country_code"]) if item.get("country_code") else None),
                        admin1=str(item["admin1"]) if item.get("admin1") else None,
                    )
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise APIResponseError("Open-Meteo city result omitted location metadata") from exc
        return matches

    @classmethod
    def from_city(
        cls,
        city: str,
        *,
        country_code: str | None = None,
        admin1: str | None = None,
        timezone: str | None = None,
        timeout: float = 30,
        session: requests.Session | None = None,
    ) -> Self:
        """Resolve a unique city match and create a weather client."""
        matches = cls.search_cities(
            city,
            country_code=country_code,
            admin1=admin1,
            timeout=timeout,
            session=session,
        )
        if not matches:
            raise QueryValidationError("No matching city was found")
        if len(matches) > 1:
            raise QueryValidationError(
                "City name is ambiguous; use search_cities() and pass a result to from_location()"
            )
        return cls.from_location(
            matches[0],
            timezone=timezone,
            timeout=timeout,
            session=session,
        )

    @classmethod
    def from_location(
        cls,
        location: WeatherLocation,
        *,
        timezone: str | None = None,
        timeout: float = 30,
        session: requests.Session | None = None,
    ) -> Self:
        """Create a client from a selected result returned by ``search_cities``."""
        resolved_timezone = timezone or location.timezone
        if not resolved_timezone:
            raise QueryValidationError("Selected city has no timezone; provide timezone explicitly")
        client = cls(
            location.latitude,
            location.longitude,
            resolved_timezone,
            timeout=timeout,
            session=session,
        )
        client.location_name = location.name
        client.country_code = location.country_code
        client.admin1 = location.admin1
        return client

    @staticmethod
    def _get_json(
        session: requests.Session,
        url: str,
        params: Mapping[str, str | int | float],
        timeout: float,
        service: str,
    ) -> Any:
        try:
            response = session.get(url, params=params, timeout=timeout)
        except requests.RequestException as exc:
            raise APIConnectionError(f"Could not connect to {service} API") from exc
        if response.status_code in (401, 403):
            raise AuthenticationError(f"{service} API rejected the request")
        if response.status_code == 429:
            raise RateLimitError(f"{service} API rate limit reached")
        try:
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as exc:
            raise APIResponseError(
                f"{service} API returned HTTP {response.status_code}"
            ) from exc
        except ValueError as exc:
            raise APIResponseError(f"{service} API returned invalid JSON") from exc

    def history(
        self,
        start: DateTimeLike,
        end: DateTimeLike,
        resolution: Resolution = "day",
        *,
        refresh: bool = False,
    ) -> pd.DataFrame:
        """Return cached, canonical history chunks trimmed to the requested range."""
        effective = resolution
        if effective not in ("hour", "day"):
            raise UnsupportedParameterError(
                f"Weather history supports hour and day resolutions; got {resolution!r}"
            )
        begin, finish = normalize_time(start, self.timezone), normalize_time(end, self.timezone)
        if begin >= finish:
            raise QueryValidationError("start must precede end")
        if effective == "day":
            if begin != begin.normalize() or finish != finish.normalize():
                raise QueryValidationError("Daily weather boundaries must align to local midnight")
        elif any(
            value.minute != 0 or value.second != 0 or value.microsecond != 0
            or value.nanosecond != 0 for value in (begin, finish)
        ):
            raise QueryValidationError("Hourly weather boundaries must align to full local hours")
        now = pd.Timestamp.now(tz=self.timezone)
        chunks = self._available_history_chunks(begin, finish, effective, now)
        pages = []
        hits = misses = api_requests = 0
        for chunk_start, chunk_end, request_end in chunks:
            key = (
                self.latitude, self.longitude, effective,
                chunk_start.isoformat(), chunk_end.isoformat(),
            )
            if refresh:
                self._history_cache.remove(key)
            cached = None if refresh else self._history_cache.get(key)
            if cached is not None:
                hits += 1
                pages.append(cached)
                continue
            misses += 1
            request_pages = [
                self._history_window(page_start, page_end, effective)
                for page_start, page_end in history_windows(
                    chunk_start, request_end, effective, self.history_page_sizes
                )
            ]
            api_requests += len(request_pages)
            cached = pd.concat(request_pages).sort_index()
            if cached.index.has_duplicates:
                raise QueryValidationError("Weather API pages overlap at duplicate timestamps")
            self._history_cache.put(key, cached, effective, chunk_start, chunk_end)
            pages.append(cached)
        frame = (
            pd.concat(pages).sort_index()
            if pages else pd.DataFrame(
                index=pd.DatetimeIndex([], tz=self.timezone, name="timestamp"),
                columns=["outdoor_temperature", "sunshine_hours"],
                dtype=float,
            )
        )
        if frame.index.has_duplicates:
            raise QueryValidationError("Weather API pages overlap at duplicate timestamps")
        frame = frame.loc[(frame.index >= begin) & (frame.index < finish)]
        _LOG.debug(
            "History request: weather / %s / %s to %s; chunks=%d cache_hits=%d "
            "cache_misses=%d api_requests=%d rows=%d",
            resolution, begin.isoformat(), finish.isoformat(), len(chunks),
            hits, misses, api_requests, len(frame),
        )
        return frame.copy(deep=True)

    @staticmethod
    def _available_history_chunks(
        begin: pd.Timestamp,
        finish: pd.Timestamp,
        resolution: Resolution,
        now: pd.Timestamp,
    ) -> list[tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp]]:
        """Keep Open-Meteo archive requests within completed local calendar days."""
        available_until = now.normalize()
        if begin >= available_until:
            return []
        chunks = []
        for chunk_start, chunk_end, request_end in canonical_history_chunks(
            begin, finish, resolution, now
        ):
            safe_end = min(request_end, available_until)
            if safe_end > chunk_start:
                chunks.append((chunk_start, chunk_end, safe_end))
        return chunks

    def cache_info(self) -> dict[str, int | float]:
        """Return approximate instance-local history cache statistics."""
        return self._history_cache.info()

    def clear_cache(self) -> None:
        """Remove all cached weather history chunks for this client."""
        self._history_cache.clear()

    def _history_window(
        self,
        start: DateTimeLike,
        end: DateTimeLike,
        resolution: Resolution = "day",
    ) -> pd.DataFrame:
        """Return historical weather for ``[start, end)`` at the requested resolution.

        ``day`` returns daily mean temperature and sunshine hours. ``hour``
        returns hourly temperature and preceding-hour sunshine hours. The
        output is indexed in local time.
        """
        if resolution in ("hour", "day"):
            effective = resolution
        else:
            raise UnsupportedParameterError(
                f"Weather history supports hour and day resolutions; got {resolution!r}"
            )
        begin, finish = normalize_time(start, self.timezone), normalize_time(end, self.timezone)
        if begin >= finish:
            raise QueryValidationError("start must precede end")
        if effective == "day":
            if begin != begin.normalize() or finish != finish.normalize():
                raise QueryValidationError("Daily weather boundaries must align to local midnight")
        elif any(
            value.minute != 0
            or value.second != 0
            or value.microsecond != 0
            or value.nanosecond != 0
            for value in (begin, finish)
        ):
            raise QueryValidationError("Hourly weather boundaries must align to full local hours")

        params: dict[str, str | float] = {
            "latitude": self.latitude,
            "longitude": self.longitude,
            "temperature_unit": "celsius",
        }
        if effective == "day":
            params.update(
                {
                    "start_date": begin.date().isoformat(),
                    "end_date": (finish - pd.Timedelta(nanoseconds=1)).date().isoformat(),
                    "daily": "temperature_2m_mean,sunshine_duration",
                    "timezone": self.timezone,
                }
            )
            block_name = "daily"
            time_key = "time"
            temperature_key = "temperature_2m_mean"
            expected = pd.date_range(begin, finish, freq="D", inclusive="left", name="timestamp")
        else:
            utc_begin = begin.tz_convert("UTC").normalize()
            utc_end = (finish - pd.Timedelta(nanoseconds=1)).tz_convert("UTC").normalize()
            params.update(
                {
                    "start_date": utc_begin.date().isoformat(),
                    "end_date": utc_end.date().isoformat(),
                    "hourly": "temperature_2m,sunshine_duration",
                    "timezone": "UTC",
                }
            )
            block_name = "hourly"
            time_key = "time"
            temperature_key = "temperature_2m"
            expected = pd.date_range(begin, finish, freq="h", inclusive="left", name="timestamp")
        payload = self._get_json(
            self._session, _ARCHIVE_URL, params, self._timeout, "Open-Meteo archive"
        )

        data = payload.get(block_name) if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise APIResponseError(f"Unexpected Open-Meteo response: missing {block_name} data")
        dates = data.get(time_key)
        temperatures = data.get(temperature_key)
        sunshine_seconds = data.get("sunshine_duration")
        if not all(isinstance(values, list) for values in (dates, temperatures, sunshine_seconds)):
            raise APIResponseError("Unexpected Open-Meteo response: missing daily variables")
        if not (len(dates) == len(temperatures) == len(sunshine_seconds)):
            raise APIResponseError("Open-Meteo daily variables have inconsistent lengths")

        try:
            parsed_dates = pd.to_datetime(dates, utc=effective == "hour")
            index = pd.DatetimeIndex(parsed_dates)
            if effective == "hour":
                index = index.tz_convert(self.timezone)
            else:
                index = index.tz_localize(self.timezone)
            frame = pd.DataFrame(
                {
                    "outdoor_temperature": pd.to_numeric(temperatures, errors="raise"),
                    "sunshine_hours": pd.to_numeric(sunshine_seconds, errors="raise") / 3600,
                },
                index=index,
            )
            frame = frame.loc[(frame.index >= begin) & (frame.index < finish)].sort_index()
            returned_times = frame.index.tz_convert("UTC").asi8.tolist()
            expected_times = expected.tz_convert("UTC").asi8.tolist()
            if returned_times != expected_times:
                raise APIResponseError(
                    f"Open-Meteo {block_name} response does not cover the requested interval"
                )
        except (TypeError, ValueError) as exc:
            raise APIResponseError(f"Malformed Open-Meteo {block_name} data") from exc
        frame.index.name = "timestamp"
        frame = frame.loc[(frame.index >= begin) & (frame.index < finish)]
        if frame.index.has_duplicates:
            raise APIResponseError(f"Open-Meteo returned duplicate {block_name} timestamps")
        return frame.reindex(expected)

    def close(self) -> None:
        """Close this client's HTTP session."""
        self._session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
