"""Compact HTML presentations for period aggregate cards."""

from __future__ import annotations

from html import escape
from typing import Any

import pandas as pd


def aggregate_cards_html(aggregates: list[dict[str, Any]]) -> str:
    """Render aggregate cards with explicit, scoped typography and dimensions."""
    cards = []
    for item in aggregates:
        value = item.get("aggregate_value")
        rendered_value = "—" if pd.isna(value) else f"{value:,.2f} {item.get('unit', '')}".strip()
        source = f"{item.get('station_name', '')} · {item.get('provider', '')}:{item.get('station_id', '')}"
        aggregation = "sum" if item.get("aggregation") == "sum" else "average"
        cards.append(
            "<div class='hef-aggregate-card' role='listitem' "
            f"title='{escape(source + ' · Period ' + aggregation, quote=True)}'>"
            f"<div class='hef-aggregate-label'>{escape(str(item.get('parameter_name', '')))}</div>"
            f"<div class='hef-aggregate-value'>{escape(rendered_value)}</div>"
            "</div>"
        )
    return (
        "<style>"
        ".hef-aggregate-cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:.5rem}"
        ".hef-aggregate-card{box-sizing:border-box;min-height:3.75rem;padding:.45rem .6rem;"
        "border:1px solid rgba(128,128,128,.3);border-radius:.5rem;overflow:hidden}"
        ".hef-aggregate-label{font-size:.75rem;line-height:1.2;overflow-wrap:anywhere;opacity:.8}"
        ".hef-aggregate-value{font-size:1.125rem;line-height:1.25;font-weight:600;"
        "margin-top:.25rem;overflow-wrap:anywhere}"
        "@media(max-width:900px){.hef-aggregate-cards{grid-template-columns:repeat(3,minmax(0,1fr))}}"
        "@media(max-width:600px){.hef-aggregate-cards{grid-template-columns:repeat(2,minmax(0,1fr))}}"
        "</style>"
        f"<div class='hef-aggregate-cards' role='list'>{''.join(cards)}</div>"
    )
