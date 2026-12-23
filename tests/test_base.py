from datetime import datetime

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
        return pd.DataFrame({"energy": [1]}, index=pd.DatetimeIndex([start]))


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
            Parameter("frames", "Frames", "W", "mean", ("native",)),
        ]

    def _fetch_history(self, station_id, start, end, resolution, parameters):
        self.calls.append((resolution, parameters))
        return pd.DataFrame(
            {key: [1.0] for key in parameters},
            index=pd.DatetimeIndex([start]),
        )


def test_native_uses_finest_resolution_per_parameter_and_groups_calls():
    client = MixedResolutionDummy()
    frame = client.history("1", "2026-01-01", "2026-01-02", "native")
    assert client.calls == [("hour", ["fast"]), ("day", ["daily"]), ("native", ["frames"])]
    assert list(frame.columns) == ["fast", "daily", "frames"]


def test_default_selection_skips_parameters_without_requested_resolution():
    client = MixedResolutionDummy()
    frame = client.history("1", "2026-01-01", "2026-01-02", "day")
    assert client.calls == [("day", ["fast", "daily"])]
    assert list(frame.columns) == ["fast", "daily"]


def test_explicit_unsupported_resolution_raises():
    with pytest.raises(UnsupportedParameterError, match="does not support resolution"):
        MixedResolutionDummy().history("1", "2026-01-01", "2026-01-02", "month", ["fast"])
