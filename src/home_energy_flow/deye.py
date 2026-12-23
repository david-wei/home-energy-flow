"""Deye Cloud adapter backed by the deyecloud client."""

from typing import Any, Self

import pandas as pd

from .base import EnergyClient, Parameter, Resolution, Station
from .exceptions import (
    APIConnectionError,
    APIResponseError,
    AuthenticationError,
    RateLimitError,
    UnsupportedParameterError,
)

_ENERGY = {
    "pv_energy": ("generationValue", "PV generation", "kWh"),
    "grid_import_energy": ("purchaseValue", "Grid electricity imported", "kWh"),
    "grid_export_energy": ("gridValue", "Grid electricity exported", "kWh"),
    "battery_charge_energy": ("chargeValue", "Battery charging", "kWh"),
    "battery_discharge_energy": ("dischargeValue", "Battery discharging", "kWh"),
}
_DERIVED_ENERGY = {
    "grid_net_energy": (
        ("grid_import_energy", "grid_export_energy"),
        "Net grid energy import",
        "Grid import minus grid export.",
    ),
    "battery_net_energy": (
        ("battery_discharge_energy", "battery_charge_energy"),
        "Net battery energy discharge",
        "Battery discharge minus battery charge.",
    ),
    "load_energy": (
        ("pv_energy", "grid_net_energy", "battery_net_energy"),
        "Total electrical load",
        "PV generation plus net grid import plus net battery discharge.",
    ),
}
_POWER = {
    "pv_power": ("generationPower", "PV generation power", "W"),
    "load_power": ("consumptionPower", "Electrical load power", "W"),
    "battery_soc": ("batterySOC", "Battery state of charge", "%"),
}


class DeyeClient(EnergyClient):
    """Read Deye station history using the instance-scoped ``deyecloud`` client."""

    def __init__(self, app_id: str, app_secret: str, email: str, password: str,
                 base_url: str, timeout: float = 30,
                 timezone: str | None = None):
        if not base_url:
            raise ValueError("base_url must be provided explicitly")
        try:
            import deyecloud
        except ImportError as exc:
            raise APIResponseError("Install the 'deyecloud' runtime dependency") from exc
        self._client = deyecloud.DeyeCloud(
            app_id=app_id, app_secret=app_secret, email=email, password=password,
            base_url=base_url, timeout=timeout,
        )
        self._timezone = timezone
        self._station_cache: dict[str, Station] = {}

    @staticmethod
    def _value(obj: Any, *names: str, default: Any = None) -> Any:
        if isinstance(obj, dict):
            return next((obj[n] for n in names if obj.get(n) is not None), default)
        return next((getattr(obj, n) for n in names if getattr(obj, n, None) is not None), default)

    def stations(self) -> list[Station]:
        try:
            result = []
            for item in self._client.station.list():
                sid = str(self._value(item, "station_id", "id"))
                tz = self._value(item, "timezone") or self._timezone
                if not tz:
                    raise APIResponseError("Deye did not provide a station timezone; pass timezone explicitly")
                station = Station(sid, str(self._value(item, "station_name", "name", default=sid)),
                                  "deye", "solar", str(tz))
                result.append(station)
                self._station_cache[sid] = station
            return result
        except Exception as exc:
            raise self._convert_error(exc) from exc

    def parameters(self, station_id: str) -> list[Parameter]:
        if not self._station_cache:
            self.stations()
        if str(station_id) not in self._station_cache:
            raise APIResponseError(f"Unknown Deye station: {station_id}")
        direct = [Parameter(k, v[1], v[2], "sum", ("day", "month", "year")) for k, v in _ENERGY.items()]
        derived = [
            Parameter(key, definition[1], "kWh", "sum", ("day", "month", "year"), definition[2])
            for key, definition in _DERIVED_ENERGY.items()
        ]
        return direct + derived + [
            Parameter(k, v[1], v[2], "mean", ("native",)) for k, v in _POWER.items()
        ]

    def _fetch_history(self, station_id: str, start: pd.Timestamp, end: pd.Timestamp,
                       resolution: Resolution, parameters: list[str]) -> pd.DataFrame:
        if resolution in ("hour",):
            raise UnsupportedParameterError("Deye station history exposes frame/day/month/year; hourly aggregation is not advertised")
        if resolution == "native" and any(p not in _POWER for p in parameters):
            raise UnsupportedParameterError("Deye native station history currently supports power and state of charge only")
        if resolution != "native" and any(p not in _ENERGY and p not in _DERIVED_ENERGY for p in parameters):
            raise UnsupportedParameterError("Deye aggregate history supports energy parameters only")
        required = set()

        def add_dependencies(parameter: str) -> None:
            if parameter in _ENERGY:
                required.add(parameter)
            elif parameter in _DERIVED_ENERGY:
                for dependency in _DERIVED_ENERGY[parameter][0]:
                    add_dependencies(dependency)

        for parameter in parameters:
            if resolution == "native":
                required.add(parameter)
            else:
                add_dependencies(parameter)
        # Deye's history endpoint uses startAt/endAt (inclusive end). The
        # deyecloud wrapper still exposes start_date/end_date and serializes
        # those as obsolete startDate/endDate fields, so pass the current API
        # field names through its extra keyword arguments instead.
        last_day = (end - pd.Timedelta(nanoseconds=1)).date().isoformat()
        try:
            data = self._client.station.history(
                int(station_id),
                resolution if resolution != "native" else "frame",
                startAt=start.date().isoformat(),
                endAt=last_day,
            )
            rows = data if isinstance(data, list) else self._value(data, "stationDataItems", "data", default=[])
            if not isinstance(rows, list):
                raise APIResponseError("Unexpected Deye history response")
            output = []
            for row in rows:
                stamp = self._value(row, "timeStamp", "time", "timestamp", "date")
                if stamp is None:
                    # Summary records may carry calendar components instead
                    # of timeStamp (which is optional in the OpenAPI schema).
                    year = self._value(row, "year")
                    month = self._value(row, "month")
                    day = self._value(row, "day")
                    try:
                        if resolution == "day" and year is not None and month is not None and day is not None:
                            stamp = pd.Timestamp(year=int(year), month=int(month), day=int(day))
                        elif resolution == "month" and year is not None and month is not None:
                            stamp = pd.Timestamp(year=int(year), month=int(month), day=1)
                        elif resolution == "year" and year is not None:
                            stamp = pd.Timestamp(year=int(year), month=1, day=1)
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise APIResponseError("Malformed Deye history calendar fields") from exc
                if stamp is None:
                    continue
                try:
                    ts = pd.Timestamp(stamp)
                    if ts.tzinfo is None:
                        ts = ts.tz_localize(start.tz, ambiguous="raise", nonexistent="raise")
                    else:
                        ts = ts.tz_convert(start.tz)
                except (ValueError, TypeError):
                    continue
                values = {}
                for key in required:
                    field = (_POWER if resolution == "native" else _ENERGY)[key][0]
                    value = self._value(row, field)
                    if value is not None:
                        values[key] = float(value)
                output.append((ts, values))
            if not output:
                raise APIResponseError("Deye returned no measurements for the requested period")
            frame = pd.DataFrame(
                [values for _, values in output],
                index=pd.DatetimeIndex([timestamp for timestamp, _ in output]),
            )
            if resolution != "native":
                frame = frame.reindex(columns=list(_ENERGY))
                frame["grid_net_energy"] = frame["grid_import_energy"] - frame["grid_export_energy"]
                frame["battery_net_energy"] = (
                    frame["battery_discharge_energy"] - frame["battery_charge_energy"]
                )
                frame["load_energy"] = (
                    frame["pv_energy"] + frame["grid_net_energy"] + frame["battery_net_energy"]
                )
            return frame.reindex(columns=parameters)
        except Exception as exc:
            if isinstance(exc, (APIResponseError, UnsupportedParameterError)):
                raise
            raise self._convert_error(exc) from exc

    @staticmethod
    def _convert_error(exc: Exception) -> Exception:
        name = type(exc).__name__.lower()
        status = getattr(exc, "status", None)
        if isinstance(status, int):
            if status in (401, 403):
                return AuthenticationError("Deye authentication failed")
            if status == 429:
                return RateLimitError("Deye rate limit reached")
            return APIResponseError(f"Deye Cloud API returned HTTP {status}")
        if "auth" in name or "credential" in name or "token" in name:
            return AuthenticationError("Deye authentication failed")
        if "rate" in name or "429" in str(exc):
            return RateLimitError("Deye rate limit reached")
        if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
            return APIConnectionError("Could not connect to Deye Cloud")
        return APIResponseError(f"Deye request failed ({type(exc).__name__})")

    def close(self) -> None:
        """Release the underlying HTTP session when supported."""
        core = getattr(self._client, "_core", None)
        session = getattr(core, "session", None)
        if session is not None and hasattr(session, "close"):
            session.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
