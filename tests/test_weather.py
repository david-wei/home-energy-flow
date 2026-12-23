import pandas as pd
import pytest

from home_energy_flow import QueryValidationError, UnsupportedParameterError, WeatherClient


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return FakeResponse(self.payload)

    def close(self):
        pass


class GeocodingSession(FakeSession):
    def __init__(self, results):
        super().__init__({"results": results})

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return FakeResponse(self.payload)


def test_weather_history_standardizes_units_and_exclusive_end():
    session = FakeSession({
        "daily": {
            "time": ["2026-01-01", "2026-01-02"],
            "temperature_2m_mean": [2.5, None],
            "sunshine_duration": [3600, 0],
        }
    })
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    frame = client.history("2026-01-01", "2026-01-03")
    assert list(frame.columns) == ["outdoor_temperature", "sunshine_hours"]
    assert frame.index.name == "timestamp"
    assert frame.loc[pd.Timestamp("2026-01-01", tz="Europe/Berlin"), "sunshine_hours"] == 1
    assert pd.isna(frame.loc[pd.Timestamp("2026-01-02", tz="Europe/Berlin"), "outdoor_temperature"])
    assert session.calls[0][1]["end_date"] == "2026-01-02"
    assert session.calls[0][1]["daily"] == "temperature_2m_mean,sunshine_duration"


def test_weather_history_uses_local_calendar_across_dst():
    session = FakeSession({
        "daily": {
            "time": ["2026-03-29", "2026-03-30"],
            "temperature_2m_mean": [8, 9],
            "sunshine_duration": [1800, 7200],
        }
    })
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    frame = client.history("2026-03-29", "2026-03-31")
    assert len(frame) == 2
    assert frame.index[1].hour == 0
    assert frame.index[1].utcoffset().total_seconds() == 7200
    assert list(frame["sunshine_hours"]) == [0.5, 2]


def test_weather_history_requires_local_midnight_boundaries():
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=FakeSession({}))
    with pytest.raises(QueryValidationError):
        client.history("2026-01-01T01:00", "2026-01-02")


def test_weather_history_supports_hour_and_native_resolutions_across_dst():
    utc_times = pd.date_range("2026-03-28T23:00:00Z", periods=23, freq="h")
    session = FakeSession({
        "hourly": {
            "time": [timestamp.strftime("%Y-%m-%dT%H:%M") for timestamp in utc_times],
            "temperature_2m": list(range(23)),
            "sunshine_duration": [1800] * 23,
        }
    })
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    frame = client.history("2026-03-29", "2026-03-30", resolution="native")
    assert len(frame) == 23
    assert frame.index[0] == pd.Timestamp("2026-03-29T00:00:00+01:00")
    assert frame.index[-1] == pd.Timestamp("2026-03-29T23:00:00+02:00")
    assert frame.iloc[0]["sunshine_hours"] == 0.5
    assert session.calls[0][1]["timezone"] == "UTC"
    assert session.calls[0][1]["hourly"] == "temperature_2m,sunshine_duration"


def test_weather_history_rejects_unsupported_monthly_resolution():
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=FakeSession({}))
    with pytest.raises(UnsupportedParameterError):
        client.history("2026-01-01", "2026-02-01", resolution="month")


def test_weather_client_resolves_city_with_country_filter():
    session = GeocodingSession([
        {
            "id": 2950159,
            "name": "Berlin",
            "latitude": 52.52,
            "longitude": 13.405,
            "timezone": "Europe/Berlin",
            "country_code": "DE",
            "admin1": "Land Berlin",
        }
    ])
    client = WeatherClient.from_city("Berlin", country_code="de", session=session)
    assert client.latitude == 52.52
    assert client.longitude == 13.405
    assert client.timezone == "Europe/Berlin"
    assert client.location_name == "Berlin"
    assert session.calls[0][1]["countryCode"] == "DE"


def test_search_cities_returns_selectable_options():
    session = GeocodingSession([
        {
            "id": 11,
            "name": "Springfield",
            "latitude": 1,
            "longitude": 2,
            "timezone": "America/Chicago",
            "country": "United States",
            "country_code": "US",
            "admin1": "Illinois",
        },
        {
            "id": 12,
            "name": "Springfield",
            "latitude": 3,
            "longitude": 4,
            "timezone": "Australia/Brisbane",
            "country": "Australia",
            "country_code": "AU",
            "admin1": "Queensland",
        },
    ])
    options = WeatherClient.search_cities("Springfield", session=session)
    assert [option.id for option in options] == [11, 12]
    chosen = WeatherClient.from_location(options[1], session=session)
    assert chosen.longitude == 4
    assert chosen.timezone == "Australia/Brisbane"
    assert chosen.country_code == "AU"
    assert len(session.calls) == 1


def test_weather_client_rejects_ambiguous_city():
    results = [
        {"id": 1, "name": "Springfield", "latitude": 1, "longitude": 2, "timezone": "UTC"},
        {"id": 2, "name": "Springfield", "latitude": 3, "longitude": 4, "timezone": "UTC"},
    ]
    with pytest.raises(QueryValidationError, match="ambiguous"):
        WeatherClient.from_city("Springfield", session=GeocodingSession(results))
