from types import SimpleNamespace

import pandas as pd

from home_energy_flow import APIResponseError, DeyeClient


class FakeStationAPI:
    def __init__(self):
        self.history_calls = []

    def list(self):
        return [SimpleNamespace(station_id=7, station_name="Home", timezone="Europe/Berlin")]

    def history(self, station_id, granularity, **kwargs):
        self.history_calls.append((station_id, granularity, kwargs))
        return [
            {"timeStamp": None, "year": 2026, "month": 1, "day": 1,
             "generationValue": 5.2, "purchaseValue": 1.1,
             "gridValue": 0.4, "chargeValue": 2.0, "dischargeValue": 0.3}
        ]


def test_deye_station_and_day_history(monkeypatch):
    import deyecloud

    fake_station = FakeStationAPI()
    monkeypatch.setattr(deyecloud, "DeyeCloud", lambda **kwargs: SimpleNamespace(station=fake_station))
    client = DeyeClient("id", "secret", "a@b.c", "pw", base_url="https://deye.test")
    stations = client.stations()
    assert stations[0].id == "7"
    data = client.history("7", "2026-01-01", "2026-01-02", "day", ["pv_energy"])
    assert data.loc[pd.Timestamp("2026-01-01", tz="Europe/Berlin"), "pv_energy"] == 5.2
    assert "pv_power" not in data
    station_id, granularity, query = fake_station.history_calls[0]
    assert (station_id, granularity) == (7, "day")
    assert query == {"startAt": "2026-01-01", "endAt": "2026-01-01"}
    assert "start_date" not in query and "end_date" not in query


def test_deye_calculates_net_and_load_energy(monkeypatch):
    import deyecloud

    fake_station = FakeStationAPI()
    monkeypatch.setattr(deyecloud, "DeyeCloud", lambda **kwargs: SimpleNamespace(station=fake_station))
    client = DeyeClient("id", "secret", "a@b.c", "pw", base_url="https://deye.test")
    station_id = client.stations()[0].id
    result = client.history(
        station_id,
        "2026-01-01",
        "2026-01-02",
        "day",
        ["grid_net_energy", "battery_net_energy", "load_energy"],
    )
    row = result.iloc[0]
    assert abs(row["grid_net_energy"] - 0.7) < 1e-12
    assert abs(row["battery_net_energy"] + 1.7) < 1e-12
    assert abs(row["load_energy"] - 4.2) < 1e-12
    assert {"grid_net_energy", "battery_net_energy", "load_energy"}.issubset(
        {parameter.id for parameter in client.parameters(station_id)}
    )


def test_deye_http_error_status_is_preserved_without_response_body():
    error = RuntimeError("provider response omitted")
    error.status = 500
    converted = DeyeClient._convert_error(error)
    assert isinstance(converted, APIResponseError)
    assert str(converted) == "Deye Cloud API returned HTTP 500"
