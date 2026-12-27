"""Export and preview helpers for cleaned tables."""
from __future__ import annotations

import io
import json
import re
from typing import Any

import pandas as pd

EXPORT_MEDIA_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "parquet": "application/octet-stream",
}


def safe_filename(name: str, run_id: str, fmt: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "dataset").strip("._-") or "dataset"
    return f"{stem}.cleaned.{run_id}.{fmt}" if stem else f"cleaned.{run_id}.{fmt}"


def load_parquet_bytes(content: bytes) -> pd.DataFrame:
    return pd.read_parquet(io.BytesIO(content))


def dataframe_to_bytes(df: pd.DataFrame, fmt: str) -> tuple[bytes, str, str]:
    """Return (bytes, media_type, extension)."""
    fmt = fmt.lower()
    if fmt == "csv":
        text = df.to_csv(index=False)
        return text.encode("utf-8-sig"), EXPORT_MEDIA_TYPES[fmt], "csv"
    if fmt == "parquet":
        buffer = io.BytesIO()
        df.to_parquet(buffer, index=False, engine="pyarrow")
        return buffer.getvalue(), EXPORT_MEDIA_TYPES[fmt], "parquet"
    if fmt == "xlsx":
        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="cleaned")
        return buffer.getvalue(), EXPORT_MEDIA_TYPES[fmt], "xlsx"
    raise ValueError(f"unsupported export format: {fmt}")


def preview_payload(
    df: pd.DataFrame,
    *,
    limit: int,
    offset: int = 0,
    total: int | None = None,
) -> dict[str, Any]:
    total = len(df) if total is None else total
    limit = max(1, min(limit, 2000))
    offset = max(0, offset)
    page = df.iloc[offset : offset + limit]
    records = json.loads(
        page.to_json(orient="records", date_format="iso", force_ascii=False)
    )
    return {
        "total": int(total),
        "offset": offset,
        "limit": limit,
        "returned": len(records),
        "columns": [str(c) for c in df.columns],
        "dtypes": {str(c): str(df[c].dtype) for c in df.columns},
        "records": records,
    }
