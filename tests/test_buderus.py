import pandas as pd

from home_energy_flow import BuderusClient


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        if url.endswith("/gateways"):
            return FakeResponse({"data": [{"gatewayId": "gw-1", "name": "Heat pump"}]})
        if url.endswith("/recordings/heatSources/emon"):
            return FakeResponse({
                "id": "/recordings/heatSources/emon",
                "references": [
                    {"id": f"/recordings/heatSources/emon/{domain}", "uri": "..."}
                    for domain in ("total", "ch", "dhw")
                ],
            })
        if any(url.endswith(f"/recordings/heatSources/emon/{domain}") for domain in ("total", "ch", "dhw")):
            domain = url.rsplit("/", 1)[-1]
            return FakeResponse({
                "id": f"/recordings/heatSources/emon/{domain}",
                "references": [
                    {"id": f"/recordings/heatSources/emon/{domain}/{metric}", "uri": "..."}
                    for metric in ("compressor", "eheater", "outputProduced", "numberOfStarts", "workingTime")
                ],
            })
        return FakeResponse({
            "values": [
                {
                    "sampleRate": "P1D",
                    "startTime": "2026-01-01T00:00:00+01:00",
                    "recording": [{"y": 8.5, "c": 1}, {"y": 0, "c": 0}],
                },
                {
                    "sampleRate": "PT1H",
                    "startTime": "2026-01-01T00:00:00+01:00",
                    "recording": [{"y": 100, "c": 1}],
                },
                {
                    "sampleRate": "P1D",
                    "startTime": "2026-01-03T00:00:00+01:00",
                    "recording": [{"y": 4, "c": 1}],
                },
            ]
        })


def test_buderus_gateway_history_and_blocks():
    session = FakeSession()
    client = BuderusClient("test-key", "https://bosch.test/api", session=session)
    assert session.headers["x-api-key"] == "test-key"
    assert client.stations()[0].id == "gw-1"
    supported = {p.id for p in client.parameters("gw-1")}
    assert supported == {
        "hp_compressor_energy",
        "hp_auxiliary_energy",
        "hp_thermal_energy",
        "hp_heating_energy",
        "hp_dhw_energy",
    }

    frame = client.history(
        "gw-1", "2026-01-01", "2026-01-04", "day", ["hp_thermal_energy"]
    )
    assert frame.index.name == "timestamp"
    assert frame.iloc[0, 0] == 8.5
    assert pd.isna(frame.iloc[1, 0])
    assert frame.iloc[2, 0] == 4
    assert session.calls[-1][1]["sampleRate"] == "P1D"
    assert session.calls[-1][1]["startDate"].startswith("2026-01-01")


def test_buderus_does_not_advertise_nonexistent_electricity_metrics():
    import pytest

    from home_energy_flow import UnsupportedParameterError

    session = FakeSession()
    client = BuderusClient("test-key", "https://bosch.test/api", session=session)
    client.stations()
    with pytest.raises(UnsupportedParameterError):
        client.history("gw-1", "2026-01-01", "2026-01-02", "day", ["hp_electrical_energy"])
    assert not any(url.endswith("/electricity") for url, _, _ in session.calls)


def test_buderus_client_instances_have_separate_sessions():
    first, second = FakeSession(), FakeSession()
    BuderusClient("one", "https://bosch.test", session=first)
    BuderusClient("two", "https://bosch.test", session=second)
    assert first.headers["x-api-key"] == "one"
    assert second.headers["x-api-key"] == "two"
