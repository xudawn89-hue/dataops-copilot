"""Post-execution validation checks.

These checks are deliberately independent of the LLM. They are not a substitute
for human review, but they catch missing actions, bad casts, and destructive
changes before a run is marked complete.
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from .profiler import ISO_DATE, _category_mapping
from .schemas import Issue


def _check(name: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "detail": detail}


def validate_result(
    df: pd.DataFrame,
    issues: list[Issue],
    before: pd.DataFrame,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    # Row-count safety: allow duplicate removal, but not arbitrary massive loss.
    before_rows, after_rows = len(before), len(df)
    removed = before_rows - after_rows
    max_drop = max(2, int(before_rows * 0.2))
    drop_ratio = removed / max(before_rows, 1)
    checks.append(
        _check(
            "row_count_safe",
            after_rows <= before_rows and removed <= max_drop,
            f"{before_rows} -> {after_rows} rows (removed={removed}, max_allowed={max_drop}, drop_ratio={drop_ratio:.1%})",
        )
    )
    checks.append(_check("non_empty", after_rows > 0, f"{after_rows} rows after cleaning"))
    checks.append(
        _check(
            "no_duplicate_columns",
            len(list(df.columns)) == len(set(map(str, df.columns))),
            "duplicate column names",
        )
    )

    issue_types = {i.type for i in issues}
    if "duplicates" in issue_types:
        dup = int(df.duplicated().sum())
        checks.append(_check("duplicates_removed", dup == 0, f"{dup} duplicate rows remain"))

    for issue in issues:
        col = issue.column
        if col is None:
            continue
        if col not in df.columns:
            passed = issue.type == "empty_column"
            checks.append(
                _check(f"{issue.type}:{col}:column_present", passed, "column missing")
            )
            continue
        s = df[col]
        if issue.type == "missing":
            missing = int(s.isna().sum())
            checks.append(
                _check(
                    f"missing:{col}:filled",
                    missing == 0,
                    f"{missing} missing values remain",
                )
            )
        elif issue.type == "missing_placeholders":
            raw = s.dropna().astype(str)
            placeholders = int(
                raw.map(lambda v: v.strip().lower() in {"", "na", "n/a", "null", "none", "-", "--", "nan", "nil"}).sum()
            )
            checks.append(
                _check(
                    f"placeholders:{col}:normalized",
                    placeholders == 0,
                    f"{placeholders} placeholder strings remain",
                )
            )
        elif issue.type == "whitespace":
            raw = s.dropna().astype(str)
            ws = int((raw != raw.str.strip()).sum())
            checks.append(
                _check(f"whitespace:{col}:trimmed", ws == 0, f"{ws} values still have whitespace")
            )
        elif issue.type == "date_format":
            raw = s.dropna().astype(str)
            bad = int(raw.map(lambda v: not bool(ISO_DATE.match(v.strip()))).sum())
            checks.append(
                _check(f"date:{col}:iso", bad == 0, f"{bad} values are not YYYY-MM-DD")
            )
        elif issue.type == "numeric_strings":
            numeric = pd.to_numeric(s, errors="coerce")
            bad = int((numeric.isna() & s.notna()).sum())
            checks.append(
                _check(f"numeric:{col}:cast", bad == 0, f"{bad} values are not numeric")
            )
        elif issue.type == "category_variants":
            mapping = _category_mapping(s)
            checks.append(
                _check(
                    f"category:{col}:normalized",
                    len(mapping) == 0,
                    f"{len(mapping)} variant spellings remain",
                )
            )
        elif issue.type == "outliers":
            if pd.api.types.is_numeric_dtype(s):
                q1, q3 = s.quantile(0.25), s.quantile(0.75)
                iqr = q3 - q1
                count = int(((s < q1 - 1.5 * iqr) | (s > q3 + 1.5 * iqr)).sum())
                checks.append(
                    _check(f"outliers:{col}:clipped", count == 0, f"{count} outliers remain")
                )
        elif issue.type == "empty_column":
            missing = int(s.isna().sum())
            checks.append(
                _check(
                    f"empty_column:{col}:resolved",
                    missing == 0,
                    f"{missing} missing values remain in a mostly-empty column",
                )
            )

    passed = all(c["passed"] for c in checks)
    return {"passed": passed, "checks": checks}
