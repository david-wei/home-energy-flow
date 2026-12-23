"""CSV and XLSX exports from a prepared dataset."""

from __future__ import annotations

from io import BytesIO

import pandas as pd


def csv_bytes(frame: pd.DataFrame) -> bytes:
    exported = frame.copy()
    if isinstance(exported.index, pd.DatetimeIndex):
        exported.index = exported.index.map(lambda stamp: stamp.isoformat())
    return exported.to_csv(index=True, index_label="Timestamp", encoding="utf-8").encode("utf-8")


def xlsx_bytes(frame: pd.DataFrame, metadata: list[dict], *, timezone: str,
               start: str, end: str, resolution: str) -> bytes:
    data = frame.copy()
    if isinstance(data.index, pd.DatetimeIndex):
        data.index = data.index.map(lambda stamp: stamp.isoformat())
    data.index.name = "Timestamp"
    meta = pd.DataFrame(metadata)
    if not meta.empty:
        meta = meta.assign(query_timezone=timezone, query_start=start, query_end=end,
                           effective_resolution=resolution)
    else:
        meta = pd.DataFrame([{"timezone": timezone, "query_start": start, "query_end": end,
                              "effective_resolution": resolution}])
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        data.to_excel(writer, sheet_name="Data")
        meta.to_excel(writer, sheet_name="Metadata", index=False)
    return output.getvalue()
