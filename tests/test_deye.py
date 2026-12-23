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
    assert query == {"startAt": "2026-01-01", "endAt": "2026-01-30"}
    assert "start_date" not in query and "end_date" not in query
    assert len(fake_station.history_calls) == 2
    assert fake_station.history_calls[1][2] == {
        "startAt": "2026-01-31", "endAt": "2026-01-31"
    }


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


def test_deye_history_uses_adjacent_date_windows(monkeypatch):
    import deyecloud

    class PagedStation(FakeStationAPI):
        def history(self, station_id, granularity, **kwargs):
            self.history_calls.append((station_id, granularity, kwargs))
            if kwargs["startAt"] == "2026-01-01":
                return []
            dates = pd.date_range(kwargs["startAt"], kwargs["endAt"], freq="D")
            return [{"timeStamp": stamp.date().isoformat(), "generationValue": float(stamp.day)}
                    for stamp in dates]

    fake_station = PagedStation()
    monkeypatch.setattr(deyecloud, "DeyeCloud", lambda **kwargs: SimpleNamespace(station=fake_station))
    client = DeyeClient("id", "secret", "a@b.c", "pw", base_url="https://deye.test")
    client.stations()
    result = client.history("7", "2026-01-01", "2026-02-01", "day", ["pv_energy"])
    assert len(result) == 1
    assert [(call[2]["startAt"], call[2]["endAt"]) for call in fake_station.history_calls] == [
        ("2026-01-01", "2026-01-30"), ("2026-01-31", "2026-01-31")
    ]
    assert all("page" not in call[2] and "size" not in call[2] for call in fake_station.history_calls)


def test_deye_hourly_calls_frame_and_aggregates_five_minute_samples(monkeypatch):
    import deyecloud

    class FrameStation(FakeStationAPI):
        def history(self, station_id, granularity, **kwargs):
            self.history_calls.append((station_id, granularity, kwargs))
            assert granularity == "frame"
            return [
                {
                    "timeStamp": int(
                        (pd.Timestamp("2026-01-01T00:00:00+01:00")
                         + pd.Timedelta(minutes=minute)).timestamp()
                    ),
                    "generationPower": float(minute % 60),
                    "consumptionPower": float(minute % 60 + 10),
                    "batterySOC": 50.0,
                    "purchasePower": 20.0,
                    "gridPower": 5.0,
                    "chargePower": 10.0,
                    "dischargePower": 4.0,
                }
                for minute in range(0, 24 * 60 + 1, 5)
            ]

    fake_station = FrameStation()
    monkeypatch.setattr(deyecloud, "DeyeCloud", lambda **kwargs: SimpleNamespace(station=fake_station))
    client = DeyeClient("id", "secret", "a@b.c", "pw", base_url="https://deye.test")
    station_id = client.stations()[0].id
    result = client.history(
        station_id,
        "2026-01-01",
        "2026-01-02",
        "hour",
        [
            "battery_soc", "pv_energy", "grid_import_energy",
            "grid_export_energy", "battery_charge_energy", "battery_discharge_energy",
            "grid_net_energy", "battery_net_energy", "load_energy",
        ],
    )
    assert len(result) == 24
    assert result.iloc[0]["battery_soc"] == 50
    assert "pv_power" not in result.columns
    assert "load_power" not in result.columns
    assert result.iloc[0]["pv_energy"] == 0.0275
    assert abs(result.iloc[0]["grid_import_energy"] - 0.02) < 1e-12
    assert abs(result.iloc[0]["grid_export_energy"] - 0.005) < 1e-12
    assert abs(result.iloc[0]["battery_charge_energy"] - 0.01) < 1e-12
    assert abs(result.iloc[0]["battery_discharge_energy"] - 0.004) < 1e-12
    assert abs(result.iloc[0]["grid_net_energy"] - 0.015) < 1e-12
    assert abs(result.iloc[0]["battery_net_energy"] + 0.006) < 1e-12
    assert abs(result.iloc[0]["load_energy"] - 0.0365) < 1e-12
    assert fake_station.history_calls[0][1] == "frame"
    assert fake_station.history_calls[0][2] == {
        "startAt": "2026-01-01", "endAt": "2026-01-01",
    }
    assert client.cache_info()["entries"] == 1
    client.history(station_id, "2026-01-01", "2026-01-02", "hour", ["battery_soc"])
    assert len(fake_station.history_calls) == 1


def test_deye_hourly_energy_keeps_incomplete_sample_hours_missing(monkeypatch):
    import deyecloud

    class GappedFrameStation(FakeStationAPI):
        def history(self, station_id, granularity, **kwargs):
            self.history_calls.append((station_id, granularity, kwargs))
            rows = []
            for minute in range(0, 24 * 60 + 1, 5):
                if minute == 5:
                    continue
                timestamp = pd.Timestamp("2026-01-01T00:00:00+01:00") + pd.Timedelta(minutes=minute)
                rows.append({
                    "timeStamp": int(timestamp.timestamp()),
                    "generationPower": 100.0,
                })
            return rows

    fake_station = GappedFrameStation()
    monkeypatch.setattr(deyecloud, "DeyeCloud", lambda **kwargs: SimpleNamespace(station=fake_station))
    client = DeyeClient("id", "secret", "a@b.c", "pw", base_url="https://deye.test")
    station_id = client.stations()[0].id
    result = client.history(station_id, "2026-01-01", "2026-01-02", "hour", ["pv_energy"])
    assert abs(result.iloc[0]["pv_energy"] - (11 * 100 * 5 / 60 / 1000)) < 1e-12
    assert result.iloc[1]["pv_energy"] == 0.1


def test_deye_http_error_status_is_preserved_without_response_body():
    error = RuntimeError("provider response omitted")
    error.status = 500
    converted = DeyeClient._convert_error(error)
    assert isinstance(converted, APIResponseError)
    assert str(converted) == "Deye Cloud API returned HTTP 500"
