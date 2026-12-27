import pandas as pd

from app.profiler import detect_issues, profile_dataframe


def test_detects_common_issues():
    df = pd.DataFrame(
        {
            "id": [1, 2, 3, 3, 1],
            "cat": ["Catering", "catering", "Retail", "Retail", "Catering"],
            "price": [100.0, None, 99999.0, 100.0, 100.0],
            "date": ["2024-01-01", "2024/01/02", "Jan 3, 2024", "2024-01-01", "2024-01-01"],
            "notes": ["ok", "N/A", "", "ok", "ok"],
            "name": ["  A", "B", "C", "D", "  A"],
        }
    )
    profile = profile_dataframe(df)
    issues = detect_issues(df, profile)
    kinds = {(i.type, i.column) for i in issues}
    assert ("duplicates", None) in kinds
    assert ("category_variants", "cat") in kinds
    assert ("missing", "price") in kinds
    assert ("outliers", "price") in kinds
    assert ("date_format", "date") in kinds
    assert ("whitespace", "name") in kinds
    assert any(i.type == "missing_placeholders" for i in issues)
