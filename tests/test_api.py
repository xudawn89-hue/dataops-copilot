from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from app.main import app


def test_upload_hitl_approve_and_report():
    path = Path("data/_test_api_dirty.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "id": ["a", "b", "c"],
            "name": ["  A  ", "B", "C"],
            "cat": ["Catering", "catering", "Retail"],
            "price": [100.0, None, 300.0],
            "date": ["2024-01-01", "2024/01/02", "Jan 3, 2024"],
        }
    ).to_csv(path, index=False)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        with path.open("rb") as f:
            uploaded = client.post(
                "/datasets/upload", files={"file": ("dirty.csv", f, "text/csv")}
            )
        assert uploaded.status_code == 200, uploaded.text
        dataset = uploaded.json()
        started = client.post(
            "/runs", json={"dataset_id": dataset["id"], "auto_approve": False}
        )
        assert started.status_code == 200, started.text
        run = started.json()
        assert run["status"] == "awaiting_approval"
        run_id = run["id"]
        approved = client.post(
            f"/runs/{run_id}/approve",
            json={"decision": "approve", "actor": "pytest", "comment": "ok"},
        )
        assert approved.status_code == 200, approved.text
        body = approved.json()
        assert body["status"] == "completed"
        assert body["validation"]["passed"]
        report = client.get(f"/runs/{run_id}/report")
        assert report.status_code == 200
        assert report.json()["status"] == "completed"
        trace = client.get(f"/runs/{run_id}/trace")
        assert trace.status_code == 200
        assert len(trace.json()) >= 4
        preview = client.get(f"/runs/{run_id}/preview?limit=2")
        assert preview.status_code == 200, preview.text
        assert preview.json()["total"] == 3
        assert preview.json()["returned"] == 2
        for fmt in ("csv", "xlsx", "parquet"):
            downloaded = client.get(f"/runs/{run_id}/cleaned?format={fmt}")
            assert downloaded.status_code == 200, downloaded.text
            assert len(downloaded.content) > 0
            assert "attachment" in downloaded.headers.get("content-disposition", "")
        assert client.get(f"/runs/{run_id}/cleaned?format=exe").status_code == 400


def test_xlsx_upload():
    path = Path("data/_test_api_dirty.xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {"id": ["a", "b"], "name": ["A", "B"], "price": [1.0, 2.0]}
    ).to_excel(path, index=False)
    with TestClient(app) as client, path.open("rb") as f:
        uploaded = client.post(
            "/datasets/upload",
            files={
                "file": (
                    "dirty.xlsx",
                    f,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["row_count"] == 2
