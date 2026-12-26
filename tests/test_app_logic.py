from datetime import date
from pathlib import Path
from typing import ClassVar

import pandas as pd
import pytest

from app.config import (
    AppConfig,
    Location,
    StationRef,
    View,
    load_config,
    save_config,
    validate_config,
)
from app.data import (
    SeriesRef,
    choose_resolution,
    display_table,
    fetch_prepared,
    period_aggregates,
    preset_dates,
    query_bounds,
)
from app.plotting import make_figure
from app.presentation import aggregate_cards_html
from home_energy_flow import Parameter, Station, WeatherClient


def test_config_validation_and_atomic_roundtrip(tmp_path):
    path = tmp_path / "views.json"
    config = AppConfig("v1", (View("v1", "House", (StationRef("deye", "1"),),
                                    Location("City", 48, 9, "Europe/Berlin")),))
    save_config(config, path)
    assert load_config(path) == config
    raw = {"schema_version": 1, "default_view": None, "views": [
        {"id": "x", "name": "x", "stations": [
            {"provider": "deye", "station_id": "1"}, {"provider": "deye", "station_id": "1"}],
            "location": {"name": "x", "latitude": 0, "longitude": 0, "timezone": "UTC"}}
    ]}
    with pytest.raises(ValueError, match="unique"):
        validate_config(raw)


def test_presets_inclusive_bounds_and_dst():
    assert preset_dates("Last 7 days", date(2026, 3, 10)) == (date(2026, 3, 3), date(2026, 3, 9))
    start, end = query_bounds(date(2026, 3, 28), date(2026, 3, 29), "Europe/Berlin")
    assert start.hour == end.hour == 0
    assert (end.tz_convert("UTC") - start.tz_convert("UTC")).total_seconds() == 47 * 3600


def test_auto_resolution_respects_common_support_and_alignment():
    ref = SeriesRef("buderus", "g1", "heat")
    param = Parameter("heat", "Heat", "kWh", "sum", ("hour", "day", "month"))
    assert choose_resolution([(ref, param)], "Auto", 7, date(2026, 2, 1), date(2026, 2, 7)) == "hour"
    assert choose_resolution([(ref, param)], "Auto", 89, date(2026, 2, 1), date(2026, 4, 30)) == "day"
    assert choose_resolution([(ref, param)], "month", 7,
                             date(2026, 2, 2), date(2026, 2, 8)) == "month"


def test_auto_resolution_uses_requested_duration_bands():
    ref = SeriesRef("deye", "1", "energy")
    param = Parameter("energy", "Energy", "kWh", "sum", ("hour", "day", "month", "year"))
    def choose(start, end):
        return choose_resolution([(ref, param)], "Auto", (end - start).days + 1, start, end)
    assert choose(date(2026, 1, 1), date(2026, 1, 8)) == "hour"
    assert choose(date(2026, 1, 1), date(2026, 1, 9)) == "day"
    assert choose(date(2026, 1, 1), date(2026, 3, 31)) == "day"
    assert choose(date(2026, 1, 1), date(2026, 7, 31)) == "day"
    assert choose(date(2026, 1, 1), date(2026, 8, 1)) == "week"
    assert choose(date(2026, 1, 1), date(2026, 12, 31)) == "week"
    assert choose(date(2026, 1, 1), date(2027, 1, 1)) == "month"
    assert choose(date(2016, 1, 1), date(2025, 12, 31)) == "month"
    assert choose(date(2016, 1, 1), date(2026, 1, 1)) == "year"


def test_auto_resolution_uses_hour_as_finest_public_resolution():
    ref = SeriesRef("deye", "1", "power")
    hourly = Parameter("power", "Power", "W", "mean", ("hour",))
    assert choose_resolution([(ref, hourly)], "Auto", 1) == "hour"


def test_quarter_is_available_for_monthly_only_parameters_on_month_bounds():
    ref = SeriesRef("buderus", "g1", "heat")
    monthly = Parameter("heat", "Heat", "kWh", "sum", ("month",))
    assert choose_resolution([(ref, monthly)], "quarter", 90,
                             date(2026, 1, 1), date(2026, 3, 31)) == "quarter"


def test_weekly_and_quarterly_resolution_choices():
    ref = SeriesRef("deye", "1", "energy")
    daily = Parameter("energy", "Energy", "kWh", "sum", ("day",))
    assert choose_resolution([(ref, daily)], "week", 30) == "week"
    assert choose_resolution([(ref, daily)], "quarter", 90) == "quarter"
    monthly_only = Parameter("energy", "Energy", "kWh", "sum", ("month",))
    with pytest.raises(ValueError, match="common support"):
        choose_resolution([(ref, monthly_only)], "quarter", 90,
                          date(2026, 1, 2), date(2026, 4, 1))


def test_weather_uses_common_metadata_catalogue():
    weather = WeatherClient(48, 9, "Europe/Berlin")
    assert weather.stations()[0].provider == "weather"
    assert {p.id for p in weather.parameters()} == {"outdoor_temperature", "sunshine_hours"}
    assert all(p.resolutions == ("hour", "day") for p in weather.parameters())


def test_prepared_data_retrieves_selected_parameter():
    class Client:
        calls = 0
        def history(self, station_id, start, end, resolution, parameters, refresh=False):
            self.calls += 1
            idx = pd.date_range(start, periods=2, freq="D")
            return pd.DataFrame({parameters[0]: [1.25, None]}, index=idx)
    client = Client()
    station = Station("1", "Meter", "deye", "solar", "UTC")
    param = Parameter("pv", "PV", "kWh", "sum", ("day",))
    ref = SeriesRef("deye", "1", "pv")
    begin, end = query_bounds(date(2026, 1, 1), date(2026, 1, 2), "UTC")
    result = fetch_prepared([(ref, station, param)], {"deye": client}, begin, end, "day")
    assert client.calls == 1
    assert result.frame.iloc[0, 0] == 1.25
    assert pd.isna(result.frame.iloc[1, 0])


@pytest.mark.parametrize(
    ("resolution", "end_date", "expected"),
    [
        ("week", date(2026, 1, 15), [4.0, 7.0, 4.0]),
        ("quarter", date(2026, 3, 31), [90.0]),
    ],
)
def test_weekly_and_quarterly_aggregate_daily_values(resolution, end_date, expected):
    class Client:
        resolutions_requested: ClassVar[list[str]] = []

        def history(self, station_id, start, end, resolution, parameters, refresh=False):
            self.resolutions_requested.append(resolution)
            index = pd.date_range(start, end - pd.Timedelta(days=1), freq="D")
            return pd.DataFrame({parameters[0]: [1.0] * len(index)}, index=index)

    client = Client()
    station = Station("1", "Meter", "deye", "solar", "UTC")
    parameter = Parameter("energy", "Energy", "kWh", "sum", ("day",))
    ref = SeriesRef("deye", "1", "energy")
    start, end = query_bounds(date(2026, 1, 1), end_date, "UTC")
    result = fetch_prepared([(ref, station, parameter)], {"deye": client}, start, end,
                            resolution)
    assert client.resolutions_requested == ["day"]
    assert result.frame.iloc[:, 0].tolist() == expected


def test_month_resolution_aggregates_daily_data_for_unaligned_range():
    class Client:
        def history(self, station_id, start, end, resolution, parameters, refresh=False):
            assert resolution == "day"
            index = pd.date_range(start, end - pd.Timedelta(days=1), freq="D")
            return pd.DataFrame({parameters[0]: [1.0] * len(index)}, index=index)

    station = Station("1", "Meter", "deye", "solar", "UTC")
    parameter = Parameter("energy", "Energy", "kWh", "sum", ("day",))
    ref = SeriesRef("deye", "1", "energy")
    start, end = query_bounds(date(2026, 1, 15), date(2026, 4, 10), "UTC")
    result = fetch_prepared([(ref, station, parameter)], {"deye": Client()}, start, end,
                            "month")
    assert result.frame.iloc[:, 0].tolist() == [17.0, 28.0, 31.0, 10.0]


def test_prepared_data_groups_columns_by_source():
    index = pd.date_range("2026-01-01", periods=1, tz="UTC")

    class Energy:
        def history(self, station_id, start, end, resolution, parameters, refresh=False):
            return pd.DataFrame({key: [1.0] for key in parameters}, index=index)

    class Weather:
        def history(self, start, end, resolution, refresh=False):
            return pd.DataFrame({"outdoor_temperature": [3.0], "sunshine_hours": [5.0]}, index=index)

    weather_station = Station("weather", "Weather", "weather", "other", "UTC")
    hp = Station("hp1", "Heat pump", "buderus", "heat_pump", "UTC")
    weather_temp = Parameter("outdoor_temperature", "Temperature", "°C", "mean", ("day",))
    weather_sun = Parameter("sunshine_hours", "Sunshine", "h", "sum", ("day",))
    hp_a = Parameter("a", "A", "kWh", "sum", ("day",))
    hp_b = Parameter("b", "B", "kWh", "sum", ("day",))
    selected = [
        (SeriesRef("buderus", "hp1", "b"), hp, hp_b),
        (SeriesRef("weather", "weather", "sunshine_hours"), weather_station, weather_sun),
        (SeriesRef("buderus", "hp1", "a"), hp, hp_a),
        (SeriesRef("weather", "weather", "outdoor_temperature"), weather_station, weather_temp),
    ]
    result = fetch_prepared(selected, {"buderus": Energy(), "weather": Weather()},
                            index[0], index[0] + pd.Timedelta(days=1), "day")
    assert [item["provider"] for item in result.metadata] == [
        "weather", "weather", "buderus", "buderus"
    ]
    table = display_table(result.frame, "day", "UTC")
    assert list(table.columns.get_level_values("Station")) == [
        "Weather · weather", "Weather · weather", "Heat pump · buderus", "Heat pump · buderus"
    ]


def test_period_aggregates_follow_parameter_semantics():
    frame = pd.DataFrame({"meter\nEnergy (kWh)": [2.5, None, 1.5],
                          "meter\nTemperature (°C)": [10.0, 20.0, None],
                          "meter\nEmpty (kWh)": [None, None, None]})
    metadata = [
        {"column": "meter\nEnergy (kWh)", "aggregation": "sum", "unit": "kWh"},
        {"column": "meter\nTemperature (°C)", "aggregation": "mean", "unit": "°C"},
        {"column": "meter\nEmpty (kWh)", "aggregation": "sum", "unit": "kWh"},
    ]
    result = period_aggregates(frame, metadata)
    assert result[0]["aggregate_value"] == 4.0
    assert result[1]["aggregate_value"] == 15.0
    assert pd.isna(result[2]["aggregate_value"])


def test_aggregate_cards_render_half_size_value_font_and_fit_content():
    rendered = aggregate_cards_html([{
        "parameter_name": "Load <daily>", "aggregate_value": 12.5, "unit": "kWh",
        "station_name": "Home", "provider": "deye", "station_id": "42",
        "aggregation": "sum",
    }])
    assert ".hef-aggregate-value{font-size:1.125rem" in rendered
    assert "min-height:3.75rem" in rendered
    assert "Load &lt;daily&gt;" in rendered
    assert "12.50 kWh" in rendered


def test_plot_uses_prepared_columns():
    index = pd.date_range("2026-01-01", periods=2, tz="UTC")
    label = "Meter · deye\nPV (kWh)"
    frame = pd.DataFrame({label: [1.23456789, None]}, index=index)
    metadata = [{"column": label, "unit": "kWh", "provider": "deye",
                 "station_id": "1", "station_name": "Meter", "parameter_id": "pv",
                 "parameter_name": "PV", "description": "", "timezone": "UTC"}]
    fig = make_figure(frame, metadata)
    assert len(fig.data) == 1
    assert not fig.layout.annotations
    assert "<br>" in fig.data[0].name


def test_table_timestamp_precision_follows_resolution():
    frame = pd.DataFrame({"Meter · deye\nPV (kWh)": [2]}, index=pd.date_range("2026-01-01 09:00", periods=1, tz="Europe/Berlin"))
    daily = display_table(frame, "day", "Europe/Berlin")
    hourly = display_table(frame, "hour", "Europe/Berlin")
    assert daily.index[0] == "2026-01-01"
    assert hourly.index[0] == "2026-01-01 09:00"
    assert isinstance(hourly.columns, pd.MultiIndex)
    assert hourly.columns[0] == ("Meter · deye", "PV (kWh)")


def test_browser_preferences_restore_view_fields_dates_and_resolution(monkeypatch):
    from types import SimpleNamespace
    from urllib.parse import quote

    from app import preferences

    config = AppConfig(None, (
        View("view-a", "First", (StationRef("deye", "1"),),
             Location("A", 1, 2, "UTC")),
        View("view-b", "Second", (StationRef("buderus", "hp"),),
             Location("B", 3, 4, "UTC")),
    ))
    state = {
        "active_view": "view-a",
        "date_range": (date(2026, 1, 1), date(2026, 1, 7)),
        "resolution_choice": "Auto",
        "selections": {},
    }
    monkeypatch.setattr(preferences, "st", SimpleNamespace(session_state=state))
    cookie = ('{"version":1,"view":"view-b","fields":["buderus:hp:thermal"],'
              '"start":"2026-03-01","end":"2026-03-31","resolution":"month"}')
    preferences.restore_browser_preferences(quote(cookie), config)

    assert state["active_view"] == "view-b"
    assert state["selections"]["view-b"] == {"buderus:hp:thermal"}
    assert state["date_range"] == (date(2026, 3, 1), date(2026, 3, 31))
    assert state["resolution_choice"] == "month"


def test_plot_has_per_subplot_legends_and_combined_weather_axes():
    index = pd.date_range("2026-01-01", periods=2, tz="UTC")
    columns = ["deye:1\nPV (kWh)", "deye:1\nPV power (W)",
               "weather:weather\nOutdoor temperature (°C)",
               "weather:weather\nSunshine duration (h)"]
    frame = pd.DataFrame([[1, 200, 3, 5], [2, 250, 4, 6]], index=index, columns=columns)
    metadata = [
        {"column": columns[0], "unit": "kWh", "provider": "deye"},
        {"column": columns[1], "unit": "W", "provider": "deye"},
        {"column": columns[2], "unit": "°C", "provider": "weather"},
        {"column": columns[3], "unit": "h", "provider": "weather"},
    ]
    fig = make_figure(frame, metadata)
    assert [trace.legend for trace in fig.data if trace.showlegend is not False] == [
        "legend", "legend2", "legend3", "legend3"
    ]
    assert fig.layout.yaxis3.title.text == "Temperature (°C)"
    assert fig.layout.yaxis4.title.text == "Sunshine (h)"
    assert fig.layout.yaxis4.tickformat == ".2~f"
    assert fig.layout.yaxis4.dtick == pytest.approx(0.2)
    assert fig.layout.yaxis4.showgrid is False
    assert fig.layout.yaxis4.overlaying == "y3"
    assert fig.layout.yaxis3.range == (3, 4)
    assert fig.layout.yaxis4.range == (5, 6)
    assert fig.layout.yaxis3.fixedrange is True
    assert fig.layout.yaxis4.fixedrange is True
    assert fig.data[-2].yaxis == "y4"
    assert fig.data[-2].fill == "tozeroy"
    assert fig.data[-2].line.shape == "hv"
    assert fig.data[-1].yaxis == "y3"
    assert fig.data[-1].mode == "lines"
    primary_intervals = ((fig.layout.yaxis3.range[1] - fig.layout.yaxis3.range[0])
                         / fig.layout.yaxis3.dtick)
    sunshine_intervals = ((fig.layout.yaxis4.range[1] - fig.layout.yaxis4.range[0])
                          / fig.layout.yaxis4.dtick)
    assert primary_intervals == sunshine_intervals == 5


def test_sunshine_only_uses_one_fixed_primary_axis():
    index = pd.date_range("2026-01-01", periods=3, tz="UTC")
    column = "weather:weather\nSunshine duration (h)"
    frame = pd.DataFrame({column: [4.8, 5.2, 5.9]}, index=index)
    metadata = [{"column": column, "unit": "h", "provider": "weather"}]
    fig = make_figure(frame, metadata)
    assert fig.layout.yaxis.title.text == "Sunshine (h)"
    assert fig.layout.yaxis.fixedrange is True
    assert "yaxis2" not in fig.layout.to_plotly_json()
    assert fig.data[-1].yaxis == "y"
    assert fig.data[-1].fill == "tozeroy"


def test_temperature_only_uses_one_fixed_primary_axis():
    index = pd.date_range("2026-01-01", periods=3, tz="UTC")
    column = "weather:weather\nOutdoor temperature (°C)"
    frame = pd.DataFrame({column: [3.0, 4.0, 3.5]}, index=index)
    metadata = [{"column": column, "unit": "°C", "provider": "weather"}]
    fig = make_figure(frame, metadata)
    assert fig.layout.yaxis.title.text == "Temperature (°C)"
    assert fig.layout.yaxis.fixedrange is True
    assert "yaxis2" not in fig.layout.to_plotly_json()


def test_percentage_series_share_one_subplot():
    index = pd.date_range("2026-01-01", periods=2, tz="UTC")
    labels = ["deye:1\nBattery state of charge (%)", "buderus:g1\nHeat pump efficiency (%)"]
    frame = pd.DataFrame({labels[0]: [45, 50], labels[1]: [300, 325]}, index=index)
    metadata = [
        {"column": labels[0], "unit": "%", "provider": "deye"},
        {"column": labels[1], "unit": "%", "provider": "buderus"},
    ]
    fig = make_figure(frame, metadata)
    assert len(fig.data) == 2
    assert {trace.yaxis for trace in fig.data} == {"y"}
    assert fig.layout.yaxis.title.text == "Percentage (%)"


def test_streamlit_without_secrets_or_provider_calls(monkeypatch, tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    from app.storage import UserStore

    monkeypatch.setenv("HEF_DATA_DIR", str(tmp_path))
    store = UserStore(tmp_path, "local")
    store.write_views(AppConfig(
        "v", (View("v", "Test", (), Location("Test", 0, 0, "UTC")),)
    ), "missing")

    app = AppTest.from_file(Path(__file__).resolve().parents[1] / "app" / "app.py", default_timeout=15)
    app.run()
    assert not app.exception
    assert any("HomeEnergyFlow" in item.value for item in app.html)
    assert any(item.value == "Data sources (local)" for item in app.subheader)
    assert any(item.value == "HomeEnergyFlow v0.3.0" for item in app.caption)


def test_empty_view_settings_reopen_and_saved_secret_visibility(monkeypatch, tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    import home_energy_flow.credentials as credential_module
    from app.storage import UserStore
    from home_energy_flow import Credentials, DeyeCredentials

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def stations(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(credential_module, "DeyeClient", FakeClient)
    monkeypatch.setenv("HEF_DATA_DIR", str(tmp_path))
    store = UserStore(tmp_path, "local")
    store.credentials.save(Credentials(deye=DeyeCredentials(
        "saved-id", "saved-secret", "mail@example.test", "saved-password",
        "https://example.test", "UTC",
    )), "missing")

    app = AppTest.from_file(Path(__file__).resolve().parents[1] / "app" / "app.py")
    app.run()
    assert any(item.value == "Data sources (local)" for item in app.subheader)
    next(button for button in app.button if button.label == "Open settings").click().run()
    assert any(button.label == "Manage data sources" for button in app.button)
    assert not app.get("toggle")
    next(button for button in app.button if button.label == "Cancel").click().run()
    assert any(button.label == "Open settings" for button in app.button)
    next(button for button in app.button if button.label == "Open settings").click().run()

    next(button for button in app.button if button.label == "Manage data sources").click().run()
    assert any(button.label == "Back to view settings" for button in app.button)
    secret = next(item for item in app.text_input if item.label == "App secret")
    assert secret.value == "saved-secret"
    masked_type = secret.proto.type
    toggle = next(item for item in app.get("toggle") if item.label == "Show secrets")
    assert toggle.value is False
    toggle.set_value(True).run()
    revealed = next(item for item in app.text_input if item.label == "App secret")
    assert revealed.value == "saved-secret"
    assert revealed.proto.type != masked_type

    next(button for button in app.button if button.label == "Close").click().run()
    assert any(button.label == "Open settings" for button in app.button)
    next(button for button in app.button if button.label == "Open settings").click().run()
    next(button for button in app.button if button.label == "Manage data sources").click().run()
    assert next(item for item in app.get("toggle") if item.label == "Show secrets").value is False
    next(item for item in app.text_input if item.label == "API URL").set_value(
        "https://updated.example.test").run()
    next(button for button in app.button if button.label == "Save source").click().run()
    updated, _ = store.credentials.load()
    assert updated.deye.app_secret == "saved-secret"
    assert updated.deye.base_url == "https://updated.example.test"
    next(button for button in app.button if button.label == "Back to view settings").click().run()
    assert any(button.label == "Manage data sources" for button in app.button)
    assert not app.exception


def test_proxy_user_name_appears_in_sidebar(monkeypatch, tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.runtime.context import StreamlitHeaders
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("HEF_AUTH_MODE", "proxy")
    monkeypatch.setenv("HEF_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(StreamlitHeaders, "get_all", lambda _headers, _name: ["alice@example.test"])

    app = AppTest.from_file(Path(__file__).resolve().parents[1] / "app" / "app.py")
    app.run()
    assert not app.exception
    assert any(item.value == "Data sources (alice@example.test)" for item in app.subheader)
