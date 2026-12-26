"""HomeEnergyFlow's interactive historical data explorer."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FAVICON_PATH = Path(__file__).resolve().parent / "assets" / "favicon.png"
with (ROOT / "pyproject.toml").open("rb") as project_file:
    APP_VERSION = tomllib.load(project_file)["project"]["version"]

from app.config import (
    AppConfig,
    Location,
    StationRef,
    new_view_id,
    validate_config,
)
from app.data import (
    AUTO,
    SeriesRef,
    choose_resolution,
    display_table,
    fetch_prepared,
    period_aggregates,
    preset_dates,
    query_bounds,
    weather_client,
)
from app.plotting import make_figure
from app.preferences import (
    browser_preferences_from_cookie,
    browser_preferences_snapshot,
    browser_preferences_writer,
    restore_browser_preferences,
)
from app.presentation import aggregate_cards_html
from app.storage import (
    Deployment,
    UserStore,
    user_key,
)
from home_energy_flow import (
    EnergyDataError,
    Parameter,
    QueryValidationError,
    Station,
    WeatherClient,
)
from home_energy_flow.config_file import ConfigurationConflict
from home_energy_flow.credentials import (
    Credentials,
    credentials_payload,
    provider_specs,
    validate_credentials,
)

st.set_page_config(
    page_title="HomeEnergyFlow",
    page_icon=str(FAVICON_PATH) if FAVICON_PATH.is_file() else None,
    layout="wide",
)


def init_state() -> None:
    deployment = Deployment.from_env()
    identity = None
    if deployment.auth_mode == "proxy":
        identities = st.context.headers.get_all(deployment.user_header)
        if len(identities) != 1:
            raise ValueError("Exactly one authenticated user header is required")
        identity = identities[0]
    key = user_key(deployment.auth_mode, identity)
    if st.session_state.get("user_key") != key:
        for client in st.session_state.get("clients", {}).values():
            client.close()
        old_weather = st.session_state.get("weather_client")
        if old_weather is not None:
            old_weather.close()
        st.session_state.clear()
        st.session_state.user_key = key
    st.session_state.user_name = identity if identity is not None else "local"
    store = UserStore(deployment.data_dir, key)
    st.session_state.store = store
    st.session_state.deployment = deployment
    for kind in ("views", "credentials"):
        resource = store.views if kind == "views" else store.credentials
        try:
            loaded, revision = store.read_views() if kind == "views" else store.credentials.load()
            st.session_state[f"{kind}_error"] = None
        except (OSError, TypeError, ValueError) as exc:
            loaded = AppConfig(None, ()) if kind == "views" else Credentials()
            revision = resource.revision()
            st.session_state[f"{kind}_error"] = type(exc).__name__
        if ("config" if kind == "views" else "credentials") not in st.session_state or st.session_state.get(f"{kind}_revision") != revision:
            if kind == "views" and "views_revision" in st.session_state:
                st.session_state.views_changed = True
            if kind == "credentials" and "credentials_revision" in st.session_state:
                st.session_state.credentials_changed = True
            previous = st.session_state.get("credentials") if kind == "credentials" else None
            st.session_state["config" if kind == "views" else "credentials"] = loaded
            st.session_state[f"{kind}_revision"] = revision
            if kind == "views":
                available = {view.id for view in loaded.views}
                if st.session_state.get("active_view") not in available:
                    st.session_state.active_view = loaded.default_view
                st.session_state.pop("active_view_picker", None)
            else:
                st.session_state.setdefault("clients", {})
                for provider in ("deye", "buderus"):
                    if previous is None or getattr(previous, provider) != getattr(loaded, provider):
                        old = st.session_state.clients.pop(provider, None)
                        if old is not None:
                            old.close()
                        st.session_state.pop(f"{provider}_error", None)
                        st.session_state.pop("discovery", None)
    st.session_state.setdefault("active_view", st.session_state.config.default_view)
    st.session_state.setdefault("selections", {})
    st.session_state.setdefault("clients", {})
    for provider in ("deye", "buderus"):
        if getattr(st.session_state.credentials, provider) is not None and provider not in st.session_state.clients:
            try:
                st.session_state.clients[provider] = st.session_state.credentials.client(
                    provider, cache_size_mb=deployment.cache_size_mb)
            except (ValueError, EnergyDataError) as exc:
                st.session_state[f"{provider}_error"] = type(exc).__name__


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


def source_settings() -> None:
    st.subheader("Data sources")
    credentials_changed = st.session_state.pop("credentials_changed", False)
    if credentials_changed:
        st.info("Data sources changed in another session. Review the current values before saving.")
    specs = {spec.key: spec for spec in provider_specs()}
    provider = st.selectbox("Provider", tuple(specs), format_func=lambda value: specs[value].label)
    spec = specs[provider]
    saved = getattr(st.session_state.credentials, provider)
    discovery = st.session_state.get("discovery")
    errors = discovery[2] if discovery else []
    provider_errors = [error for error in errors if error.startswith(f"{provider}:")]
    if not saved:
        status = "Not configured"
    elif st.session_state.get(f"{provider}_error") or provider_errors:
        status = "Configured · connection unavailable"
    elif discovery:
        status = f"Configured · {len(discovery[0].get(provider, []))} stations found"
    else:
        status = "Configured"
    st.caption(status)
    st.caption("Saved credentials are loaded. Secret fields are masked until you choose to show them.")
    fields = tuple(item.name for item in spec.fields)
    values = {}
    widget_prefix = (f"source_{provider}_{st.session_state.credentials_revision}_"
                     f"{st.session_state.get('source_dialog_epoch', 0)}")
    show_secrets = st.toggle("Show secrets", key=f"source_show_{widget_prefix}")
    for item in spec.fields:
        value = getattr(saved, item.name) if saved else item.default
        values[item.name] = st.text_input(
            item.label,
            value=value or "",
            type="password" if item.secret and not show_secrets else "default",
            key=f"{widget_prefix}_{item.name}",
        )
    test, save, remove = st.columns(3)
    test_clicked = test.button("Test connection", key=f"test_{provider}")
    save_clicked = save.button("Save source", type="primary", key=f"save_{provider}")
    remove_clicked = remove.button("Remove source", disabled=saved is None, key=f"remove_{provider}")
    if test_clicked or save_clicked or remove_clicked:
        if credentials_changed and (save_clicked or remove_clicked):
            st.error("Data sources changed in another session. Review and retry.")
            return
        try:
            if remove_clicked:
                replacement = None
            else:
                proposed = credentials_payload(st.session_state.credentials)
                proposed[provider] = values
                replacement = getattr(validate_credentials(proposed), provider)
            if test_clicked:
                client = validate_credentials(proposed).client(
                    provider, cache_size_mb=st.session_state.deployment.cache_size_mb)
                try:
                    client.stations()
                finally:
                    client.close()
                st.success("Connection succeeded.")
                return
            proposed = credentials_payload(st.session_state.credentials)
            proposed[provider] = vars(replacement) if replacement else None
            updated = validate_credentials(proposed)
            revision = st.session_state.store.credentials.save(updated, st.session_state.credentials_revision)
            st.session_state.credentials_revision = revision
            st.session_state.credentials = updated
            for field in fields:
                st.session_state.pop(f"{widget_prefix}_{field}", None)
            old = st.session_state.clients.pop(provider, None)
            if old is not None:
                old.close()
            st.session_state.pop(f"{provider}_error", None)
            st.session_state.pop("discovery", None)
            st.rerun()
        except ConfigurationConflict:
            st.error("Data sources changed in another session. Reopen settings and retry.")
        except (OSError, ValueError, TypeError, EnergyDataError) as exc:
            st.error(f"Could not {'test' if test_clicked else 'save'} source ({type(exc).__name__}). Check the fields and connection.")


def close_settings_dialog() -> None:
    st.session_state.pop("active_settings_dialog", None)


def source_dialog() -> None:
    @st.dialog("Data sources", width="large", on_dismiss=close_settings_dialog)
    def dialog() -> None:
        source_settings()
        back, close = st.columns(2)
        if back.button("Back to view settings"):
            st.session_state.active_settings_dialog = "views"
            st.rerun()
        if close.button("Close"):
            close_settings_dialog()
            st.rerun()

    dialog()


def settings_dialog(stations: dict[str, list[Station]]) -> None:
    @st.dialog("View settings", width="large", on_dismiss=close_settings_dialog)
    def dialog() -> None:
        if st.button("Manage data sources"):
            st.session_state.source_dialog_epoch = st.session_state.get("source_dialog_epoch", 0) + 1
            st.session_state.active_settings_dialog = "sources"
            st.rerun()
        st.subheader("Views")
        views_changed = st.session_state.pop("views_changed", False)
        if views_changed:
            st.info("Views changed in another session. Review the current values before saving.")
        cfg: AppConfig = st.session_state.config
        names = {"Create a view": None, **{v.name: v.id for v in cfg.views}}
        choice = st.selectbox("View to edit", list(names),
                              key=f"settings_choice_{st.session_state.views_revision}")
        current = next((v for v in cfg.views if v.id == names[choice]), None)
        form_key = f"{st.session_state.views_revision}_{current.id if current else 'new'}"
        name = st.text_input("View name", value=current.name if current else "", key=f"settings_name_{form_key}")
        all_stations = [(s, p) for p, values in stations.items() for s in values]
        options = [f"{s.name} ({p}) · {s.id}" for s, p in all_stations]
        ref_for = {label: StationRef(s.provider, s.id) for label, (s, _) in zip(options, all_stations)}
        selected_defaults = [label for label, ref in ref_for.items()
                             if current and ref in current.stations]
        selected = st.multiselect("Energy stations", options, default=selected_defaults,
                                  key=f"settings_stations_{form_key}",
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
        if not all_stations:
            st.caption("No energy stations are currently available; configure credentials and reopen settings.")
        a, b, c = st.columns(3)
        if a.button("Save view", type="primary"):
            if views_changed:
                st.error("Views changed in another session. Review and retry.")
                return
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
            selected_refs = tuple(ref_for[x] for x in selected)
            if current:
                selected_refs += tuple(ref for ref in current.stations if ref not in ref_for.values())
            raw = {"schema_version": 1,
                   "default_view": cfg.default_view,
                   "views": [{"id": v.id, "name": name.strip() if current and v.id == current.id else v.name,
                              "stations": [vars(r) for r in (selected_refs if current and v.id == current.id else v.stations)],
                              "location": (location
                                           if current and v.id == current.id else vars(v.location))}
                             for v in cfg.views]}
            if current is None:
                raw["views"].append({"id": view_id, "name": name.strip(),
                    "stations": [vars(ref_for[x]) for x in selected],
                    "location": location})
                raw["default_view"] = cfg.default_view
            try:
                new_config = validate_config(raw)
                revision = st.session_state.store.write_views(new_config, st.session_state.views_revision)
                st.session_state.config = new_config
                st.session_state.views_revision = revision
                close_settings_dialog()
                st.rerun()
            except ConfigurationConflict:
                st.error("Views changed in another session. Reopen settings and retry.")
            except (OSError, TypeError, ValueError) as exc:
                st.error(f"Could not save view: {type(exc).__name__}")
        if b.button("Delete view", disabled=current is None):
            if views_changed:
                st.error("Views changed in another session. Review and retry.")
                return
            views = tuple(v for v in cfg.views if v.id != current.id)
            default = cfg.default_view if cfg.default_view != current.id else (views[0].id if views else None)
            updated = AppConfig(default, views)
            try:
                st.session_state.views_revision = st.session_state.store.write_views(
                    updated, st.session_state.views_revision)
                st.session_state.config = updated
                if st.session_state.active_view == current.id:
                    st.session_state.active_view = default
                close_settings_dialog()
                st.rerun()
            except ConfigurationConflict:
                st.error("Views changed in another session. Reopen settings and retry.")
            except OSError as exc:
                st.error(f"Could not delete view: {type(exc).__name__}")
        if c.button("Cancel"):
            close_settings_dialog()
            st.rerun()
    dialog()


def open_settings_dialog(stations: dict[str, list[Station]], *, views_clicked: bool = False) -> None:
    if views_clicked:
        st.session_state.active_settings_dialog = "views"
    active = st.session_state.get("active_settings_dialog")
    if active == "sources":
        source_dialog()
    elif active == "views":
        settings_dialog(stations)


def main() -> None:
    try:
        init_state()
    except (ValueError, AttributeError) as exc:
        st.error(f"Application access or deployment configuration is invalid ({type(exc).__name__}).")
        st.stop()
    cfg: AppConfig = st.session_state.config
    if not st.session_state.get("browser_preferences_loaded"):
        stored_preferences = browser_preferences_from_cookie(st.session_state.user_key)
        if stored_preferences:
            restore_browser_preferences(stored_preferences, cfg)
        st.session_state.browser_preferences_loaded = True
        active_id = st.session_state.get("active_view")
        if active_id:
            restored_view = next((item for item in cfg.views if item.id == active_id), None)
            if restored_view:
                st.session_state.active_view_picker = restored_view
    stations, parameter_map, discovery_errors = discover()
    if st.session_state.views_error:
        st.error(f"View configuration could not be loaded ({st.session_state.views_error}).")
    if st.session_state.credentials_error:
        st.error(f"Data sources could not be loaded ({st.session_state.credentials_error}).")
    if discovery_errors:
        st.warning("Some providers or stations are unavailable: " + ", ".join(discovery_errors))
    with st.sidebar:
        st.subheader(f"Data sources ({st.session_state.user_name})")
    if not cfg.views:
        st.markdown("### HomeEnergyFlow")
        st.info("Create a view to begin exploring historical energy and weather data.")
        settings_clicked = st.button("Open settings", type="primary")
        open_settings_dialog(stations, views_clicked=settings_clicked)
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
        old_weather = st.session_state.get("weather_client")
        if old_weather is not None:
            old_weather.close()
        st.session_state.weather_client = weather_client(
            view.location, cache_size_mb=st.session_state.deployment.cache_size_mb)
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
        st.space("stretch")
        st.caption(f"HomeEnergyFlow v{APP_VERSION}")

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
    resolution_labels = {AUTO: auto_label, "hour": "Hourly",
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

    title_col, toolbar_col = st.columns([2, 4], vertical_alignment="center")
    with title_col:
        st.html(
            "<div style='height:40px;display:flex;align-items:center'>"
            "<span style='font-size:1.5rem;font-weight:600;line-height:1.2'>"
            "HomeEnergyFlow</span></div>"
        )
    with toolbar_col.container(horizontal=True, horizontal_alignment="right", vertical_alignment="center", gap="small"):
        selected_view = st.selectbox("Active view", cfg.views, index=cfg.views.index(view), width=160,
                                     format_func=lambda item: item.name, key="active_view_picker",
                                     label_visibility="collapsed")
        st.date_input("Date range", key="date_range", format="YYYY-MM-DD", width=280,
                      label_visibility="collapsed", help="Select an inclusive local date range")
        selected_label = st.selectbox(
            "Resolution", list(resolution_labels.values()), key=resolution_widget_key,
            width=140,
            on_change=remember_resolution, label_visibility="collapsed",
            help=(
                "Auto uses hourly through eight days, daily through seven months, weekly "
                "through twelve months, and monthly through ten years."
            ),
        )
        settings_clicked = st.button(":material/settings:", help="Configure data sources and views",
                                     type="tertiary", key="open_settings")
        refresh = st.button(":material/refresh:", help="Refetch selected data",
                            type="tertiary", key="refresh_data")
    open_settings_dialog(stations, views_clicked=settings_clicked)
    if selected_view.id != view.id:
        st.session_state.active_view = selected_view.id
        st.rerun()
    requested = AUTO if selected_label.startswith("Auto") else {
        label: resolution for resolution, label in resolution_labels.items()
    }[selected_label]
    st.session_state.resolution_choice = requested
    browser_preferences_writer(browser_preferences_snapshot(), st.session_state.user_key)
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
    try:
        start, end = query_bounds(first, last, timezone)
    except QueryValidationError:
        st.error("The selected local date range could not be interpreted.")
        return
    try:
        prepared = fetch_prepared(chosen, clients, start, end, effective, refresh=refresh)
    except (EnergyDataError, KeyError, TypeError, ValueError) as exc:
        st.error(f"Could not prepare the selected data ({type(exc).__name__}).")
        return
    if prepared.failures:
        st.warning("Some series could not be retrieved: " + "; ".join(prepared.failures))
    if prepared.frame.empty:
        st.info("No historical measurements are available for this selection.")
        return
    aggregates = period_aggregates(prepared.frame, prepared.metadata)
    if aggregates:
        st.html(aggregate_cards_html(aggregates))
    st.plotly_chart(make_figure(prepared.frame, prepared.metadata), width="stretch",
                    alt="Historical energy and weather measurements")
    table = display_table(prepared.frame, effective, timezone)
    st.dataframe(table, width="stretch", height="content", hide_index=False,
                 alt="Historical measurements by timestamp and data source")


if __name__ == "__main__":
    main()
