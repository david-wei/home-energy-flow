"""HomeEnergyFlow's interactive historical data explorer."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import (
    AppConfig,
    Location,
    StationRef,
    load_config,
    new_view_id,
    save_config,
    validate_config,
)
from app.data import (
    AUTO,
    HistoryCache,
    SeriesRef,
    choose_resolution,
    display_table,
    fetch_prepared,
    period_aggregates,
    preset_dates,
    query_bounds,
    weather_client,
)
from app.export import csv_bytes, xlsx_bytes
from app.plotting import make_figure
from app.presentation import aggregate_cards_html
from home_energy_flow import EnergyDataError, Parameter, QueryValidationError, Station, WeatherClient
from home_energy_flow.dev_credentials import buderus_from_env, deye_from_env, load_dev_env

st.set_page_config(page_title="HomeEnergyFlow", layout="wide")


def init_state() -> None:
    if "config" not in st.session_state:
        try:
            st.session_state.config = load_config()
            st.session_state.config_error = None
        except (OSError, TypeError, ValueError) as exc:
            st.session_state.config = AppConfig(None, ())
            st.session_state.config_error = type(exc).__name__
    st.session_state.setdefault("config_error", None)
    st.session_state.setdefault("active_view", st.session_state.config.default_view)
    st.session_state.setdefault("selections", {})
    st.session_state.setdefault("history_cache", HistoryCache())
    st.session_state.setdefault("clients", {})
    if not st.session_state.get("credentials_loaded"):
        try:
            secrets = dict(st.secrets)
        except StreamlitSecretNotFoundError:
            secrets = {}
        for key in ("DEYE_APP_ID", "DEYE_APP_SECRET", "DEYE_EMAIL", "DEYE_PASSWORD",
                    "DEYE_API_URL", "DEYE_TIMEZONE", "BOSCH_API_KEY", "BOSCH_API_URL",
                    "BOSCH_TIMEZONE"):
            if key not in os.environ and key in secrets:
                os.environ[key] = str(secrets[key])
        try:
            load_dev_env()
        except (OSError, ValueError):
            pass
        clients: dict[str, Any] = {}
        for provider, factory in (("deye", deye_from_env), ("buderus", buderus_from_env)):
            try:
                clients[provider] = factory()
            except (KeyError, ValueError):
                pass
        st.session_state.clients = clients
        st.session_state.credentials_loaded = True


def discover() -> tuple[dict[str, list[Station]], dict[str, list[Parameter]], list[str]]:
    if "discovery" in st.session_state:
        return st.session_state.discovery
    stations: dict[str, list[Station]] = {}
    parameters: dict[str, list[Parameter]] = {}
    errors = []
    for provider, client in st.session_state.clients.items():
        try:
            found = client.stations()
            stations[provider] = found
            for station in found:
                try:
                    parameters[f"{provider}:{station.id}"] = client.parameters(station.id)
                except EnergyDataError as exc:
                    errors.append(f"{provider} {station.name}: {type(exc).__name__}")
        except EnergyDataError as exc:
            errors.append(f"{provider}: {type(exc).__name__}")
    st.session_state.discovery = (stations, parameters, errors)
    return st.session_state.discovery


def settings_dialog(stations: dict[str, list[Station]]) -> None:
    @st.dialog("View settings", width="large")
    def dialog() -> None:
        cfg: AppConfig = st.session_state.config
        names = {"Create a view": None, **{v.name: v.id for v in cfg.views}}
        choice = st.selectbox("View to edit", list(names), key="settings_choice")
        current = next((v for v in cfg.views if v.id == names[choice]), None)
        form_key = current.id if current else "new"
        name = st.text_input("View name", value=current.name if current else "", key=f"settings_name_{form_key}")
        all_stations = [(s, p) for p, values in stations.items() for s in values]
        options = [f"{s.name} ({p}) · {s.id}" for s, p in all_stations]
        ref_for = {label: StationRef(s.provider, s.id) for label, (s, _) in zip(options, all_stations)}
        selected_defaults = [label for label, ref in ref_for.items()
                             if current and ref in current.stations]
        selected = st.multiselect("Energy stations", options, default=selected_defaults,
                                  help="Stations are discovered from configured providers.")
        st.subheader("Weather location")
        loc = current.location if current else Location("", 0.0, 0.0, "Europe/Berlin")
        city_key = f"loc_city_{form_key}"
        results_key = f"loc_results_{form_key}"
        searched_key = f"loc_searched_{form_key}"
        selection_key = f"loc_selection_{form_key}"
        city = st.text_input("City", value=loc.name, key=city_key,
                             help="Search for a city, then select the matching location.")
        if st.button("Search cities", key=f"loc_search_button_{form_key}"):
            st.session_state.pop(selection_key, None)
            try:
                matches = WeatherClient.search_cities(city)
                st.session_state[results_key] = matches
                st.session_state[searched_key] = city.strip()
            except (EnergyDataError, ValueError) as exc:
                st.session_state[results_key] = []
                st.session_state[searched_key] = city.strip()
                st.error(f"City search failed ({type(exc).__name__}).")
        matches = st.session_state.get(results_key, [])
        selected_location = None
        if city.strip() and st.session_state.get(searched_key) == city.strip() and matches:
            labels = {}
            for index, item in enumerate(matches, start=1):
                label = f"{item.name}{f', {item.admin1}' if item.admin1 else ''}"
                label += f", {item.country}" if item.country else ""
                if item.timezone:
                    label += f" · {item.timezone}"
                if label in labels:
                    label += f" (match {index})"
                labels[label] = item
            selected_label = st.selectbox(
                "Choose the matching city", list(labels), key=selection_key,
            )
            selected_location = labels[selected_label]
        elif city.strip() and st.session_state.get(searched_key) == city.strip():
            st.info("No matching cities found. Try a more specific city name.")
        timezone = selected_location.timezone if selected_location else loc.timezone
        if not all_stations:
            st.caption("No energy stations are currently available; configure credentials and reopen settings.")
        a, b, c = st.columns(3)
        if a.button("Save & open view", type="primary"):
            if selected_location:
                location = {"name": selected_location.name,
                            "latitude": selected_location.latitude,
                            "longitude": selected_location.longitude,
                            "timezone": selected_location.timezone or loc.timezone}
            elif current and city.strip() == loc.name:
                location = vars(loc)
            else:
                st.error("Search for the city and select the correct result before saving.")
                return
            view_id = current.id if current else new_view_id()
            raw = {"schema_version": 1,
                   "default_view": cfg.default_view or view_id,
                   "views": [{"id": v.id, "name": name.strip() if current and v.id == current.id else v.name,
                              "stations": [vars(r) for r in (tuple(ref_for[x] for x in selected) if current and v.id == current.id else v.stations)],
                              "location": (location
                                           if current and v.id == current.id else vars(v.location))}
                             for v in cfg.views]}
            if current is None:
                raw["views"].append({"id": view_id, "name": name.strip(),
                    "stations": [vars(ref_for[x]) for x in selected],
                    "location": location})
                raw["default_view"] = cfg.default_view or view_id
            try:
                new_config = validate_config(raw)
                save_config(new_config)
                st.session_state.config = new_config
                st.session_state.active_view = view_id
                st.rerun()
            except (OSError, TypeError, ValueError) as exc:
                st.error(f"Could not save view: {type(exc).__name__}")
        if b.button("Delete view", disabled=current is None):
            views = tuple(v for v in cfg.views if v.id != current.id)
            default = cfg.default_view if cfg.default_view != current.id else (views[0].id if views else None)
            updated = AppConfig(default, views)
            save_config(updated)
            st.session_state.config = updated
            if st.session_state.active_view == current.id:
                st.session_state.active_view = default
            st.rerun()
        if c.button("Cancel"):
            st.rerun()
    dialog()


def main() -> None:
    init_state()
    cfg: AppConfig = st.session_state.config
    stations, parameter_map, discovery_errors = discover()
    if st.session_state.config_error:
        st.error(f"View configuration could not be loaded ({st.session_state.config_error}). Open Settings to replace it.")
    if discovery_errors:
        st.warning("Some providers or stations are unavailable: " + ", ".join(discovery_errors))
    if not cfg.views:
        st.markdown("### HomeEnergyFlow")
        st.info("Create a view to begin exploring historical energy and weather data.")
        settings_dialog(stations)
        return
    available_views = {v.id: v for v in cfg.views}
    stored_view = st.session_state.get("active_view_picker")
    if stored_view not in cfg.views:
        stored_view = available_views.get(st.session_state.active_view)
    view = stored_view or available_views.get(cfg.default_view, cfg.views[0])
    st.session_state.active_view = view.id
    clients = dict(st.session_state.clients)
    location_key = (view.location.latitude, view.location.longitude, view.location.timezone, view.location.name)
    if st.session_state.get("weather_location_key") != location_key:
        previous_weather = st.session_state.get("weather_client")
        if previous_weather is not None:
            previous_weather.close()
        st.session_state.weather_client = weather_client(view.location)
        st.session_state.weather_location_key = location_key
    clients["weather"] = st.session_state.weather_client
    weather_station = clients["weather"].stations()[0]
    weather_parameters = clients["weather"].parameters("weather")

    station_lookup = {f"{s.provider}:{s.id}": s for values in stations.values() for s in values}
    station_lookup["weather:weather"] = weather_station
    allowed = {f"{ref.provider}:{ref.station_id}" for ref in view.stations} | {"weather:weather"}
    available_parameters: dict[str, list[Parameter]] = {k: v for k, v in parameter_map.items() if k in allowed}
    available_parameters["weather:weather"] = weather_parameters
    chosen: list[tuple[SeriesRef, Station, Parameter]] = []
    with st.sidebar:
        st.subheader("Data sources")
        view_selection = st.session_state.selections.setdefault(view.id, set())
        if st.button("Clear selection", key=f"clear_{view.id}"):
            view_selection.clear()
            for state_key in list(st.session_state):
                if state_key.startswith(f"parameter_{view.id}_"):
                    st.session_state[state_key] = False
            st.rerun()
        for station_key in sorted(allowed):
            station = station_lookup.get(station_key)
            if station is None:
                st.caption(f"Unavailable station: {station_key}")
                continue
            pars = available_parameters.get(station_key, [])
            with st.expander(f"{station.name} · {station.provider}", expanded=True):
                for param in pars:
                    key = f"{station_key}:{param.id}"
                    checked = st.checkbox(f"{param.name} ({param.unit})", key=f"parameter_{view.id}_{key}",
                                          value=key in view_selection, help=param.description)
                    if checked:
                        view_selection.add(key)
                    else:
                        view_selection.discard(key)
        for key in list(view_selection):
            station_key, parameter_id = key.rsplit(":", 1)
            station = station_lookup.get(station_key)
            param = next((p for p in available_parameters.get(station_key, []) if p.id == parameter_id), None)
            if station and param:
                chosen.append((SeriesRef(station.provider, station.id, param.id), station, param))

    timezone = view.location.timezone
    now = pd.Timestamp.now(tz=timezone).date()
    if "date_range" not in st.session_state:
        st.session_state.date_range = preset_dates("Last 7 days", now)
    chosen_dates = st.session_state.date_range
    auto_effective = None
    if isinstance(chosen_dates, (tuple, list)) and len(chosen_dates) == 2:
        try:
            auto_effective = choose_resolution(
                [(ref, param) for ref, _, param in chosen], AUTO,
                (chosen_dates[1] - chosen_dates[0]).days + 1, chosen_dates[0], chosen_dates[1],
            )
        except ValueError:
            pass
    auto_label = f"Auto ({auto_effective})" if auto_effective else "Auto"
    resolution_labels = {AUTO: auto_label, "native": "Native", "hour": "Hourly",
                         "day": "Daily", "week": "Weekly", "month": "Monthly",
                         "quarter": "Quarterly", "year": "Yearly"}
    st.session_state.setdefault("resolution_choice", AUTO)
    requested = st.session_state.resolution_choice
    resolution_widget_key = f"resolution_widget_{auto_effective or 'none'}"
    if st.session_state.get("active_resolution_widget_key") != resolution_widget_key:
        st.session_state[resolution_widget_key] = resolution_labels.get(requested, auto_label)
        st.session_state.active_resolution_widget_key = resolution_widget_key

    def remember_resolution() -> None:
        selected_label = st.session_state[resolution_widget_key]
        st.session_state.resolution_choice = (
            AUTO if selected_label.startswith("Auto") else
            {label: resolution for resolution, label in resolution_labels.items()}.get(selected_label, AUTO)
        )

    title_col, toolbar_col = st.columns([1, 5.2], vertical_alignment="center")
    title_col.markdown("### HomeEnergyFlow")
    with toolbar_col.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center", gap="small"):
        selected_view = st.selectbox("Active view", cfg.views, index=cfg.views.index(view),
                                     format_func=lambda item: item.name, key="active_view_picker",
                                     label_visibility="collapsed")
        st.date_input("Date range", key="date_range", format="YYYY-MM-DD",
                      label_visibility="collapsed", help="Select an inclusive local date range")
        selected_label = st.selectbox(
            "Resolution", list(resolution_labels.values()), key=resolution_widget_key,
            on_change=remember_resolution, label_visibility="collapsed",
            help="Choose a supported interval or let HomeEnergyFlow select one automatically",
        )
        settings_clicked = st.button(":material/settings:", help="Configure views",
                                     type="tertiary", key="open_settings")
        refresh = st.button(":material/refresh:", help="Refetch selected data",
                            type="tertiary", key="refresh_data")
    if settings_clicked:
        settings_dialog(stations)
    if selected_view.id != view.id:
        st.session_state.active_view = selected_view.id
        st.rerun()
    requested = AUTO if selected_label.startswith("Auto") else {
        label: resolution for resolution, label in resolution_labels.items()
    }[selected_label]
    chosen_dates = st.session_state.date_range
    if not isinstance(chosen_dates, (tuple, list)) or len(chosen_dates) != 2:
        st.info("Choose both dates to retrieve data.")
        return
    first, last = chosen_dates
    if first > last:
        st.error("Start date must be on or before end date.")
        return
    days = (last - first).days + 1
    try:
        effective = choose_resolution([(ref, param) for ref, _, param in chosen], requested, days,
                                      first, last)
    except ValueError as exc:
        if chosen:
            st.warning(str(exc))
        else:
            st.info("Select one or more parameters in the sidebar.")
        return
    if requested != AUTO:
        st.caption(f"Effective resolution: **{effective}**")
    try:
        start, end = query_bounds(first, last, timezone)
    except QueryValidationError:
        st.error("The selected local date range could not be interpreted.")
        return
    try:
        prepared = fetch_prepared(chosen, clients, start, end, effective,
                                  st.session_state.history_cache, refresh=refresh,
                                  location_key=location_key)
    except (EnergyDataError, KeyError, TypeError, ValueError) as exc:
        st.error(f"Could not prepare the selected data ({type(exc).__name__}).")
        return
    if prepared.failures:
        st.warning("Some series could not be retrieved: " + "; ".join(prepared.failures))
        st.caption("Failed series are also listed in the XLSX Metadata worksheet.")
    if prepared.frame.empty:
        st.info("No historical measurements are available for this selection.")
        return
    aggregates = period_aggregates(prepared.frame, prepared.metadata)
    if aggregates:
        st.html(aggregate_cards_html(aggregates))
    st.plotly_chart(make_figure(prepared.frame, prepared.metadata), width="stretch",
                    alt="Historical energy and weather measurements")
    table = display_table(prepared.frame, effective, timezone)
    left, right = st.columns(2)
    start_text, end_text = first.isoformat(), last.isoformat()
    left.download_button("Download CSV", csv_bytes(prepared.frame), "home-energy-flow.csv", "text/csv", width="stretch")
    right.download_button("Download XLSX", xlsx_bytes(prepared.frame, prepared.metadata,
                           timezone=timezone, start=start_text, end=end_text,
                           resolution=effective), "home-energy-flow.xlsx",
                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
    st.dataframe(table, width="stretch", height="content", hide_index=False,
                 alt="Historical measurements by timestamp and data source")


if __name__ == "__main__":
    main()
