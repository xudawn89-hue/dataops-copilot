"""Generate synthetic dirty tables with cell-level ground truth for evaluation."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "eval" / "data"
OUT_DIR.mkdir(parents=True, exist_ok=True)

STORES = ["Alpha", "Beta", "Gamma", "Delta"]
CATEGORIES = ["Catering", "Retail", "Logistics"]
DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%b %d, %Y"]


def make_clean_table(table_idx: int, n_rows: int = 120, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed + table_idx)
    rows = []
    for i in range(n_rows):
        date = pd.Timestamp("2023-01-01") + pd.Timedelta(days=int(rng.integers(0, 900)))
        rows.append(
            {
                "record_id": f"T{table_idx:02d}-{i:04d}",
                "store_name": STORES[int(rng.integers(0, len(STORES)))],
                "category": CATEGORIES[int(rng.integers(0, len(CATEGORIES)))],
                "price": round(float(rng.uniform(50, 500)), 2),
                "order_date": date.strftime("%Y-%m-%d"),
                "quantity": int(rng.integers(1, 11)),
                "notes": "ok",
            }
        )
    return pd.DataFrame(rows)


def inject(df: pd.DataFrame, table_idx: int, seed: int = 42) -> tuple[pd.DataFrame, list[dict]]:
    rng = np.random.default_rng(1000 + seed + table_idx)
    dirty = df.copy(deep=True)
    injections: list[dict] = []
    n = len(dirty)

    def add(record_id: str, column: str, kind: str, expected, injected) -> None:
        injections.append(
            {
                "record_id": record_id,
                "column": column,
                "kind": kind,
                "expected": expected,
                "injected": injected,
            }
        )

    # whitespace on store_name
    for idx in rng.choice(n, size=max(1, int(n * 0.06)), replace=False):
        rid = str(dirty.at[idx, "record_id"])
        old = str(dirty.at[idx, "store_name"])
        dirty.at[idx, "store_name"] = "  " + old + "  "
        add(rid, "store_name", "whitespace", old, "  " + old + "  ")

    # category case/whitespace variants
    for idx in rng.choice(n, size=max(1, int(n * 0.08)), replace=False):
        rid = str(dirty.at[idx, "record_id"])
        old = str(dirty.at[idx, "category"])
        variant = old.lower() if rng.random() < 0.5 else " " + old + " "
        dirty.at[idx, "category"] = variant
        add(rid, "category", "category_variants", old, variant)

    # date formats
    for idx in rng.choice(n, size=max(1, int(n * 0.08)), replace=False):
        rid = str(dirty.at[idx, "record_id"])
        old = str(dirty.at[idx, "order_date"])
        date = pd.Timestamp(old)
        fmt = DATE_FORMATS[int(rng.integers(0, len(DATE_FORMATS)))]
        variant = date.strftime(fmt)
        dirty.at[idx, "order_date"] = variant
        add(rid, "order_date", "date_format", old, variant)

    # missing values
    for col in ("price", "quantity"):
        for idx in rng.choice(n, size=max(1, int(n * 0.04)), replace=False):
            rid = str(dirty.at[idx, "record_id"])
            old = dirty.at[idx, col]
            dirty.at[idx, col] = np.nan
            add(rid, col, "missing", old, None)

    # placeholder / empty notes
    for idx in rng.choice(n, size=max(1, int(n * 0.05)), replace=False):
        rid = str(dirty.at[idx, "record_id"])
        old = str(dirty.at[idx, "notes"])
        variant = "N/A" if rng.random() < 0.5 else ""
        dirty.at[idx, "notes"] = variant
        add(rid, "notes", "missing_placeholders", old, variant)

    # price outliers
    for idx in rng.choice(n, size=max(1, int(n * 0.02)), replace=False):
        rid = str(dirty.at[idx, "record_id"])
        old = dirty.at[idx, "price"]
        dirty.at[idx, "price"] = 99999.0
        add(rid, "price", "outliers", old, 99999.0)

    # exact duplicate rows
    for idx in rng.choice(n, size=max(1, int(n * 0.04)), replace=False):
        record_id = str(dirty.at[idx, "record_id"])
        dirty = pd.concat([dirty, dirty.iloc[[idx]]], ignore_index=True)
        injections.append(
            {
                "record_id": record_id,
                "column": "__row__",
                "kind": "duplicates",
                "expected": "one row",
                "injected": "duplicate",
            }
        )

    return dirty, injections


def main(n_tables: int = 30) -> None:
    manifest = []
    for table_idx in range(1, n_tables + 1):
        clean = make_clean_table(table_idx)
        dirty, injections = inject(clean, table_idx)
        prefix = OUT_DIR / f"table_{table_idx:02d}"
        clean.to_csv(prefix.with_suffix(".clean.csv"), index=False)
        dirty.to_csv(prefix.with_suffix(".dirty.csv"), index=False)
        (prefix.with_suffix(".injections.json")).write_text(
            json.dumps(
                injections,
                ensure_ascii=False,
                indent=2,
                default=lambda o: o.item() if hasattr(o, "item") else str(o),
            ),
            encoding="utf-8",
        )
        manifest.append(
            {
                "table_id": f"table_{table_idx:02d}",
                "rows_clean": len(clean),
                "rows_dirty": len(dirty),
                "injections": len(injections),
            }
        )
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"generated {n_tables} tables -> {OUT_DIR}")


if __name__ == "__main__":
    main()
