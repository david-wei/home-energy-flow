from typing import ClassVar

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


class RangeDailySession:
    def __init__(self, value_for_day):
        self.value_for_day = value_for_day
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        dates = pd.date_range(params["start_date"], params["end_date"], freq="D")
        values = [self.value_for_day(day) for day in dates]
        return FakeResponse({"daily": {
            "time": [day.date().isoformat() for day in dates],
            "temperature_2m_mean": [item[0] for item in values],
            "sunshine_duration": [item[1] for item in values],
        }})

    def close(self):
        pass


def test_weather_history_standardizes_units_and_exclusive_end():
    session = RangeDailySession(lambda day: (2.5, 3600) if day.day == 1 else (None, 0))
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    frame = client.history("2026-01-01", "2026-01-03")
    assert list(frame.columns) == ["outdoor_temperature", "sunshine_hours"]
    assert frame.index.name == "timestamp"
    assert frame.loc[pd.Timestamp("2026-01-01", tz="Europe/Berlin"), "sunshine_hours"] == 1
    assert pd.isna(frame.loc[pd.Timestamp("2026-01-02", tz="Europe/Berlin"), "outdoor_temperature"])
    assert session.calls[0][1]["end_date"] == "2026-01-31"
    assert session.calls[0][1]["daily"] == "temperature_2m_mean,sunshine_duration"


def test_weather_library_cache_reuses_chunks_refreshes_and_returns_copies():
    session = RangeDailySession(lambda day: (float(day.day), 3600))
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    first = client.history("2026-01-01", "2026-01-03")
    first.iloc[0, 0] = 999
    second = client.history("2026-01-01", "2026-01-03")
    assert len(session.calls) == 1
    assert second.iloc[0, 0] == 1
    assert client.cache_info()["hits"] == 1

    client.history("2026-01-01", "2026-01-03", refresh=True)
    assert len(session.calls) == 2
    client.clear_cache()
    assert client.cache_info()["entries"] == 0
    client.history("2026-01-01", "2026-01-03")
    assert len(session.calls) == 3


def test_truncated_weather_response_is_not_cached():
    class TruncatedSession(RangeDailySession):
        truncate = True

        def get(self, url, params=None, timeout=None):
            self.calls.append((url, params, timeout))
            if self.truncate:
                dates = pd.DatetimeIndex([params["start_date"]])
                return FakeResponse({"daily": {
                    "time": [dates[0].date().isoformat()],
                    "temperature_2m_mean": [5.0], "sunshine_duration": [3600.0],
                }})
            dates = pd.date_range(params["start_date"], params["end_date"], freq="D")
            return FakeResponse({"daily": {
                "time": [day.date().isoformat() for day in dates],
                "temperature_2m_mean": [5.0] * len(dates),
                "sunshine_duration": [3600.0] * len(dates),
            }})

    session = TruncatedSession(lambda day: (5.0, 3600.0))
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    with pytest.raises(Exception, match="does not cover"):
        client.history("2026-01-01", "2026-01-03")
    assert client.cache_info()["entries"] == 0
    session.truncate = False
    client.history("2026-01-01", "2026-01-03")
    assert len(session.calls) == 2


def test_weather_history_splits_long_ranges_into_adjacent_requests():
    class WindowSession:
        def __init__(self):
            self.calls = []

        def get(self, url, params=None, timeout=None):
            self.calls.append((url, params, timeout))
            dates = pd.date_range(params["start_date"], params["end_date"], freq="D")
            return FakeResponse({"daily": {
                "time": [day.date().isoformat() for day in dates],
                "temperature_2m_mean": [float(day.day) for day in dates],
                "sunshine_duration": [3600.0] * len(dates),
            }})

        def close(self):
            pass

    class SmallPageWeatherClient(WeatherClient):
        history_page_sizes: ClassVar[dict[str, int]] = {"day": 2}

    session = WindowSession()
    client = SmallPageWeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    frame = client.history("2026-01-01", "2026-01-06")
    assert len(frame) == 5
    assert len(session.calls) == 16
    assert session.calls[0][1]["start_date"] == "2026-01-01"
    assert session.calls[-1][1]["end_date"] == "2026-01-31"


def test_weather_archive_chunks_exclude_incomplete_current_day():
    now = pd.Timestamp("2026-12-24T12:00:00", tz="Europe/Berlin")
    begin = pd.Timestamp("2026-12-01", tz="Europe/Berlin")
    finish = pd.Timestamp("2027-01-01", tz="Europe/Berlin")
    daily = WeatherClient._available_history_chunks(begin, finish, "day", now)
    assert len(daily) == 1
    assert daily[0][2] == pd.Timestamp("2026-12-24", tz="Europe/Berlin")

    hourly = WeatherClient._available_history_chunks(begin, finish, "hour", now)
    assert len(hourly) == 23
    assert hourly[-1][2] == pd.Timestamp("2026-12-24", tz="Europe/Berlin")

    current_day = WeatherClient._available_history_chunks(
        pd.Timestamp("2026-12-24", tz="Europe/Berlin"),
        pd.Timestamp("2026-12-25", tz="Europe/Berlin"),
        "day",
        now,
    )
    assert current_day == []


def test_weather_history_uses_local_calendar_across_dst():
    values = {29: (8, 1800), 30: (9, 7200)}
    session = RangeDailySession(lambda day: values.get(day.day, (None, None)))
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


def test_weather_history_supports_hour_resolution_across_dst():
    # Open-Meteo returns full UTC calendar days, including hours outside the
    # requested Berlin-local day. The client must trim before coverage checks.
    utc_times = pd.date_range("2026-03-28T00:00:00Z", periods=48, freq="h")
    session = FakeSession({
        "hourly": {
            "time": [timestamp.strftime("%Y-%m-%dT%H:%M") for timestamp in utc_times],
            "temperature_2m": list(range(48)),
            "sunshine_duration": [1800] * 48,
        }
    })
    client = WeatherClient(52.5, 13.4, "Europe/Berlin", session=session)
    frame = client.history("2026-03-29", "2026-03-30", resolution="hour")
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
