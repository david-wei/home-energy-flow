"""Dynamic Plotly subplots grouped by physical unit."""

from __future__ import annotations

import math

import pandas as pd
import plotly.graph_objects as go
from plotly.colors import hex_to_rgb, qualitative, unlabel_rgb
from plotly.subplots import make_subplots


def quantity(unit: str) -> str:
    return {"kWh": "Energy", "W": "Power", "°C": "Temperature", "%": "Percentage",
            "h": "Operating duration", "W/m²": "Solar irradiance",
            "kWh/m²": "Solar irradiation"}.get(unit, f"Other ({unit or 'unitless'})")


def _nice_axis(values: pd.Series, intervals: int) -> tuple[float, float, float, float]:
    finite = pd.to_numeric(values, errors="coerce").dropna()
    if finite.empty:
        return 0.0, float(intervals), 1.0, 0.0
    low_value, high_value = float(finite.min()), float(finite.max())
    span = max(high_value - low_value, abs(high_value) * 0.05, 0.1)
    exponent = math.floor(math.log10(span / intervals))
    candidates = sorted({mantissa * 10**power
                         for power in range(exponent - 2, exponent + 5)
                         for mantissa in (1, 2, 2.5, 5)})
    for step in candidates:
        low = math.floor(low_value / step) * step
        high = low + intervals * step
        if high >= high_value:
            slack = max(0.0, high - low - (high_value - low_value))
            return low, high, step, slack / max(high_value - low_value, step * 0.1)
    step = candidates[-1]
    low = math.floor(low_value / step) * step
    high = low + intervals * step
    slack = max(0.0, high - low - (high_value - low_value))
    return low, high, step, slack / max(high_value - low_value, step * 0.1)


def _weather_axis_ticks(
    temperature: pd.Series, sunshine: pd.Series,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    best: tuple[float, int, tuple[float, float, float], tuple[float, float, float]] | None = None
    for intervals in range(4, 9):
        temp_low, temp_high, temp_step, temp_slack = _nice_axis(temperature, intervals)
        sun_low, sun_high, sun_step, sun_slack = _nice_axis(sunshine, intervals)
        score = temp_slack + sun_slack
        candidate = (score, intervals, (temp_low, temp_high, temp_step),
                     (sun_low, sun_high, sun_step))
        if best is None or (score, -intervals) < (best[0], -best[1]):
            best = candidate
    assert best is not None
    return best[2], best[3]


def _subplot_colors(count: int) -> list[str]:
    """Pick categorical colors with strong perceptual separation within a subplot."""
    palette = []
    for candidate in (qualitative.Safe, qualitative.Dark24, qualitative.Alphabet,
                      qualitative.Light24):
        for color in candidate:
            if color not in palette:
                palette.append(color)
    return [palette[index % len(palette)] for index in range(count)]


def make_figure(frame: pd.DataFrame, metadata: list[dict]) -> go.Figure:
    if frame.empty:
        return go.Figure()
    groups: dict[str, list[str]] = {}
    units = {item["column"]: item["unit"] for item in metadata}
    providers = {item["column"]: item.get("provider") for item in metadata}
    for column in frame.columns:
        group = "Weather" if providers.get(column) == "weather" else quantity(units.get(column, ""))
        groups.setdefault(group, []).append(column)
    order = ["Energy", "Power", "Percentage", "Temperature", "Weather", "Operating duration",
             "Solar irradiance", "Solar irradiation"]
    order += sorted(k for k in groups if k not in order)
    labels = [k for k in order if k in groups]
    weather_columns = groups.get("Weather", [])
    has_temperature = any(units.get(column) == "°C" for column in weather_columns)
    has_sunshine = any(units.get(column) == "h" for column in weather_columns)
    weather_dual_axis = has_temperature and has_sunshine
    specs = [[{"secondary_y": group == "Weather" and weather_dual_axis}] for group in labels]
    fig = make_subplots(rows=len(labels), cols=1, shared_xaxes=True, vertical_spacing=.06, specs=specs)
    for row, group in enumerate(labels, 1):
        group_columns = groups[group]
        if group == "Weather":
            group_columns = sorted(group_columns, key=lambda key: units.get(key) != "h")
            sunshine_columns = [column for column in group_columns if units.get(column) == "h"]
            temperature_columns = [column for column in group_columns if units.get(column) == "°C"]
            temperature_values = (frame[temperature_columns].stack()
                                  if temperature_columns else pd.Series(dtype=float))
            sunshine_values = (frame[sunshine_columns].stack()
                               if sunshine_columns else pd.Series(dtype=float))
            if weather_dual_axis:
                temperature_axis, sunshine_axis = _weather_axis_ticks(temperature_values, sunshine_values)
            elif has_sunshine:
                sunshine_axis = _nice_axis(sunshine_values, 5)[:3]
            else:
                temperature_axis = _nice_axis(temperature_values, 5)[:3]
            sunshine_low = sunshine_axis[0] if has_sunshine else 0.0
        for column, color in zip(group_columns, _subplot_colors(len(group_columns))):
            legend = "legend" if row == 1 else f"legend{row}"
            legend_name = column.replace("\n", "<br>")
            if group == "Weather" and units.get(column) == "h":
                red, green, blue = (
                    hex_to_rgb(color) if color.startswith("#") else unlabel_rgb(color)
                )
                trace = go.Scatter(
                    x=frame.index, y=frame[column], name=legend_name, legend=legend,
                    mode="lines", line={"color": color, "shape": "hv", "width": 1},
                    fill="tozeroy", fillcolor=f"rgba({red},{green},{blue},0.22)",
                    connectgaps=False, hovertemplate="%{x}<br>%{y}<extra>%{fullData.name}</extra>",
                )
            else:
                trace = go.Scatter(x=frame.index, y=frame[column], name=legend_name,
                                   legend=legend, mode="lines", line={"color": color}, connectgaps=False,
                                   hovertemplate="%{x}<br>%{y}<extra>%{fullData.name}</extra>")
            if group == "Weather" and weather_dual_axis:
                fig.add_trace(trace, row=row, col=1, secondary_y=units.get(column) == "h")
            else:
                fig.add_trace(trace, row=row, col=1)
        if group == "Weather":
            if weather_dual_axis:
                temperature_low, temperature_high, temperature_step = temperature_axis
                sunshine_low, sunshine_high, hour_step = sunshine_axis
                fig.update_yaxes(title_text="Temperature (°C)", row=row, col=1, secondary_y=False,
                                 tickmode="linear", tick0=temperature_low, dtick=temperature_step,
                                 range=[temperature_low, temperature_high], showgrid=True, fixedrange=True)
                fig.update_yaxes(title_text="Sunshine (h)", row=row, col=1, secondary_y=True,
                                 tickmode="linear", tick0=sunshine_low, dtick=hour_step,
                                 range=[sunshine_low, sunshine_high], tickformat=".2~f", showgrid=False,
                                 fixedrange=True)
            elif has_sunshine:
                sunshine_low, sunshine_high, hour_step = sunshine_axis
                fig.update_yaxes(title_text="Sunshine (h)", row=row, col=1,
                                 tickmode="linear", tick0=sunshine_low, dtick=hour_step,
                                 range=[sunshine_low, sunshine_high], tickformat=".2~f",
                                 showgrid=True, fixedrange=True)
            else:
                temperature_low, temperature_high, temperature_step = temperature_axis
                fig.update_yaxes(title_text="Temperature (°C)", row=row, col=1,
                                 tickmode="linear", tick0=temperature_low, dtick=temperature_step,
                                 range=[temperature_low, temperature_high], showgrid=True, fixedrange=True)
        else:
            unit = units.get(groups[group][0], "")
            axis_title = f"Percentage ({unit})" if group == "Percentage" else (
                f"{group} ({unit})" if unit else group
            )
            fig.update_yaxes(title_text=axis_title, row=row, col=1)
    legends = {}
    for row in range(1, len(labels) + 1):
        axis = fig.layout.yaxis if row == 1 else getattr(fig.layout, f"yaxis{row}")
        y = (axis.domain[0] + axis.domain[1]) / 2
        legend_key = "legend" if row == 1 else f"legend{row}"
        legends[legend_key] = {"x": 1.15, "y": y, "xref": "paper", "yref": "paper",
                              "xanchor": "left", "yanchor": "middle", "orientation": "v",
                              "traceorder": "normal"}
    fig.update_layout(height=max(360, 300 * len(labels)), hovermode="x unified",
                      **legends, margin={"t": 35, "b": 40, "r": 260})
    fig.update_xaxes(rangeslider_visible=False)
    return fig
