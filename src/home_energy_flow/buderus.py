"""Read-only adapter for the Bosch Home Comfort Open Web API."""

from collections.abc import Mapping
from typing import Any, Self
from urllib.parse import quote

import pandas as pd
import requests

from .base import EnergyClient, Parameter, Resolution, Station
from .exceptions import (
    APIConnectionError,
    APIResponseError,
    AuthenticationError,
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


class BuderusClient(EnergyClient):
    """Client for Bosch's API-key authenticated Open Web API.

    ``base_url`` is explicit because Bosch's API host is account/portal
    configuration and must not be guessed. The instance owns its requests
    session and should not be shared between threads.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        *,
        timezone: str = "Europe/Berlin",
        timeout: float = 30,
        session: requests.Session | None = None,
    ) -> None:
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

    def _get(self, path: str, **params: Any) -> Any:
        try:
            response = self._session.get(
                f"{self._base_url}{path}", params=params or None, timeout=self._timeout
            )
        except requests.RequestException as exc:
            raise APIConnectionError("Could not connect to Bosch Home Comfort API") from exc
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
        self._parameter_cache[station_id] = tuple(available)
        return list(available)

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
        # Bosch's recording API accepts station-local calendar dates/times.
        # Offset suffixes are not accepted reliably by its startDate/endDate
        # query parser, so serialize the already-normalized local wall time.
        start_local = start.tz_localize(None)
        end_local = end.tz_localize(None)
        start_date = (
            start_local.date().isoformat()
            if start_local == start_local.normalize()
            else start_local.isoformat(timespec="seconds")
        )
        end_date = (
            end_local.date().isoformat()
            if end_local == end_local.normalize()
            else end_local.isoformat(timespec="seconds")
        )
        series: dict[str, pd.Series] = {}
        for parameter in parameters:
            domain, metric, _ = _RECORDINGS[parameter]
            payload = self._get(
                f"/gateways/{sid}/recordings/heatSources/emon/{domain}/{metric}",
                sampleRate=rate,
                startDate=start_date,
                endDate=end_date,
            )
            series[parameter] = self._parse_recording(payload, rate, parameter, start.tz)
        if not series:
            return pd.DataFrame(index=pd.DatetimeIndex([], tz=start.tz))
        return pd.concat(series.values(), axis=1).sort_index()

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
