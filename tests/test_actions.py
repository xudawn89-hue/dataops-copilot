import pandas as pd
import pytest

from app.actions import ActionError, apply_action, apply_plan, validate_action
from app.schemas import Action


def frame():
    return pd.DataFrame(
        {
            "id": ["a", "b", "c", "c"],
            "name": ["  Alice  ", "Bob", "Carol", "Carol"],
            "cat": ["Catering", "catering", "Retail", "Retail"],
            "price": [100.0, None, 300.0, 300.0],
            "date": ["2024-01-01", "2024/01/02", "Jan 3, 2024", "Jan 3, 2024"],
            "qty": ["1", "2", "3", "3"],
        }
    )


def test_standardize_and_trim():
    df = pd.DataFrame({"name": ["  A  ", "  N/A  ", ""], "price": [1.0, 2.0, 3.0]})
    out, report = apply_action(df, {"name": "trim_whitespace", "params": {"columns": ["name"]}})
    assert list(out["name"]) == ["A", "N/A", ""]
    assert report["cells_changed"] == 2
    out2, _ = apply_action(out, {"name": "standardize_missing", "params": {"columns": ["name"]}})
    assert out2["name"].isna().sum() == 2


def test_fill_missing_median():
    df = pd.DataFrame({"price": [100.0, None, 300.0]})
    out, _ = apply_action(
        df, {"name": "fill_missing", "params": {"column": "price", "strategy": "median"}}
    )
    assert out["price"].notna().all()
    assert out["price"].iloc[1] == 200.0


def test_parse_date_and_cast():
    df = pd.DataFrame({"date": ["2024-01-01", "2024/01/02", "Jan 3, 2024"], "qty": ["1", "2", "3"]})
    out, _ = apply_action(df, {"name": "parse_date", "params": {"column": "date"}})
    assert list(out["date"]) == ["2024-01-01", "2024-01-02", "2024-01-03"]
    out2, _ = apply_action(out, {"name": "cast_type", "params": {"column": "qty", "target": "int"}})
    assert str(out2["qty"].dtype).startswith("Int")


def test_drop_duplicates_and_drop_column_risk():
    df = frame()
    out, report = apply_action(df, {"name": "drop_duplicates", "params": {}})
    assert len(out) == 3
    assert report["rows_removed"] == 1
    action = validate_action({"name": "drop_column", "params": {"column": "id"}})
    assert action.risk == "high"


def test_invalid_action_is_rejected():
    with pytest.raises(ActionError):
        validate_action({"name": "run_python", "params": {}})
    with pytest.raises(ActionError):
        validate_action({"name": "fill_missing", "params": {}})


def test_apply_plan_sequence():
    df = pd.DataFrame(
        {"cat": ["Catering", "catering"], "price": [1.0, 2.0]}
    )
    actions = [
        Action(name="normalize_category", params={"column": "cat", "mapping": {"catering": "Catering"}})
    ]
    out, reports = apply_plan(df, actions)
    assert list(out["cat"]) == ["Catering", "Catering"]
    assert len(reports) == 1
    assert reports[0]["name"] == "normalize_category"
