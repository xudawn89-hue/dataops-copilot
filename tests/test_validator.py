import pandas as pd

from app.actions import apply_plan
from app.profiler import detect_issues, profile_dataframe
from app.validator import validate_result


def test_validation_passes_after_cleaning():
    df = pd.DataFrame(
        {
            "cat": ["Catering", "catering"],
            "price": [100.0, None],
            "notes": ["ok", "N/A"],
            "date": ["2024-01-01", "2024/01/02"],
        }
    )
    issues = detect_issues(df, profile_dataframe(df))
    actions = [i.suggested_action.model_dump() for i in issues if i.suggested_action]
    cleaned, _ = apply_plan(df, actions)
    result = validate_result(cleaned, issues, df)
    assert result["passed"], result["checks"]


def test_validation_fails_when_missing_not_filled():
    df = pd.DataFrame({"price": [100.0, None, 200.0, 300.0]})
    issues = detect_issues(df, profile_dataframe(df))
    result = validate_result(df, issues, df)
    assert not result["passed"]
    assert any(c["name"].startswith("missing:price") and not c["passed"] for c in result["checks"])
