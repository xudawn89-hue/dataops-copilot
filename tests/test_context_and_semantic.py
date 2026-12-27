import pandas as pd

from app import config
from app.planner import _build_prompt_with_stats, plan_actions
from app.profiler import detect_issues, profile_dataframe
from app.schemas import Action, Issue
from app.semantic import build_semantic_sample, semantic_columns


def test_prompt_context_stats_truncation():
    issues = [
        Issue(id=f"i{i}", column="price", type="missing", evidence="x" * 60)
        for i in range(100)
    ]
    profile = {"row_count": 10, "column_count": 1, "columns": {"price": {"dtype": "float64"}}}
    prompt, stats = _build_prompt_with_stats(profile, issues, rules=[])
    assert stats["issue_count_total"] == 100
    assert stats["issue_count_sent"] < 100
    assert stats["context_truncated"] is True
    assert "issues truncated for context budget" in prompt


def test_truncated_context_uses_full_fallback_when_paging_disabled(monkeypatch):
    issues = [
        Issue(
            id=f"i{i}",
            column=f"col_{i}",
            type="missing",
            evidence="x" * 60,
            suggested_action=Action(
                name="fill_missing",
                params={"column": f"col_{i}", "strategy": "median"},
            ),
        )
        for i in range(100)
    ]
    profile = {
        "row_count": 10,
        "column_count": 100,
        "columns": {f"col_{i}": {"dtype": "float64"} for i in range(100)},
    }
    monkeypatch.setattr(config, "FALLBACK_ON_TRUNCATION", True)
    monkeypatch.setattr(config, "PAGED_PLANNING", False)
    actions, source, summary, ctx = plan_actions(profile, issues, rules=[])
    assert source == "fallback"
    assert ctx["fallback_reason"] == "context_truncated"
    assert ctx["context_truncated"] is True
    # fallback covers ALL issues, including ones not sent in the prompt
    assert len(actions) >= 80


def test_paged_plan_uses_page_zero_and_merges_fallback(monkeypatch):
    issues = [
        Issue(
            id=f"i{i}",
            column=f"col_{i}",
            type="missing",
            evidence="x" * 60,
            suggested_action=Action(
                name="fill_missing",
                params={"column": f"col_{i}", "strategy": "median"},
            ),
        )
        for i in range(45)
    ]
    profile = {
        "row_count": 10,
        "column_count": 45,
        "columns": {f"col_{i}": {"dtype": "float64"} for i in range(45)},
    }

    def fake_llm(profile, issues, rules=None, prompt=None):
        # Deliberately return only one page-level action.
        return (
            [Action(name="trim_whitespace", params={"columns": ["col_0"]})],
            "fake page plan",
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    monkeypatch.setattr("app.planner._llm_plan", fake_llm)
    actions, source, summary, ctx = plan_actions(
        profile, issues, rules=[], page_index=0
    )
    assert source == "llm"
    assert ctx["page_mode"] is True
    assert ctx["page_index"] == 0
    assert len(ctx["page_columns"]) == config.PLAN_PAGE_COLUMNS
    assert ctx["page_issue_count"] == config.PLAN_PAGE_COLUMNS
    assert ctx["remaining_columns"] == 45 - config.PLAN_PAGE_COLUMNS
    # All 45 issues are still covered by fallback; the page action is merged in.
    assert len(actions) >= 45
    assert ctx["fallback_actions_merged"] == 45
    assert ctx["llm_called"] is True


def test_page_limit_stops_llm(monkeypatch):
    issues = [
        Issue(
            id=f"i{i}",
            column=f"col_{i}",
            type="missing",
            evidence="x" * 60,
            suggested_action=Action(
                name="fill_missing",
                params={"column": f"col_{i}", "strategy": "median"},
            ),
        )
        for i in range(100)
    ]
    profile = {
        "row_count": 10,
        "column_count": 100,
        "columns": {f"col_{i}": {"dtype": "float64"} for i in range(100)},
    }
    actions, source, summary, ctx = plan_actions(
        profile, issues, rules=[], page_index=config.MAX_PLAN_PAGES
    )
    assert source == "fallback"
    assert ctx["fallback_reason"] == "page_limit"
    assert len(actions) >= 80


def test_prompt_context_stats_normal_table_has_all_issues():
    df = pd.DataFrame(
        {
            "record_id": ["T01-0000", "T01-0001", "T01-0002"],
            "category": ["Catering", "catering", "Retail"],
            "price": [100.0, None, 300.0],
            "order_date": ["2024-01-01", "2024/01/02", "Jan 3, 2024"],
            "quantity": [1, 2, 3],
        }
    )
    profile = profile_dataframe(df)
    issues = detect_issues(df, profile)
    prompt, stats = _build_prompt_with_stats(profile, issues, rules=[])
    assert stats["issue_count_sent"] == stats["issue_count_total"] == len(issues)
    assert stats["context_truncated"] is False
    assert "sample_values" not in prompt
    assert "T01-0000" not in prompt


def test_semantic_sampling_excludes_pii_by_default(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SEMANTIC_SAMPLING", True)
    monkeypatch.setattr(config, "SEMANTIC_SAMPLE_ROWS", 3)
    monkeypatch.setattr(config, "SEMANTIC_MAX_ROWS", 100)
    monkeypatch.setattr(config, "SEMANTIC_MAX_COLUMNS", 8)
    monkeypatch.setattr(config, "SEMANTIC_COLUMN_ALLOWLIST", [])
    monkeypatch.setattr(config, "SEMANTIC_COLUMN_DENYLIST", [])
    df = pd.DataFrame(
        {
            "record_id": [f"r{i}" for i in range(20)],
            "email": [f"a{i}@example.com" for i in range(20)],
            "phone": ["13800000000"] * 20,
            "notes": ["hello"] * 20,
            "store_name": ["A"] * 20,
            "category": ["Retail"] * 20,
            "price": [float(i) for i in range(20)],
            "order_date": ["2024-01-01"] * 20,
            "quantity": list(range(20)),
        }
    )
    cols, excluded = semantic_columns(df)
    assert set(cols) == {"price", "order_date", "quantity"}
    assert {"email", "phone", "notes", "record_id", "store_name", "category"} <= set(excluded)
    records, ctx = build_semantic_sample(df)
    assert len(records) == 3
    assert ctx["rows_sampled"] == 3


def test_semantic_sampling_respects_allowlist_and_small_table_limit(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SEMANTIC_SAMPLING", True)
    monkeypatch.setattr(config, "SEMANTIC_COLUMN_ALLOWLIST", ["category"])
    monkeypatch.setattr(config, "SEMANTIC_MAX_ROWS", 5)
    df = pd.DataFrame({"category": ["Retail"] * 20, "price": list(range(20))})
    records, ctx = build_semantic_sample(df)
    assert records == []
    assert ctx["skipped_reason"].startswith("table_too_large")
    monkeypatch.setattr(config, "SEMANTIC_MAX_ROWS", 100)
    records, ctx = build_semantic_sample(df)
    assert ctx["sampled_columns"] == ["category"]
