from typing import ClassVar

import pandas as pd
import pytest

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
        "hp_efficiency",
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
    # The library retrieves the whole canonical month before trimming the result.
    assert session.calls[-1][1]["endDate"] == "2026-01-31"


def test_buderus_does_not_advertise_nonexistent_electricity_metrics():
    import pytest

    from home_energy_flow import UnsupportedParameterError

    session = FakeSession()
    client = BuderusClient("test-key", "https://bosch.test/api", session=session)
    client.stations()
    with pytest.raises(UnsupportedParameterError):
        client.history("gw-1", "2026-01-01", "2026-01-02", "day", ["hp_electrical_energy"])
    assert not any(url.endswith("/electricity") for url, _, _ in session.calls)


def test_buderus_hourly_history_uses_date_only_bounds():
    session = FakeSession()
    client = BuderusClient("test-key", "https://bosch.test/api", session=session)
    client._fetch_history(
        "gw-1", pd.Timestamp("2026-01-01", tz="Europe/Berlin"),
        pd.Timestamp("2026-01-02", tz="Europe/Berlin"), "hour",
        ["hp_compressor_energy"],
    )
    request_params = session.calls[-1][1]
    assert request_params == {
        "sampleRate": "PT1H", "startDate": "2026-01-01", "endDate": "2026-01-01",
    }


def test_buderus_empty_hourly_response_returns_empty_typed_frame():
    class EmptyHourlySession(FakeSession):
        def get(self, url, params=None, timeout=None):
            if params and params.get("sampleRate") == "PT1H":
                self.calls.append((url, params, timeout))
                return FakeResponse({"values": []})
            return super().get(url, params, timeout)

    session = EmptyHourlySession()
    client = BuderusClient("test-key", "https://bosch.test/api", session=session)
    frame = client.history(
        "gw-1", "2026-11-01", "2026-11-03", "hour", ["hp_thermal_energy"]
    )
    assert frame.empty
    assert list(frame.columns) == ["hp_thermal_energy"]
    assert frame.index.name == "timestamp"
    assert str(frame.index.tz) == "Europe/Berlin"
    assert len(session.calls) >= 1


def test_buderus_derived_efficiency_reuses_cached_energy_resources():
    session = FakeSession()
    client = BuderusClient("test-key", "https://bosch.test/api", session=session)
    station_id = client.stations()[0].id
    parameters = {parameter.id: parameter for parameter in client.parameters(station_id)}
    assert parameters["hp_efficiency"].unit == "%"
    assert parameters["hp_efficiency"].aggregation == "mean"
    frame = client.history(
        station_id,
        "2026-01-01",
        "2026-01-02",
        "day",
        ["hp_efficiency"],
    )
    assert frame.columns.tolist() == ["hp_efficiency"]
    assert frame.iloc[0, 0] == 50
    history_calls = [call for call in session.calls if call[1] and "sampleRate" in call[1]]
    assert len(history_calls) == 3

    repeated = client.history(
        station_id,
        "2026-01-01",
        "2026-01-02",
        "day",
        ["hp_efficiency"],
    )
    assert repeated.iloc[0, 0] == 50
    assert len([call for call in session.calls if call[1] and "sampleRate" in call[1]]) == 3


def test_buderus_client_instances_have_separate_sessions():
    first, second = FakeSession(), FakeSession()
    BuderusClient("one", "https://bosch.test", session=first)
    BuderusClient("two", "https://bosch.test", session=second)
    assert first.headers["x-api-key"] == "one"
    assert second.headers["x-api-key"] == "two"


def test_bosch_http_failure_logs_safe_request_and_error_context(caplog):
    class ErrorResponse:
        status_code = 400
        headers: ClassVar[dict[str, str]] = {"x-request-id": "trace-123"}

        def raise_for_status(self):
            import requests

            raise requests.HTTPError("bad request")

        def json(self):
            return {
                "code": "INVALID_RANGE",
                "message": "bad range for gw-private, api_key=credential-private",
                "apiKey": "credential-private",
            }

    class ErrorSession(FakeSession):
        def get(self, url, params=None, timeout=None):
            return ErrorResponse()

    client = BuderusClient("credential-private", "https://bosch.test", session=ErrorSession())
    with (
        caplog.at_level("WARNING", logger="home_energy_flow.buderus"),
        pytest.raises(Exception, match="HTTP 400"),
    ):
        client._get(
            "/gateways/gw-private/recordings/heatSources/emon/total/compressor",
            sampleRate="P1M", startDate="2025-01-01", endDate="2025-12-31",
        )

    message = caplog.text
    assert "status=400" in message
    assert "/gateways/{gateway_id}/recordings/heatSources/emon/total/compressor" in message
    assert "INVALID_RANGE" in message
    assert "trace-123" in message
    assert "gw-private" not in message
    assert "credential-private" not in message
