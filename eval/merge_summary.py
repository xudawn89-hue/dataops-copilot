"""Merge per-config eval JSON files into summary.json / summary.csv."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RESULT_DIR = ROOT / "eval" / "results"
CONFIGS = ["full", "baseline", "noop"]


def main() -> None:
    summary = {}
    rows = []
    for config in CONFIGS:
        path = RESULT_DIR / f"{config}.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        summary[config] = data
        rows.append({"config": config, **data["aggregate"]})
    if not summary:
        raise SystemExit("no per-config results found")
    (RESULT_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.DataFrame(rows).to_csv(RESULT_DIR / "summary.csv", index=False)
    print(json.dumps({k: summary[k]["aggregate"] for k in summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
