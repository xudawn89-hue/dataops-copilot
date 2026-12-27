from pathlib import Path

import pandas as pd

from app.graph import build_graph


def test_graph_auto_approve_completes():
    path = Path("data/_test_graph_dirty.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "id": ["a", "b", "c", "c"],
            "name": ["  A  ", "B", "C", "C"],
            "cat": ["Catering", "catering", "Retail", "Retail"],
            "price": [100.0, None, 300.0, 300.0],
            "date": ["2024-01-01", "2024/01/02", "Jan 3, 2024", "Jan 3, 2024"],
        }
    ).to_csv(path, index=False)
    graph = build_graph(None)
    state = {
        "run_id": "test_graph_run",
        "dataset_name": "dirty",
        "file_path": str(path),
        "auto_approve": True,
        "trace": [],
        "repair_count": 0,
        "approved": False,
    }
    result = graph.invoke(state)
    assert result["status"] == "completed"
    assert result["validation"]["passed"]
    assert result["report"]["status"] == "completed"
    assert result["cleaned_path"]
    plan_trace = [t for t in result["trace"] if t["node"] == "plan"][-1]["details"]
    for key in (
        "context_truncated",
        "issue_count_sent",
        "issue_count_total",
        "prompt_chars",
    ):
        assert key in plan_trace
    assert any(t["node"] == "semantic_review" for t in result["trace"])
    assert result["semantic_context"]["enabled"] is False
