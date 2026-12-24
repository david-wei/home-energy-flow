"""Read-only adapter for the Bosch Home Comfort Open Web API."""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Self
from urllib.parse import quote

import pandas as pd
import requests

from .base import DateTimeLike, EnergyClient, Parameter, Resolution, Station
from .exceptions import (
    APIConnectionError,
    APIResponseError,
    AuthenticationError,
    QueryValidationError,
    RateLimitError,
    UnsupportedParameterError,
)

# These names follow the Open Web API recording paths supplied for this adapter.
_RECORDINGS = {
    "hp_compressor_energy": ("total", "compressor", "Compressor electricity"),
    "hp_auxiliary_energy": ("total", "eheater", "Auxiliary heater electricity"),
    "hp_thermal_energy": ("total", "outputProduced", "Thermal energy produced"),
    "hp_heating_energy": ("ch", "outputProduced", "Thermal energy for space heating"),
    "hp_dhw_energy": ("dhw", "outputProduced", "Thermal energy for domestic hot water"),
}
_SAMPLE_RATES: dict[Resolution, str] = {"hour": "PT1H", "day": "P1D", "month": "P1M"}
_FREQUENCIES = {"PT1H": "h", "P1D": "D", "P1M": "MS"}
_LOG = logging.getLogger(__name__)
_DIAGNOSTIC_FIELDS = {"code", "error", "message", "detail", "title", "errors", "status"}
_SENSITIVE_FIELDS = {
    "authorization", "token", "api-key", "apikey", "password", "secret",
}
_EFFICIENCY_PARAMETER = "hp_efficiency"
_EFFICIENCY_INPUTS = (
    "hp_thermal_energy", "hp_compressor_energy", "hp_auxiliary_energy",
)


class BuderusClient(EnergyClient):
    """Client for Bosch's API-key authenticated Open Web API.

    ``base_url`` is explicit because Bosch's API host is account/portal
    configuration and must not be guessed. The instance owns its requests
    session and should not be shared between threads.
    """

    history_page_sizes: ClassVar[dict[str, int]] = {"hour": 744, "day": 366, "month": 24}

    def __init__(
        self,
        api_key: str,
        base_url: str,
        *,
        timezone: str = "Europe/Berlin",
        timeout: float = 30,
        session: requests.Session | None = None,
        cache_size_mb: float = 64,
    ) -> None:
        super().__init__(cache_size_mb=cache_size_mb)
        if not api_key:
            raise ValueError("api_key must not be empty")
        if not base_url:
            raise ValueError("base_url must not be empty")
        self._session = session or requests.Session()
        self._session.headers.update({"x-api-key": api_key})
        self._base_url = base_url.rstrip("/")
        self._timezone = timezone
        self._timeout = timeout
        self._station_cache: dict[str, Station] = {}
        self._parameter_cache: dict[str, tuple[Parameter, ...]] = {}

    def _cache_resource(self, parameter_id: str) -> object:
        domain, metric, _ = _RECORDINGS[parameter_id]
        return domain, metric

    def _get(self, path: str, **params: Any) -> Any:
        try:
            response = self._session.get(
                f"{self._base_url}{path}", params=params or None, timeout=self._timeout
            )
        except requests.RequestException as exc:
            raise APIConnectionError("Could not connect to Bosch Home Comfort API") from exc
        if response.status_code >= 400:
            self._log_http_failure(response, path, params)
        if response.status_code == 401:
            raise AuthenticationError("Bosch Home Comfort API authentication failed")
        if response.status_code == 429:
            raise RateLimitError("Bosch Home Comfort API rate limit reached")
        try:
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as exc:
            raise APIResponseError(
                f"Bosch Home Comfort API returned HTTP {response.status_code}"
            ) from exc
        except ValueError as exc:
            raise APIResponseError("Bosch Home Comfort API returned invalid JSON") from exc

    def _log_http_failure(
        self, response: requests.Response, path: str, params: Mapping[str, Any]
    ) -> None:
        """Log useful provider error context without credentials or gateway IDs."""
        route_parts = path.strip("/").split("/")
        if len(route_parts) > 1 and route_parts[0] == "gateways":
            route_parts[1] = "{gateway_id}"
        route = "/" + "/".join(route_parts)
        safe_params = {
            key: params[key]
            for key in ("sampleRate", "startDate", "endDate")
            if key in params
        }
        request_id = next(
            (value for key, value in response.headers.items()
             if key.casefold() in {"x-request-id", "request-id", "x-correlation-id"}),
            None,
        )
        details = self._provider_error_details(response, path)
        _LOG.warning(
            "Bosch API request failed: status=%s route=%s query=%s request_id=%s "
            "provider_error=%s",
            response.status_code,
            route,
            safe_params or {"parameter_names": sorted(params)},
            request_id,
            details,
        )

    @staticmethod
    def _provider_error_details(response: requests.Response, path: str) -> str | None:
        """Extract a bounded, allow-listed error summary from JSON responses."""
        try:
            payload = response.json()
        except (ValueError, requests.JSONDecodeError):
            return None
        if not isinstance(payload, Mapping):
            return None
        gateway_id = None
        parts = path.strip("/").split("/")
        if len(parts) > 1 and parts[0] == "gateways":
            gateway_id = parts[1]

        def filter_value(value: Any, depth: int = 0) -> Any:
            if depth > 3:
                return "…"
            if isinstance(value, Mapping):
                return {
                    str(key): filter_value(item, depth + 1)
                    for key, item in value.items()
                    if str(key).casefold() in _DIAGNOSTIC_FIELDS
                    and str(key).casefold() not in _SENSITIVE_FIELDS
                }
            if isinstance(value, list):
                return [filter_value(item, depth + 1) for item in value[:5]]
            if isinstance(value, str):
                safe = value[:300]
                if gateway_id:
                    safe = safe.replace(gateway_id, "{gateway_id}")
                safe = re.sub(
                    r"(?i)(api[-_ ]?key|token|password|secret)\s*[:=]\s*[^\s,;]+",
                    r"\1=[redacted]",
                    safe,
                )
                return safe
            if value is None or isinstance(value, (int, float, bool)):
                return value
            return type(value).__name__

        filtered = filter_value(payload)
        return json.dumps(filtered, ensure_ascii=True, separators=(",", ":"))[:800]

    @staticmethod
    def _data(payload: Any) -> list[Mapping[str, Any]]:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
            raise APIResponseError("Unexpected Bosch gateway response: expected a data list")
        if not all(isinstance(item, Mapping) for item in payload["data"]):
            raise APIResponseError("Unexpected Bosch gateway response: invalid gateway entry")
        return payload["data"]

    def stations(self) -> list[Station]:
        payload = self._get("/gateways")
        result = []
        for gateway in self._data(payload):
            gateway_id = gateway.get("gatewayId")
            if gateway_id is None:
                raise APIResponseError("Bosch gateway response omitted gatewayId")
            sid = str(gateway_id)
            station = Station(
                id=sid,
                name=str(gateway.get("name") or gateway.get("gatewayName") or sid),
                provider="buderus",
                type="heat_pump",
                timezone=str(gateway.get("timezone") or self._timezone),
                model=gateway.get("model"),
            )
            self._station_cache[sid] = station
            result.append(station)
        return result

    def parameters(self, station_id: str) -> list[Parameter]:
        station_id = str(station_id)
        if station_id not in self._station_cache:
            self.stations()
        if station_id not in self._station_cache:
            raise APIResponseError(f"Unknown Bosch gateway: {station_id}")
        if station_id in self._parameter_cache:
            return list(self._parameter_cache[station_id])

        sid = quote(station_id, safe="")
        root = self._get(f"/gateways/{sid}/recordings/heatSources/emon")
        domains = self._reference_names(root)
        domain_metrics: dict[str, set[str]] = {}
        for domain in ("total", "ch", "dhw"):
            if domain not in domains:
                continue
            payload = self._get(f"/gateways/{sid}/recordings/heatSources/emon/{domain}")
            domain_metrics[domain] = self._reference_names(payload)

        available = []
        for key, (domain, metric, name) in _RECORDINGS.items():
            if metric in domain_metrics.get(domain, set()):
                available.append(Parameter(key, name, "kWh", "sum", ("hour", "day", "month")))
        available_ids = {parameter.id for parameter in available}
        if set(_EFFICIENCY_INPUTS) <= available_ids:
            available.append(
                Parameter(
                    _EFFICIENCY_PARAMETER,
                    "Heat pump efficiency",
                    "%",
                    "mean",
                    ("hour", "day", "month"),
                    "Thermal energy divided by compressor plus auxiliary heater energy.",
                )
            )
        self._parameter_cache[station_id] = tuple(available)
        return list(available)

    def history(
        self,
        station_id: str,
        start: DateTimeLike,
        end: DateTimeLike,
        resolution: Resolution = "day",
        parameters: Sequence[str] | None = None,
        *,
        refresh: bool = False,
    ) -> pd.DataFrame:
        """Fetch Bosch history and derive efficiency from its cached energy inputs."""
        if parameters is not None:
            requested = list(parameters)
            if _EFFICIENCY_PARAMETER not in requested:
                return super().history(
                    station_id, start, end, resolution, requested, refresh=refresh
                )
        available = self.parameters(str(station_id))
        available_ids = {parameter.id for parameter in available}
        requested = [parameter.id for parameter in available] if parameters is None else requested
        if _EFFICIENCY_PARAMETER not in available_ids:
            if parameters is None:
                return super().history(
                    station_id, start, end, resolution, None, refresh=refresh
                )
            raise UnsupportedParameterError(
                "Bosch heat pump efficiency requires thermal, compressor, and auxiliary energy recordings"
            )
        if len(set(requested)) != len(requested):
            raise QueryValidationError("parameters must not contain duplicates")

        inputs = list(dict.fromkeys(
            [parameter for parameter in requested if parameter != _EFFICIENCY_PARAMETER]
            + list(_EFFICIENCY_INPUTS)
        ))
        frame = super().history(
            station_id, start, end, resolution, inputs, refresh=refresh
        )
        denominator = frame["hp_compressor_energy"] + frame["hp_auxiliary_energy"]
        frame[_EFFICIENCY_PARAMETER] = frame["hp_thermal_energy"].div(
            denominator.where(denominator != 0)
        ) * 100
        return frame.reindex(columns=requested)

    @staticmethod
    def _reference_names(payload: Any) -> set[str]:
        """Return final path components from a Bosch directory response."""
        if not isinstance(payload, Mapping) or not isinstance(payload.get("references"), list):
            raise APIResponseError("Unexpected Bosch recording directory response")
        names = set()
        for reference in payload["references"]:
            if not isinstance(reference, Mapping):
                raise APIResponseError("Unexpected Bosch recording directory reference")
            resource_id = reference.get("id")
            if not isinstance(resource_id, str) or not resource_id.strip("/"):
                raise APIResponseError("Bosch recording directory reference omitted id")
            names.add(resource_id.rstrip("/").rsplit("/", 1)[-1])
        return names

    def _fetch_history(
        self,
        station_id: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        resolution: Resolution,
        parameters: list[str],
    ) -> pd.DataFrame:
        if resolution not in _SAMPLE_RATES:
            raise UnsupportedParameterError("Buderus recordings support hour, day, and month resolutions")
        rate = _SAMPLE_RATES[resolution]
        sid = quote(station_id, safe="")
        # Bosch's recording API expects station-local calendar dates. Offset
        # suffixes and time-bearing bounds are rejected, including for hourly
        # records; the base client trims the full local-day response afterward.
        start_local = start.tz_localize(None)
        # The provider's endDate is inclusive while the library interface uses
        # [start, end); subtract one nanosecond to keep adjacent pages disjoint.
        end_local = (end - pd.Timedelta(nanoseconds=1)).tz_localize(None)
        start_date = start_local.date().isoformat()
        end_date = end_local.date().isoformat()
        series: dict[str, pd.Series] = {}
        raw_blocks = matching_blocks = raw_records = 0
        for parameter in parameters:
            domain, metric, _ = _RECORDINGS[parameter]
            payload = self._get(
                f"/gateways/{sid}/recordings/heatSources/emon/{domain}/{metric}",
                sampleRate=rate,
                startDate=start_date,
                endDate=end_date,
            )
            blocks = payload.get("values", []) if isinstance(payload, Mapping) else []
            if isinstance(blocks, list):
                raw_blocks += len(blocks)
                for block in blocks:
                    if isinstance(block, Mapping) and block.get("sampleRate") == rate:
                        matching_blocks += 1
                        records = block.get("recording")
                        if isinstance(records, list):
                            raw_records += len(records)
            series[parameter] = self._parse_recording(payload, rate, parameter, start.tz)
        if not series:
            return pd.DataFrame(index=pd.DatetimeIndex([], tz=start.tz))
        frame = pd.concat(series.values(), axis=1).sort_index()
        _LOG.debug(
            "Bosch history response: resolution=%s sample_rate=%s resources=%s "
            "start=%s end=%s blocks=%d matching_blocks=%d raw_records=%d "
            "parsed_rows=%d valid_values=%d first_timestamp=%s last_timestamp=%s",
            resolution,
            rate,
            [_RECORDINGS[parameter][1] for parameter in parameters],
            start_date,
            end_date,
            raw_blocks,
            matching_blocks,
            raw_records,
            len(frame),
            int(frame.notna().sum().sum()),
            frame.index.min().isoformat() if not frame.empty else None,
            frame.index.max().isoformat() if not frame.empty else None,
        )
        return frame

    @staticmethod
    def _parse_recording(
        payload: Any, requested_rate: str, name: str, timezone: Any
    ) -> pd.Series:
        if not isinstance(payload, Mapping) or not isinstance(payload.get("values"), list):
            raise APIResponseError("Unexpected Bosch recording response: expected values list")
        chunks = []
        for group in payload["values"]:
            if not isinstance(group, Mapping) or group.get("sampleRate") != requested_rate:
                continue
            records = group.get("recording")
            start_time = group.get("startTime")
            if not isinstance(records, list) or not start_time:
                raise APIResponseError("Unexpected Bosch recording block")
            try:
                index = pd.date_range(
                    start=pd.Timestamp(start_time).tz_convert(timezone),
                    periods=len(records),
                    freq=_FREQUENCIES[requested_rate],
                )
                values = [
                    float(record["y"]) if float(record.get("c", 0)) > 0 else float("nan")
                    for record in records
                ]
            except (KeyError, TypeError, ValueError) as exc:
                raise APIResponseError("Malformed Bosch recording values") from exc
            chunks.append(pd.Series(values, index=index, name=name))
        if not chunks:
            return pd.Series(dtype=float, name=name, index=pd.DatetimeIndex([], tz=timezone))
        result = pd.concat(chunks).sort_index()
        if result.index.has_duplicates:
            raise APIResponseError("Bosch response contains duplicate recording timestamps")
        return result

    def close(self) -> None:
        """Close this client's HTTP session."""
        self._session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
