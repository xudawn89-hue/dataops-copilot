from pathlib import Path

import pandas as pd

from app.graph import build_graph
from app.schemas import Action


def test_graph_pages_repair_once_then_stops(monkeypatch):
    path = Path("data/_test_paging_45cols.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = {
        f"c{i}": [1.0, 2.0, 3.0, None, 5.0, 6.0]
        for i in range(45)
    }
    pd.DataFrame(frame).to_csv(path, index=False)

    calls = {"llm": 0, "validate": 0}

    def fake_llm(profile, issues, rules=None, prompt=None):
        calls["llm"] += 1
        return (
            [Action(name="trim_whitespace", params={"columns": ["c0"]})],
            "fake page plan",
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    def fake_validate(after, issues, before):
        calls["validate"] += 1
        return {
            "passed": calls["validate"] > 1,
            "checks": [
                {"name": "synthetic", "passed": calls["validate"] > 1}
            ],
        }

    monkeypatch.setattr("app.planner._llm_plan", fake_llm)
    monkeypatch.setattr("app.graph.validate_result", fake_validate)

    graph = build_graph(None)
    state = {
        "run_id": "test_paging_run",
        "dataset_name": "paging",
        "file_path": str(path),
        "auto_approve": True,
        "trace": [],
        "repair_count": 0,
        "approved": False,
    }
    result = graph.invoke(state)
    assert result["status"] == "completed"
    assert result["page_mode"] is True
    assert result["page_calls"] == 2
    assert result["plan_context"]["page_index"] == 1
    assert len(result["plan_context"]["page_columns"]) == 20
    assert result["plan_context"]["page_columns"][0] == "c20"
    # The initial page-0 plan must have merged fallback coverage for all 45
    # columns; the final plan is the page-1 repair plan after data was filled.
    plan_trace = [t for t in result["trace"] if t["node"] == "plan"][-1]
    repair_trace = [t for t in result["trace"] if t["node"] == "repair"][-1]
    assert plan_trace["details"]["action_count"] >= 45
    assert plan_trace["details"]["page_index"] == 0
    assert repair_trace["details"]["page_index"] == 1
    assert repair_trace["details"]["page_calls"] == 2
    assert calls["llm"] == 2
