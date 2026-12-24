from datetime import datetime
from typing import ClassVar

import pandas as pd
import pytest

from home_energy_flow import (
    EnergyClient,
    Parameter,
    QueryValidationError,
    Station,
    UnsupportedParameterError,
)
from home_energy_flow.base import normalize_time


def test_normalize_converts_aware_and_localizes_naive():
    assert normalize_time("2026-01-01T12:00:00+00:00", "Europe/Berlin").hour == 13
    assert normalize_time(datetime(2026, 1, 1), "Europe/Berlin").hour == 0


@pytest.mark.parametrize("value", ["2026-03-29T02:30:00", "2026-10-25T02:30:00"])
def test_dst_nonexistent_and_ambiguous_raise(value):
    with pytest.raises(QueryValidationError):
        normalize_time(value, "Europe/Berlin")


class Dummy(EnergyClient):
    def stations(self):
        return [Station("1", "test", "x", "other", "Europe/Berlin")]

    def parameters(self, station_id):
        return [Parameter("energy", "Energy", "kWh", "sum", ("day",))]

    def _fetch_history(self, station_id, start, end, resolution, parameters):
        index = pd.date_range(start, end - pd.Timedelta(days=1), freq="D")
        return pd.DataFrame({"energy": [1] * len(index)}, index=index)


def test_history_validates_and_standardizes():
    frame = Dummy().history("1", "2026-03-29", "2026-03-30", "day")
    assert frame.index.name == "timestamp"
    assert str(frame.index.tz) == "Europe/Berlin"
    assert frame.iloc[0, 0] == 1
    with pytest.raises(QueryValidationError):
        Dummy().history("1", "2026-01-02", "2026-01-01", "day")
    with pytest.raises(QueryValidationError):
        Dummy().history("1", "2026-01-01T01:00", "2026-01-02", "day")


class MixedResolutionDummy(EnergyClient):
    def __init__(self):
        self.calls = []

    def stations(self):
        return [Station("1", "test", "x", "other", "Europe/Berlin")]

    def parameters(self, station_id):
        return [
            Parameter("fast", "Fast", "kWh", "sum", ("hour", "day")),
            Parameter("daily", "Daily", "kWh", "sum", ("day", "month")),
            Parameter("frames", "Frames", "W", "mean", ("hour",)),
        ]

    def _fetch_history(self, station_id, start, end, resolution, parameters):
        self.calls.append((resolution, parameters))
        return pd.DataFrame(
            {key: [1.0] for key in parameters},
            index=pd.DatetimeIndex([start]),
        )


def test_hour_resolution_groups_only_hourly_parameters():
    client = MixedResolutionDummy()
    frame = client.history("1", "2026-01-01", "2026-01-02", "hour")
    assert client.calls == [("hour", ["fast"]), ("hour", ["frames"])]
    assert list(frame.columns) == ["fast", "frames"]


def test_default_selection_skips_parameters_without_requested_resolution():
    client = MixedResolutionDummy()
    frame = client.history("1", "2026-01-01", "2026-01-02", "day")
    assert client.calls == [("day", ["fast"]), ("day", ["daily"])]
    assert list(frame.columns) == ["fast", "daily"]


def test_explicit_unsupported_resolution_raises():
    with pytest.raises(UnsupportedParameterError, match="does not support resolution"):
        MixedResolutionDummy().history("1", "2026-01-01", "2026-01-02", "month", ["fast"])


def test_base_client_splits_ranges_into_adjacent_pages():
    class PagedDummy(Dummy):
        history_page_sizes: ClassVar[dict[str, int]] = {"day": 2}

        def __init__(self):
            self.windows = []

        def _fetch_history(self, station_id, start, end, resolution, parameters):
            self.windows.append((start, end))
            return pd.DataFrame({"energy": [1]}, index=pd.DatetimeIndex([start]))

    client = PagedDummy()
    result = client.history("1", "2026-01-01", "2026-01-06", "day", ["energy"])
    assert len(result) == 3
    assert client.windows[0][0] == pd.Timestamp("2026-01-01", tz="Europe/Berlin")
    assert client.windows[-1][1] == pd.Timestamp("2026-02-01", tz="Europe/Berlin")
    assert all((end - start).days <= 2 for start, end in client.windows)


class CacheDummy(EnergyClient):
    def __init__(self, *, cache_size_mb=64, all_parameters=False):
        super().__init__(cache_size_mb=cache_size_mb)
        self.history_cache_all_parameters = all_parameters
        self.calls = []

    def stations(self):
        return [Station("1", "test", "x", "other", "UTC")]

    def parameters(self, station_id):
        return [
            Parameter("first", "First", "kWh", "sum", ("day", "month")),
            Parameter("second", "Second", "kWh", "sum", ("day", "month")),
        ]

    def _fetch_history(self, station_id, start, end, resolution, parameters):
        self.calls.append((resolution, tuple(parameters), start, end))
        freq = "MS" if resolution == "month" else "D"
        index = pd.date_range(start, end, freq=freq, inclusive="left")
        columns = ["first", "second"] if self.history_cache_all_parameters else parameters
        values = {key: [float(i + 1) for i in range(len(index))] for key in columns}
        return pd.DataFrame(values, index=index)


def test_history_cache_reuses_canonical_chunks_for_overlapping_ranges_and_parameters():
    client = CacheDummy()
    first = client.history("1", "2026-01-15", "2026-02-15", "day", ["first"])
    first.iloc[0, 0] = 900
    assert len(client.calls) == 2

    repeated = client.history("1", "2026-01-15", "2026-02-15", "day", ["first"])
    assert len(client.calls) == 2
    assert repeated.iloc[0, 0] == 15

    overlap = client.history("1", "2026-02-01", "2026-03-15", "day", ["first"])
    assert len(overlap) == 42
    assert len(client.calls) == 3

    two_parameters = client.history(
        "1", "2026-02-01", "2026-03-15", "day", ["first", "second"]
    )
    assert list(two_parameters.columns) == ["first", "second"]
    assert len(client.calls) == 5
    assert client.cache_info()["hits"] >= 3


def test_history_refresh_and_resolution_isolation():
    client = CacheDummy()
    client.history("1", "2026-01-01", "2026-02-01", "day", ["first"])
    client.history("1", "2026-01-01", "2026-02-01", "day", ["first"])
    assert len(client.calls) == 1

    client.history("1", "2026-01-01", "2026-02-01", "month", ["first"])
    assert len(client.calls) == 2
    client.history("1", "2026-01-01", "2026-02-01", "day", ["first"], refresh=True)
    assert len(client.calls) == 3
    client.history("1", "2026-01-01", "2026-02-01", "month", ["first"])
    assert len(client.calls) == 3


def test_provider_that_returns_all_parameters_reuses_one_cached_response():
    client = CacheDummy(all_parameters=True)
    first = client.history("1", "2026-01-01", "2026-01-03", "day", ["first"])
    second = client.history("1", "2026-01-01", "2026-01-03", "day", ["second"])
    assert list(first.columns) == ["first"]
    assert list(second.columns) == ["second"]
    assert len(client.calls) == 1
