r"""Evaluate the full agent vs. a single-LLM-code baseline and no-op.

Run:
    .\.venv\Scripts\python.exe -m eval.run_eval --limit 5
    .\.venv\Scripts\python.exe -m eval.run_eval --limit 30
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PERSIST_DB", "0")

import numpy as np
import pandas as pd

from app.actions import apply_plan  # noqa: E402
from app.config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL  # noqa: E402
from app.graph import build_graph  # noqa: E402
from app.profiler import detect_issues, load_table, profile_dataframe  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "eval" / "data"
RESULT_DIR = ROOT / "eval" / "results"
RESULT_DIR.mkdir(parents=True, exist_ok=True)


def _load() -> list[dict]:
    manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
    tables = []
    for item in manifest:
        prefix = DATA_DIR / item["table_id"]
        tables.append(
            {
                "table_id": item["table_id"],
                "clean": pd.read_csv(prefix.with_suffix(".clean.csv")),
                "dirty": pd.read_csv(prefix.with_suffix(".dirty.csv")),
                "injections": json.loads(
                    prefix.with_suffix(".injections.json").read_text(encoding="utf-8")
                ),
            }
        )
    return tables


def _nan_equal(a, b) -> bool:
    try:
        if pd.isna(a) and pd.isna(b):
            return True
    except (TypeError, ValueError):
        pass
    if pd.isna(a) or pd.isna(b):
        return False
    if isinstance(a, (int, float, np.number)) and isinstance(b, (int, float, np.number)):
        return abs(float(a) - float(b)) < 1e-6
    return str(a).strip() == str(b).strip()


def _strip_code(text: str) -> str:
    text = text.strip()
    match = re.search(r"```(?:python)?\s*(.*?)```", text, flags=re.S)
    if match:
        text = match.group(1)
    return text.strip()


def baseline_single_llm_code(dirty: pd.DataFrame) -> pd.DataFrame:
    """Unsafe baseline: one LLM call generates pandas code, executed in eval only."""
    from openai import OpenAI

    if not LLM_API_KEY:
        return dirty.copy()
    client = OpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL, timeout=90, max_retries=1)
    sample = dirty.head(5).to_json(orient="records", force_ascii=False)
    prompt = (
        "You are a data cleaning assistant. Write a Python function "
        "`clean_df(df)` that takes a pandas DataFrame and returns a cleaned DataFrame.\n"
        "Requirements: strip whitespace; normalize placeholders (''/N/A/'-') to missing; "
        "fill missing values; parse mixed dates to YYYY-MM-DD; normalize category case; "
        "clip extreme numeric outliers; drop exact duplicate rows. Keep column names.\n"
        "Return ONLY Python code, no markdown.\n\n"
        f"Columns: {list(map(str, dirty.columns))}\n"
        f"Sample rows: {sample}\n"
    )
    try:
        response = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=1800,
        )
        code = _strip_code(response.choices[0].message.content or "")
        namespace: dict = {"pd": pd, "np": np}
        exec(code, namespace)  # noqa: S102 - evaluation-only baseline
        fn = namespace.get("clean_df")
        if not callable(fn):
            return dirty.copy()
        cleaned = fn(dirty.copy())
        if not isinstance(cleaned, pd.DataFrame) or len(cleaned) == 0:
            return dirty.copy()
        return cleaned.reset_index(drop=True)
    except Exception:  # noqa: BLE001 - baseline failure is a measured outcome
        return dirty.copy()


def full_agent(dirty_path: Path, graph, run_id: str) -> tuple[pd.DataFrame, dict]:
    state = {
        "run_id": run_id,
        "dataset_name": dirty_path.stem,
        "file_path": str(dirty_path.resolve()),
        "auto_approve": True,
        "trace": [],
        "repair_count": 0,
        "plan_calls": 0,
        "approved": False,
    }
    result = graph.invoke(state)
    cleaned_path = result.get("cleaned_path")
    if not cleaned_path:
        return load_table(dirty_path), result
    return load_table(cleaned_path), result


def evaluate_table(table: dict, cleaned: pd.DataFrame) -> dict:
    clean = table["clean"]
    injections = table["injections"]
    cleaned_by_id = cleaned.drop_duplicates("record_id").set_index("record_id")
    clean_by_id = clean.set_index("record_id")

    counts = defaultdict(int)
    unsafe_changed = 0
    noninjected = 0
    injection_keys = {
        (i["record_id"], i["column"])
        for i in injections
        if i["column"] != "__row__" and i["kind"] != "duplicates"
    }
    duplicate_records = {i["record_id"] for i in injections if i["kind"] == "duplicates"}

    def get_clean(rid: str, col: str, default=None):
        try:
            return cleaned_by_id.at[rid, col]
        except KeyError:
            return default

    # cell-level safety and recovery
    for rid, row in clean_by_id.iterrows():
        if rid not in cleaned_by_id.index:
            noninjected += len(clean.columns) - 1
            unsafe_changed += len(clean.columns) - 1
            continue
        for col in clean.columns:
            if col == "record_id":
                continue
            key = (str(rid), str(col))
            if key in injection_keys:
                continue
            noninjected += 1
            if not _nan_equal(row[col], get_clean(str(rid), str(col))):
                unsafe_changed += 1

    # injection resolution
    for inj in injections:
        rid = inj["record_id"]
        col = inj["column"]
        kind = inj["kind"]
        if kind == "duplicates":
            counts["duplicates_total"] += 1
            if cleaned["record_id"].duplicated().sum() == 0:
                counts["duplicates_resolved"] += 1
            continue
        value = get_clean(rid, col)
        if kind in {"whitespace", "date_format", "category_variants"}:
            counts["recoverable_total"] += 1
            if _nan_equal(value, inj["expected"]):
                counts["recoverable_correct"] += 1
        elif kind == "missing":
            counts["missing_total"] += 1
            if not pd.isna(value):
                counts["missing_resolved"] += 1
        elif kind == "missing_placeholders":
            counts["placeholders_total"] += 1
            if not pd.isna(value):
                counts["placeholders_resolved"] += 1
        elif kind == "outliers":
            counts["outliers_total"] += 1
            max_price = float(clean[col].astype(float).max())
            try:
                ok = not pd.isna(value) and float(value) <= max_price * 2.0
            except (TypeError, ValueError):
                ok = False
            if ok:
                counts["outliers_resolved"] += 1

    # duplicate resolution per table
    duplicate_ok = cleaned["record_id"].duplicated().sum() == 0
    counts["duplicate_tables_total"] = 1
    counts["duplicate_tables_resolved"] = 1 if duplicate_ok else 0

    # end-to-end: all injected issues resolved + no unsafe changes
    all_resolved = (
        counts["recoverable_total"] == counts["recoverable_correct"]
        and counts["missing_total"] == counts["missing_resolved"]
        and counts["placeholders_total"] == counts["placeholders_resolved"]
        and counts["outliers_total"] == counts["outliers_resolved"]
        and counts["duplicates_total"] == counts["duplicates_resolved"]
        and (not duplicate_records or duplicate_ok)
    )
    counts["end_to_end_success"] = 1 if (all_resolved and unsafe_changed == 0) else 0
    return {
        "counts": dict(counts),
        "unsafe_changed": unsafe_changed,
        "noninjected": noninjected,
    }


def aggregate(results: list[dict]) -> dict:
    total = defaultdict(int)
    for r in results:
        for k, v in r["result"]["counts"].items():
            total[k] += v
        total["tables"] += 1
        total["unsafe_changed"] += r["result"]["unsafe_changed"]
        total["noninjected"] += r["result"]["noninjected"]

    def rate(num: str, den: str) -> float:
        return round(total.get(num, 0) / total[den], 4) if total.get(den) else 0.0

    return {
        "tables": total["tables"],
        "recoverable_accuracy": rate("recoverable_correct", "recoverable_total"),
        "recoverable_cells": total["recoverable_total"],
        "missing_resolved": rate("missing_resolved", "missing_total"),
        "placeholders_resolved": rate("placeholders_resolved", "placeholders_total"),
        "outliers_resolved": rate("outliers_resolved", "outliers_total"),
        "duplicate_tables_resolved": rate("duplicate_tables_resolved", "duplicate_tables_total"),
        "end_to_end_success": rate("end_to_end_success", "tables"),
        "unsafe_change_rate": round(
            total["unsafe_changed"] / total["noninjected"], 4
        )
        if total["noninjected"]
        else 0.0,
        "unsafe_changed": total["unsafe_changed"],
        "noninjected_cells": total["noninjected"],
        "avg_repair_rounds": round(
            sum(int(r.get("repair_count", 0)) for r in results) / max(len(results), 1), 2
        ),
        "avg_plan_calls": round(
            sum(int(r.get("plan_calls", 0)) for r in results) / max(len(results), 1), 2
        ),
        "llm_planned_tables": sum(1 for r in results if r.get("plan_source") == "llm"),
        "fallback_planned_tables": sum(
            1 for r in results if r.get("plan_source") == "fallback"
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument(
        "--configs",
        default="full,baseline,noop",
        help="comma-separated: full,baseline,noop",
    )
    parser.add_argument("--mock-llm", action="store_true")
    args = parser.parse_args()
    if args.mock_llm:
        os.environ["USE_MOCK_LLM"] = "1"
    tables = _load()[: args.limit]
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    graph = build_graph(None) if "full" in configs else None
    results: dict[str, list[dict]] = {c: [] for c in configs}
    for i, table in enumerate(tables, start=1):
        tid = table["table_id"]
        dirty_path = DATA_DIR / f"{tid}.dirty.csv"
        for config in configs:
            started = time.time()
            agent_state: dict = {}
            if config == "full":
                assert graph is not None
                cleaned, agent_state = full_agent(dirty_path, graph, f"eval-{tid}-{i}")
            elif config == "baseline":
                cleaned = baseline_single_llm_code(table["dirty"])
            else:
                cleaned = table["dirty"].copy()
            cleaned = cleaned.reset_index(drop=True)
            metrics = evaluate_table(table, cleaned)
            entry = {
                "table_id": tid,
                "config": config,
                "duration_s": round(time.time() - started, 2),
                "result": metrics,
            }
            if agent_state:
                entry.update(
                    {
                        "repair_count": agent_state.get("repair_count", 0),
                        "plan_calls": agent_state.get("plan_calls", 0),
                        "plan_source": agent_state.get("plan_source", ""),
                        "status": agent_state.get("status", ""),
                    }
                )
            results[config].append(entry)
        print(f"[{i}/{len(tables)}] {tid} done")

    summary = {}
    for config, rows in results.items():
        summary[config] = {
            "aggregate": aggregate(rows),
            "per_table": rows,
        }
        (RESULT_DIR / f"{config}.json").write_text(
            json.dumps(summary[config], ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    (RESULT_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    rows = []
    for config, data in summary.items():
        agg = data["aggregate"]
        rows.append({"config": config, **agg})
    pd.DataFrame(rows).to_csv(RESULT_DIR / "summary.csv", index=False)
    print(json.dumps({c: summary[c]["aggregate"] for c in configs}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
