"""Per-browser persistence for non-sensitive dashboard selections."""

from __future__ import annotations

import json
from datetime import date
from typing import Any
from urllib.parse import unquote

import streamlit as st

from app.config import AppConfig
from app.data import AUTO, RESOLUTIONS

_COOKIE_NAME = "home_energy_flow_preferences"

_COOKIE_JS = """
export default function (component) {
  const { data } = component

  function writeCookie(value) {
    const secure = window.location.protocol === "https:" ? "; Secure" : ""
    document.cookie = encodeURIComponent(data.cookieName) + "=" + encodeURIComponent(value) +
      "; Path=/; Max-Age=31536000; SameSite=Lax" + secure
  }

  writeCookie(data.snapshot)
}
"""

_COOKIE_HTML = "<div aria-hidden='true' style='height: 1px; overflow: hidden'></div>"
_COOKIE_WRITER = st.components.v2.component(
    "home_energy_flow_cookie_writer", html=_COOKIE_HTML, js=_COOKIE_JS,
)


def browser_preferences_snapshot() -> str:
    """Serialize the current view, field, date, and resolution selections."""
    view_id = st.session_state.get("active_view")
    selected_dates = st.session_state.get("date_range")
    start = end = None
    if isinstance(selected_dates, (list, tuple)) and len(selected_dates) == 2:
        start, end = (item.isoformat() for item in selected_dates)
    selected = st.session_state.get("selections", {}).get(view_id, set())
    payload = {
        "version": 1,
        "view": view_id,
        "start": start,
        "end": end,
        "resolution": st.session_state.get("resolution_choice", AUTO),
        "fields": sorted(str(item) for item in selected),
    }
    return json.dumps(payload, separators=(",", ":"))


def browser_preferences_from_cookie(user_key: str = "local") -> str | None:
    """Read the preference cookie from the current browser request."""
    try:
        return st.context.cookies.get(f"{_COOKIE_NAME}_{user_key}")
    except (AttributeError, RuntimeError):
        return None


def browser_preferences_writer(snapshot: str, user_key: str = "local") -> None:
    """Update the browser cookie with the latest non-sensitive selections."""
    _COOKIE_WRITER(
        key="browser_preferences_writer",
        data={"cookieName": f"{_COOKIE_NAME}_{user_key}", "snapshot": snapshot},
        height=1,
    )


def restore_browser_preferences(raw: str, config: AppConfig) -> None:
    """Restore validated preference values without trusting cookie contents."""
    try:
        value: Any = json.loads(raw)
    except (TypeError, ValueError):
        try:
            value = json.loads(unquote(raw))
        except (TypeError, ValueError):
            return
    if not isinstance(value, dict) or value.get("version") != 1:
        return

    views = {view.id: view for view in config.views}
    view_id = value.get("view")
    view = views.get(view_id) if isinstance(view_id, str) else None
    if view is not None:
        st.session_state["active_view"] = view.id
        fields = value.get("fields", [])
        if isinstance(fields, list):
            allowed_stations = {f"{ref.provider}:{ref.station_id}" for ref in view.stations}
            allowed_stations.add("weather:weather")
            selected = {
                field for field in fields
                if isinstance(field, str) and field.rpartition(":")[0] in allowed_stations
            }
            st.session_state["selections"][view.id] = selected

    for key in list(st.session_state):
        if key.startswith(("parameter_", "resolution_widget_")):
            del st.session_state[key]
    st.session_state.pop("active_resolution_widget_key", None)

    resolution = value.get("resolution")
    if resolution in (AUTO, *RESOLUTIONS):
        st.session_state["resolution_choice"] = resolution

    start, end = value.get("start"), value.get("end")
    if isinstance(start, str) and isinstance(end, str):
        try:
            start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
        except ValueError:
            return
        if start_date <= end_date:
            st.session_state["date_range"] = (start_date, end_date)
