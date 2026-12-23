"""Provider-neutral discovery, resolution choice and historical preparation."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from home_energy_flow import Parameter, Station, WeatherClient
from home_energy_flow.exceptions import EnergyDataError

RESOLUTIONS = ("native", "hour", "day", "week", "month", "quarter", "year")
AUTO = "Auto"


@dataclass(frozen=True)
class SeriesRef:
    provider: str
    station_id: str
    parameter_id: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.station_id}:{self.parameter_id}"


@dataclass
class Prepared:
    frame: pd.DataFrame
    metadata: list[dict[str, Any]]
    failures: list[str]
    resolution: str


def preset_dates(preset: str, today: date) -> tuple[date, date]:
    """Return inclusive local dates for a named period."""
    if preset == "Today":
        return today, today
    if preset == "Yesterday":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    if preset.startswith("Last ") and preset.endswith(" days"):
        days = int(preset.split()[1])
        return today - timedelta(days=days), today - timedelta(days=1)
    if preset == "This month":
        return today.replace(day=1), today
    if preset == "Last month":
        first = today.replace(day=1)
        last = first - timedelta(days=1)
        return last.replace(day=1), last
    if preset == "This year":
        return today.replace(month=1, day=1), today
    if preset == "Last year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    raise ValueError(f"Unknown period preset: {preset}")


def query_bounds(start_date: date, end_date: date, timezone: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Convert inclusive calendar dates to [start, exclusive end) local bounds."""
    zone = ZoneInfo(timezone)
    start = pd.Timestamp(datetime.combine(start_date, time.min), tz=zone)
    end = pd.Timestamp(datetime.combine(end_date + timedelta(days=1), time.min), tz=zone)
    return start, end


def preferred_resolution(days: int) -> str:
    if days <= 1:
        return "native"
    if days <= 14:
        return "hour"
    if days <= 365:
        return "day"
    return "month"


def choose_resolution(
    selected: list[tuple[SeriesRef, Parameter]], requested: str, days: int,
    start_date: date | None = None, end_date: date | None = None,
) -> str:
    if not selected:
        raise ValueError("Select at least one parameter")
    available = set(RESOLUTIONS)
    for _, parameter in selected:
        supported = set(parameter.resolutions)
        if "day" in supported or "hour" in supported:
            supported.add("week")
        month_aligned = (
            start_date is None or
            (start_date.day == 1 and end_date is not None and end_date.day == 1)
        )
        if "day" in supported or "hour" in supported or ("month" in supported and month_aligned):
            supported.add("quarter")
        available &= supported
    def aligned(candidate: str) -> bool:
        if candidate == "month":
            return start_date is None or (start_date.day == 1 and (end_date is None or end_date.day == _month_last(end_date)))
        if candidate == "year":
            return start_date is None or (start_date.month == start_date.day == 1 and end_date is not None
                                           and end_date.month == 12 and end_date.day == 31)
        return True
    if requested != AUTO:
        if requested not in available:
            raise ValueError(f"No common support for {requested} resolution across selected parameters")
        if not aligned(requested):
            raise ValueError(f"The selected dates are not aligned to {requested} intervals")
        return requested
    preferred = preferred_resolution(days)
    order = [preferred, "hour", "day", "week", "month", "quarter", "year", "native"]
    if preferred == "native":
        order = ["native", "hour", "day", "week", "month", "quarter", "year"]
    for candidate in dict.fromkeys(order):
        if candidate in available and aligned(candidate):
            return candidate
    raise ValueError("Selected parameters have no common supported resolution")


def _month_last(value: date) -> int:
    next_month = value.replace(day=28) + timedelta(days=4)
    return (next_month - timedelta(days=next_month.day)).day


def query_cache_key(ref: SeriesRef, start: str, end: str, resolution: str, location: tuple | None = None) -> tuple:
    return ref.provider, ref.station_id, ref.parameter_id, start, end, resolution, location


class HistoryCache:
    """Bounded per-session LRU cache; refresh bypasses existing entries."""
    def __init__(self, max_entries: int = 128):
        self.max_entries = max_entries
        self.values: OrderedDict[tuple, tuple[pd.Series, dict[str, Any]]] = OrderedDict()

    def get(self, key: tuple) -> tuple[pd.Series, dict[str, Any]] | None:
        if key not in self.values:
            return None
        self.values.move_to_end(key)
        return self.values[key]

    def put(self, key: tuple, value: tuple[pd.Series, dict[str, Any]]) -> None:
        self.values[key] = value
        self.values.move_to_end(key)
        while len(self.values) > self.max_entries: self.values.popitem(last=False)


def series_label(station: Station, parameter: Parameter) -> str:
    return f"{station.provider}:{station.id}\n{parameter.name} ({parameter.unit})"


def display_table(frame: pd.DataFrame, resolution: str, timezone: str) -> pd.DataFrame:
    """Format the view-only timestamp index without changing prepared data."""
    table = frame.copy()
    if isinstance(table.index, pd.DatetimeIndex):
        local_index = table.index.tz_convert(timezone) if table.index.tz is not None else table.index
        if resolution in ("native", "hour"):
            table.index = local_index.strftime("%Y-%m-%d %H:%M")
        else:
            table.index = local_index.strftime("%Y-%m-%d")
    table.index.name = "Timestamp"
    split_labels = [str(column).split("\n", 1) for column in table.columns]
    if any(len(parts) == 2 for parts in split_labels):
        table.columns = pd.MultiIndex.from_tuples(
            [(parts[0], parts[1] if len(parts) == 2 else "") for parts in split_labels],
            names=["Station", "Parameter"],
        )
    return table


def fetch_prepared(
    selected: list[tuple[SeriesRef, Station, Parameter]], clients: dict[str, Any],
    start: pd.Timestamp, end: pd.Timestamp, resolution: str, cache: HistoryCache,
    *, refresh: bool = False, location_key: tuple | None = None,
) -> Prepared:
    columns: dict[str, pd.Series] = {}
    metadata = []
    failures = []
    provider_order = {"weather": 0, "buderus": 1, "deye": 2}
    ordered_selection = sorted(
        selected,
        key=lambda item: (provider_order.get(item[0].provider, 3), item[0].provider,
                          item[0].station_id, item[0].parameter_id),
    )
    for ref, station, parameter in ordered_selection:
        key = query_cache_key(ref, start.isoformat(), end.isoformat(), resolution,
                              location_key if ref.provider == "weather" else None)
        cached = None if refresh else cache.get(key)
        try:
            if cached is None:
                client = clients[ref.provider]
                query_resolution = resolution
                if resolution == "week":
                    query_resolution = "day" if "day" in parameter.resolutions else "hour"
                elif resolution == "quarter":
                    month_aligned = start.day == 1 and end.day == 1
                    query_resolution = (
                        "month" if month_aligned and "month" in parameter.resolutions else "day"
                    )
                frame = (client.history(start, end, resolution=query_resolution)
                         if ref.provider == "weather" else
                         client.history(ref.station_id, start, end, resolution=query_resolution,
                                        parameters=[ref.parameter_id]))
                if ref.parameter_id not in frame.columns:
                    raise ValueError("provider omitted the requested parameter")
                series = frame[ref.parameter_id].copy()
                if series.index.tz is None:
                    raise ValueError("provider returned timezone-naive timestamps")
                if resolution in ("week", "quarter"):
                    series.index = series.index.tz_convert(start.tz)
                    if resolution == "week":
                        week_starts = series.index.normalize() - pd.to_timedelta(
                            series.index.weekday, unit="D"
                        )
                        grouped = series.groupby(week_starts)
                    else:
                        grouped = series.resample("QS-JAN", closed="left", label="left")
                    series = (grouped.sum(min_count=1) if parameter.aggregation == "sum"
                              else grouped.mean())
                meta = {"provider": ref.provider, "station_id": ref.station_id,
                        "station_name": station.name, "parameter_id": parameter.id,
                        "parameter_name": parameter.name, "description": parameter.description or "",
                        "unit": parameter.unit, "aggregation": parameter.aggregation,
                        "timezone": station.timezone}
                cached = (series, meta)
                cache.put(key, cached)
            series, meta = cached
            label = series_label(station, parameter)
            if label in columns:
                label += f" [{ref.provider}:{ref.station_id}:{ref.parameter_id}]"
            columns[label] = series.rename(label)
            metadata.append({**meta, "column": label})
        except (EnergyDataError, KeyError, TypeError, ValueError) as exc:
            failures.append(f"{station.name} · {parameter.name}: {type(exc).__name__}")
    metadata.extend({"column": "", "provider": "", "station_id": "", "station_name": "",
                     "parameter_id": "", "parameter_name": "Retrieval failure", "description": message,
                     "unit": "", "timezone": "", "status": "failed"} for message in failures)
    frame = pd.concat(columns.values(), axis=1).sort_index() if columns else pd.DataFrame()
    if not frame.empty:
        frame.index.name = "Timestamp"
    return Prepared(frame, metadata, failures, resolution)


def period_aggregates(frame: pd.DataFrame, metadata: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calculate selected-series totals or means over the displayed period."""
    result = []
    for item in metadata:
        column = item.get("column")
        if not column or column not in frame:
            continue
        values = pd.to_numeric(frame[column], errors="coerce")
        aggregation = item.get("aggregation", "mean")
        value = values.sum(min_count=1) if aggregation == "sum" else values.mean()
        result.append({**item, "aggregate_value": value})
    return result


def weather_client(location: Any) -> WeatherClient:
    client = WeatherClient(location.latitude, location.longitude, location.timezone)
    client.location_name = location.name
    return client
