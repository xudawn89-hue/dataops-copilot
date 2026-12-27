"""Table loading, profiling, and deterministic issue detection."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .actions import MISSING_PLACEHOLDERS
from .schemas import Action, Issue

DATE_PATTERNS = [
    re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    re.compile(r"^\d{4}/\d{2}/\d{2}$"),
    re.compile(r"^\d{2}-\d{2}-\d{4}$"),
    re.compile(r"^\d{2}/\d{2}/\d{4}$"),
    re.compile(r"^[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}$"),
]
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp,)):
        return value.isoformat()
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if np.isnan(value) else float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def load_table(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in {".parquet", ".pq"}:
        return pd.read_parquet(path)
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(path)
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "utf-8", "gbk", "latin1"):
        try:
            return pd.read_csv(path, encoding=encoding)
        except UnicodeDecodeError as exc:
            last_error = exc
        except Exception as exc:
            last_error = exc
            break
    raise ValueError(f"cannot read table {path}: {last_error}")


def profile_dataframe(df: pd.DataFrame) -> dict[str, Any]:
    columns: dict[str, Any] = {}
    for col in df.columns:
        s = df[col]
        missing = int(s.isna().sum())
        info: dict[str, Any] = {
            "dtype": str(s.dtype),
            "missing": missing,
            "missing_rate": round(missing / max(len(df), 1), 4),
            "unique": int(s.nunique(dropna=True)),
            "sample_values": [_jsonable(v) for v in s.dropna().head(5).tolist()],
        }
        if pd.api.types.is_numeric_dtype(s):
            info["min"] = _jsonable(s.min())
            info["max"] = _jsonable(s.max())
            q1, q3 = s.quantile(0.25), s.quantile(0.75)
            iqr = q3 - q1
            info["outlier_count"] = int(
                ((s < q1 - 1.5 * iqr) | (s > q3 + 1.5 * iqr)).sum()
            )
        columns[str(col)] = info
    return {
        "row_count": int(len(df)),
        "column_count": int(len(df.columns)),
        "columns": columns,
        "duplicate_rows": int(df.duplicated().sum()),
        "missing_cells": int(df.isna().sum().sum()),
    }


def _is_string(s: pd.Series) -> bool:
    return pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)


def _date_format_count(s: pd.Series) -> int:
    formats = set()
    for value in s.dropna().astype(str).head(200):
        text = value.strip()
        for pattern in DATE_PATTERNS:
            if pattern.match(text):
                formats.add(pattern.pattern)
                break
    return len(formats)


def _date_ratio(s: pd.Series) -> float:
    values = s.dropna().astype(str)
    if len(values) == 0:
        return 0.0
    count = 0
    for value in values.head(300):
        text = value.strip()
        if any(pattern.match(text) for pattern in DATE_PATTERNS):
            count += 1
    return count / min(len(values), 300)


def _numeric_ratio(s: pd.Series) -> float:
    values = s.dropna()
    if len(values) == 0:
        return 0.0
    converted = pd.to_numeric(values, errors="coerce")
    return float(converted.notna().mean())


def _category_mapping(s: pd.Series) -> dict[str, str]:
    """Map spelling/whitespace/case variants to the most frequent raw value."""
    values = s.dropna().astype(str).map(str.strip)
    if len(values) == 0:
        return {}
    groups: dict[str, list[str]] = {}
    for value in values:
        groups.setdefault(value.lower(), []).append(value)
    mapping: dict[str, str] = {}
    for variants in groups.values():
        canonical = pd.Series(variants).value_counts().index[0]
        for value in set(variants):
            if value != canonical:
                mapping[value] = canonical
    return mapping


def detect_issues(df: pd.DataFrame, profile: dict[str, Any]) -> list[Issue]:
    issues: list[Issue] = []

    def add(
        column: str | None,
        kind: str,
        evidence: str,
        severity: str,
        action: Action,
    ) -> None:
        issues.append(
            Issue(
                id=f"iss_{len(issues) + 1:03d}",
                column=column,
                type=kind,
                evidence=evidence,
                severity=severity,  # type: ignore[arg-type]
                suggested_action=action,
            )
        )

    # 1) Duplicate rows
    dup = int(df.duplicated().sum())
    if dup > 0:
        add(
            None,
            "duplicates",
            f"{dup} exact duplicate rows",
            "medium",
            Action(name="drop_duplicates", params={}, reason="remove exact duplicate rows"),
        )

    for col in df.columns:
        s = df[col]
        info = profile["columns"][str(col)]
        missing = int(s.isna().sum())

        # 2) Empty / placeholder strings -> null
        if _is_string(s):
            placeholder_count = int(
                s.dropna()
                .astype(str)
                .map(lambda v: v.strip().lower() in set(MISSING_PLACEHOLDERS))
                .sum()
            )
            if placeholder_count > 0:
                add(
                    str(col),
                    "missing_placeholders",
                    f"{placeholder_count} placeholder strings such as ''/N/A",
                    "low",
                    Action(
                        name="standardize_missing",
                        params={"columns": [str(col)]},
                        reason="normalize placeholder strings to null",
                    ),
                )

        # 3) Leading/trailing whitespace
        if _is_string(s):
            raw = s.dropna().astype(str)
            ws = int((raw != raw.str.strip()).sum())
            if ws > 0:
                add(
                    str(col),
                    "whitespace",
                    f"{ws} string values have leading/trailing whitespace",
                    "low",
                    Action(
                        name="trim_whitespace",
                        params={"columns": [str(col)]},
                        reason="strip whitespace",
                    ),
                )

        # 4) Category variants (case/whitespace collisions)
        if _is_string(s):
            unique = int(s.nunique(dropna=True))
            mapping = _category_mapping(s)
            if 2 <= unique <= 30 and mapping:
                add(
                    str(col),
                    "category_variants",
                    f"{len(mapping)} variant spellings for {unique} unique values",
                    "low",
                    Action(
                        name="normalize_category",
                        params={"column": str(col), "mapping": mapping},
                        reason="map spelling variants to canonical values",
                    ),
                )

        # 5) Date-like strings with multiple formats or non-ISO values
        if _is_string(s) and _date_ratio(s) >= 0.6:
            formats = _date_format_count(s)
            non_iso = int(
                s.dropna()
                .astype(str)
                .map(lambda v: not bool(ISO_DATE.match(v.strip())))
                .sum()
            )
            if formats > 1 or non_iso > 0:
                add(
                    str(col),
                    "date_format",
                    f"{formats} date formats, {non_iso} non-ISO values",
                    "medium",
                    Action(
                        name="parse_date",
                        params={"column": str(col)},
                        reason="parse mixed date formats",
                    ),
                )

        # 6) Numeric-looking strings -> cast
        if _is_string(s) and _numeric_ratio(s) >= 0.8 and s.notna().any():
            if not (_date_ratio(s) >= 0.6):
                target = "int" if _numeric_ratio(s) >= 0.8 and s.dropna().astype(str).str.fullmatch(r"-?\d+").mean() >= 0.9 else "float"
                add(
                    str(col),
                    "numeric_strings",
                    "numeric values stored as text",
                    "medium",
                    Action(
                        name="cast_type",
                        params={"column": str(col), "target": target},
                        reason="cast numeric-looking strings",
                    ),
                )

        # 7) Missing values
        if missing > 0 and str(col) not in {i.column for i in issues if i.type == "empty_column"}:
            if missing / max(len(df), 1) <= 0.4:
                if pd.api.types.is_numeric_dtype(s):
                    strategy = "median"
                else:
                    strategy = "mode"
                add(
                    str(col),
                    "missing",
                    f"{missing} missing values ({info['missing_rate']:.1%})",
                    "medium",
                    Action(
                        name="fill_missing",
                        params={"column": str(col), "strategy": strategy},
                        reason="fill missing values",
                    ),
                )
            else:
                add(
                    str(col),
                    "empty_column",
                    f"{missing} missing values ({info['missing_rate']:.1%})",
                    "high",
                    Action(
                        name="drop_column",
                        params={"column": str(col)},
                        reason="column is mostly empty",
                    ),
                )

        # 8) Numeric outliers
        if pd.api.types.is_numeric_dtype(s) and info.get("outlier_count", 0) > 0:
            add(
                str(col),
                "outliers",
                f"{info['outlier_count']} values outside 1.5x IQR",
                "medium",
                Action(
                    name="clip_outliers",
                    params={"column": str(col), "factor": 1.5},
                    reason="clip extreme values",
                ),
            )

    # 9) All-empty columns (not already handled)
    for col in df.columns:
        if df[col].isna().all():
            if not any(i.type == "empty_column" and i.column == str(col) for i in issues):
                add(
                    str(col),
                    "empty_column",
                    "column is entirely null",
                    "high",
                    Action(
                        name="drop_column",
                        params={"column": str(col)},
                        reason="entirely empty column",
                    ),
                )
    return issues


def profile_json(profile: dict[str, Any]) -> str:
    return json.dumps(profile, ensure_ascii=False, default=str)
