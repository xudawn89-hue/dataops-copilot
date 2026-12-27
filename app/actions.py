"""Whitelist data-cleaning actions.

LLMs may only choose an action name + params from this registry. Nothing here
executes model-generated Python/SQL. Each action returns a new DataFrame and a
small change report so the executor can persist auditable lineage.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import numpy as np
import pandas as pd

from .schemas import Action

MISSING_PLACEHOLDERS = ["", "na", "n/a", "null", "none", "-", "--", "nan", "nil"]


class ActionError(ValueError):
    pass


@dataclass(frozen=True)
class ActionSpec:
    name: str
    risk: str
    description: str
    apply: Callable[[pd.DataFrame, dict[str, Any]], pd.DataFrame]
    validate: Callable[[dict[str, Any]], None]


def _clean_value(value: Any) -> Any:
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
    if pd.isna(value):
        return None
    return value


def _equal(a: Any, b: Any) -> bool:
    try:
        if pd.isna(a) and pd.isna(b):
            return True
    except (TypeError, ValueError):
        pass
    try:
        return bool(a == b)
    except Exception:
        return str(a) == str(b)


def diff_report(before: pd.DataFrame, after: pd.DataFrame) -> dict[str, Any]:
    rows_before, rows_after = len(before), len(after)
    cols_before, cols_after = list(before.columns), list(after.columns)
    changed_cells = 0
    total_cells = 0
    samples: list[dict[str, Any]] = []
    if rows_before == rows_after:
        common_cols = [c for c in cols_before if c in cols_after]
        for col in common_cols:
            b = before[col].reset_index(drop=True)
            a = after[col].reset_index(drop=True)
            for idx in range(len(b)):
                total_cells += 1
                if not _equal(b.iloc[idx], a.iloc[idx]):
                    changed_cells += 1
                    if len(samples) < 25:
                        samples.append(
                            {
                                "row": idx,
                                "column": col,
                                "before": _clean_value(b.iloc[idx]),
                                "after": _clean_value(a.iloc[idx]),
                            }
                        )
    removed_rows = max(0, rows_before - rows_after)
    added_rows = max(0, rows_after - rows_before)
    removed_cols = [c for c in cols_before if c not in cols_after]
    added_cols = [c for c in cols_after if c not in cols_before]
    return {
        "rows_before": rows_before,
        "rows_after": rows_after,
        "rows_removed": removed_rows,
        "rows_added": added_rows,
        "columns_before": cols_before,
        "columns_after": cols_after,
        "columns_removed": removed_cols,
        "columns_added": added_cols,
        "cells_compared": total_cells,
        "cells_changed": changed_cells,
        "sample_changes": samples,
    }


def _columns(params: dict[str, Any], required: bool = False) -> list[str] | None:
    value = params.get("columns")
    if value is None:
        if required:
            raise ActionError("params.columns is required")
        return None
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ActionError("params.columns must be a list of strings")
    return value


def _column(params: dict[str, Any]) -> str:
    value = params.get("column")
    if not isinstance(value, str) or not value:
        raise ActionError("params.column must be a non-empty string")
    return value


def _require_columns(df: pd.DataFrame, cols: list[str] | None) -> list[str]:
    if cols is None:
        return list(df.columns)
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise ActionError(f"unknown columns: {missing}")
    return cols


def _standardize_missing(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    cols = _require_columns(df, _columns(params))
    placeholders = params.get("placeholders", MISSING_PLACEHOLDERS)
    if not isinstance(placeholders, list) or not all(isinstance(x, str) for x in placeholders):
        raise ActionError("params.placeholders must be a list of strings")
    placeholder_set = {p.strip().lower() for p in placeholders}
    out = df.copy()
    for col in cols:
        if pd.api.types.is_object_dtype(out[col]) or pd.api.types.is_string_dtype(out[col]):
            out[col] = out[col].map(
                lambda v: pd.NA
                if isinstance(v, str) and v.strip().lower() in placeholder_set
                else v
            )
    return out


def _trim_whitespace(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    cols = _require_columns(df, _columns(params))
    out = df.copy()
    for col in cols:
        if pd.api.types.is_object_dtype(out[col]) or pd.api.types.is_string_dtype(out[col]):
            out[col] = out[col].map(lambda v: v.strip() if isinstance(v, str) else v)
    return out


def _drop_duplicates(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    subset = params.get("subset")
    if subset is not None:
        if not isinstance(subset, list) or not all(isinstance(x, str) for x in subset):
            raise ActionError("params.subset must be a list of strings")
        _require_columns(df, subset)
    return df.drop_duplicates(subset=subset, keep="first").reset_index(drop=True)


def _fill_missing(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    col = _column(params)
    if col not in df.columns:
        raise ActionError(f"unknown column: {col}")
    strategy = params.get("strategy", "median")
    if strategy not in {"median", "mean", "mode", "constant"}:
        raise ActionError("strategy must be median|mean|mode|constant")
    out = df.copy()
    if strategy in {"median", "mean"}:
        if not pd.api.types.is_numeric_dtype(out[col]):
            raise ActionError(f"{strategy} only supports numeric columns")
        value = out[col].median() if strategy == "median" else out[col].mean()
    elif strategy == "mode":
        modes = out[col].mode(dropna=True)
        value = modes.iloc[0] if len(modes) else ""
    else:
        value = params.get("value", "")
    out[col] = out[col].fillna(value)
    return out


def _cast_type(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    col = _column(params)
    if col not in df.columns:
        raise ActionError(f"unknown column: {col}")
    target = params.get("target", "float")
    if target not in {"int", "float", "str", "bool"}:
        raise ActionError("target must be int|float|str|bool")
    out = df.copy()
    s = out[col]
    if target == "int":
        out[col] = pd.to_numeric(s, errors="coerce").round().astype("Int64")
    elif target == "float":
        out[col] = pd.to_numeric(s, errors="coerce")
    elif target == "str":
        out[col] = s.astype("string")
    else:
        out[col] = s.map(
            lambda v: True
            if str(v).strip().lower() in {"1", "true", "yes", "y"}
            else (False if str(v).strip().lower() in {"0", "false", "no", "n"} else pd.NA)
        ).astype("boolean")
    return out


def _parse_date(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    col = _column(params)
    if col not in df.columns:
        raise ActionError(f"unknown column: {col}")
    out = df.copy()
    formats = ["%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%m/%d/%Y", "%b %d, %Y", "%d %b %Y"]

    def parse_one(value: Any) -> pd.Timestamp:
        if pd.isna(value):
            return pd.NaT
        for fmt in formats:
            parsed = pd.to_datetime(str(value).strip(), format=fmt, errors="coerce")
            if not pd.isna(parsed):
                return parsed
        fallback = pd.to_datetime(str(value).strip(), errors="coerce", format="mixed")
        return fallback

    parsed = pd.Series([parse_one(v) for v in out[col]], index=out.index)
    out[col] = parsed.dt.strftime("%Y-%m-%d")
    return out


def _normalize_category(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    col = _column(params)
    if col not in df.columns:
        raise ActionError(f"unknown column: {col}")
    mapping = params.get("mapping")
    if not isinstance(mapping, dict):
        raise ActionError("params.mapping must be an object")
    normalized_map = {str(k).strip().lower(): v for k, v in mapping.items()}
    out = df.copy()
    s = out[col].astype("string").str.strip()
    out[col] = s.map(
        lambda v: normalized_map.get(str(v).strip().lower(), v) if pd.notna(v) else v
    )
    return out


def _clip_outliers(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    col = _column(params)
    if col not in df.columns:
        raise ActionError(f"unknown column: {col}")
    if not pd.api.types.is_numeric_dtype(out := df[col]):
        raise ActionError("clip_outliers requires a numeric column")
    factor = float(params.get("factor", 1.5))
    q1, q3 = out.quantile(0.25), out.quantile(0.75)
    iqr = q3 - q1
    lower, upper = q1 - factor * iqr, q3 + factor * iqr
    result = df.copy()
    result[col] = result[col].clip(lower=lower, upper=upper)
    return result


def _rename_columns(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    mapping = params.get("mapping")
    if not isinstance(mapping, dict):
        raise ActionError("params.mapping must be an object")
    unknown = [c for c in mapping if c not in df.columns]
    if unknown:
        raise ActionError(f"unknown columns: {unknown}")
    return df.rename(columns=mapping).copy()


def _drop_column(df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    col = _column(params)
    if col not in df.columns:
        raise ActionError(f"unknown column: {col}")
    return df.drop(columns=[col]).copy()


def _validate_required_col(params: dict[str, Any]) -> None:
    _column(params)


def _validate_standardize(params: dict[str, Any]) -> None:
    _columns(params)


def _validate_fill(params: dict[str, Any]) -> None:
    _column(params)
    if params.get("strategy", "median") not in {"median", "mean", "mode", "constant"}:
        raise ActionError("strategy must be median|mean|mode|constant")


def _validate_cast(params: dict[str, Any]) -> None:
    _column(params)
    if params.get("target", "float") not in {"int", "float", "str", "bool"}:
        raise ActionError("target must be int|float|str|bool")


def _validate_mapping(params: dict[str, Any]) -> None:
    if not isinstance(params.get("mapping"), dict):
        raise ActionError("params.mapping must be an object")


def _validate_clip(params: dict[str, Any]) -> None:
    _column(params)


def _validate_drop_duplicates(params: dict[str, Any]) -> None:
    subset = params.get("subset")
    if subset is not None and (
        not isinstance(subset, list) or not all(isinstance(x, str) for x in subset)
    ):
        raise ActionError("params.subset must be a list of strings")


SPECS: dict[str, ActionSpec] = {
    "standardize_missing": ActionSpec(
        "standardize_missing", "low", "normalize empty/placeholder strings to null",
        _standardize_missing, _validate_standardize,
    ),
    "trim_whitespace": ActionSpec(
        "trim_whitespace", "low", "strip leading/trailing whitespace",
        _trim_whitespace, _validate_standardize,
    ),
    "drop_duplicates": ActionSpec(
        "drop_duplicates", "medium", "drop exact duplicate rows",
        _drop_duplicates, _validate_drop_duplicates,
    ),
    "fill_missing": ActionSpec(
        "fill_missing", "medium", "fill missing values (median/mean/mode/constant)",
        _fill_missing, _validate_fill,
    ),
    "cast_type": ActionSpec(
        "cast_type", "medium", "cast a column to int/float/str/bool",
        _cast_type, _validate_cast,
    ),
    "parse_date": ActionSpec(
        "parse_date", "low", "parse mixed date formats to YYYY-MM-DD",
        _parse_date, _validate_required_col,
    ),
    "normalize_category": ActionSpec(
        "normalize_category", "low", "map category aliases to a canonical value",
        _normalize_category, _validate_mapping,
    ),
    "clip_outliers": ActionSpec(
        "clip_outliers", "medium", "clip numeric outliers using IQR",
        _clip_outliers, _validate_clip,
    ),
    "rename_columns": ActionSpec(
        "rename_columns", "low", "rename columns",
        _rename_columns, _validate_mapping,
    ),
    "drop_column": ActionSpec(
        "drop_column", "high", "drop a column (requires human approval)",
        _drop_column, _validate_required_col,
    ),
}


def validate_action(action: Action | dict[str, Any]) -> Action:
    if isinstance(action, dict):
        action = Action.model_validate(action)
    if action.name not in SPECS:
        raise ActionError(f"action not in whitelist: {action.name}")
    spec = SPECS[action.name]
    spec.validate(action.params)
    # Risk is controlled by the registry, never by the LLM.
    return Action(
        name=action.name,
        params=action.params,
        risk=spec.risk,  # type: ignore[arg-type]
        reason=action.reason,
    )


def validate_actions(actions: list[Action | dict[str, Any]]) -> list[Action]:
    return [validate_action(a) for a in actions]


def apply_action(df: pd.DataFrame, action: Action | dict[str, Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    action = validate_action(action)
    spec = SPECS[action.name]
    before = df.copy(deep=True)
    after = spec.apply(df, action.params)
    if not isinstance(after, pd.DataFrame):
        raise ActionError(f"action {action.name} did not return a DataFrame")
    report = diff_report(before, after)
    report.update(
        {
            "name": action.name,
            "params": action.params,
            "risk": action.risk,
            "reason": action.reason,
        }
    )
    return after, report


def apply_plan(df: pd.DataFrame, actions: list[Action | dict[str, Any]]) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    current = df.copy(deep=True)
    reports: list[dict[str, Any]] = []
    for action in actions:
        current, report = apply_action(current, action)
        reports.append(report)
    return current, reports
