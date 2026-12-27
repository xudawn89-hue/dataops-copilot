"""FastAPI service for DataOps Copilot."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from sqlalchemy import select

from . import config
from .artifacts import dataframe_to_bytes, load_parquet_bytes, preview_payload, safe_filename
from .db import audit, init_db, make_id, session_scope
from .graph import build_graph
from .models import Approval, Artifact, Dataset, PlanRecord, Rule, Run, ValidationRecord
from .profiler import load_table, profile_dataframe
from .schemas import ApproveRequest, DatasetOut, RuleOut, RunCreate
from .security import require_access, run_rate_limit, upload_rate_limit

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


def _clean_state(state: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in state.items() if not k.startswith("__")}


def _history(run_id: str) -> dict[str, Any]:
    """Per-round plans/validations/approvals from PostgreSQL.

    The graph state is overwritten by repair, so state alone shows only the
    final round. These tables preserve the story for the UI and audit.
    """
    try:
        with session_scope() as session:
            plans = (
                session.query(PlanRecord)
                .filter(PlanRecord.run_id == run_id)
                .order_by(PlanRecord.created_at)
                .all()
            )
            validations = (
                session.query(ValidationRecord)
                .filter(ValidationRecord.run_id == run_id)
                .order_by(ValidationRecord.created_at)
                .all()
            )
            approvals = (
                session.query(Approval)
                .filter(Approval.run_id == run_id)
                .order_by(Approval.created_at)
                .all()
            )
            return {
                "plan_history": [
                    {
                        "created_at": p.created_at.isoformat() if p.created_at else None,
                        "source": p.source,
                        "risk": p.risk,
                        "issues": p.issues_json,
                        "actions": p.actions_json,
                    }
                    for p in plans
                ],
                "validation_history": [
                    {
                        "created_at": v.created_at.isoformat() if v.created_at else None,
                        "passed": v.passed,
                        "checks": v.checks_json,
                    }
                    for v in validations
                ],
                "approval_history": [
                    {
                        "created_at": a.created_at.isoformat() if a.created_at else None,
                        "decision": a.decision,
                        "actor": a.actor,
                        "comment": a.comment,
                        "edited_actions": a.edited_actions_json,
                    }
                    for a in approvals
                ],
            }
    except Exception:  # noqa: BLE001 - history is best-effort; e.g. eval has no DB
        return {"plan_history": [], "validation_history": [], "approval_history": []}


def _run_dict(run: Run) -> dict[str, Any]:
    state = run.state_json or {}
    return {
        "id": run.id,
        "dataset_id": run.dataset_id,
        "status": run.status,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error": run.error,
        "plan": state.get("plan", []),
        "issues": state.get("issues", []),
        "validation": state.get("validation"),
        "report": state.get("report"),
        "trace": state.get("trace", []),
        "repair_count": state.get("repair_count", 0),
        "plan_source": state.get("plan_source", ""),
        "plan_context": state.get("plan_context", {}),
        "semantic_findings": state.get("semantic_findings", []),
        "semantic_context": state.get("semantic_context", {}),
        **_history(run.id),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if os.getenv("USE_MEMORY_CHECKPOINTER", "0").lower() in {"1", "true", "yes"}:
        saver = MemorySaver()
        app.state.graph = build_graph(saver)
        app.state.checkpointer = saver
        try:
            yield
        finally:
            pass
    else:
        cm = PostgresSaver.from_conn_string(config.PSYCOPG_URL)
        saver = cm.__enter__()
        try:
            saver.setup()
            app.state.graph = build_graph(saver)
            app.state.checkpointer = saver
            yield
        finally:
            cm.__exit__(None, None, None)


app = FastAPI(
    title="DataOps Copilot",
    description="Controlled, auditable data-cleaning agent with LangGraph + FastAPI + PostgreSQL.",
    version="0.3.0",
    lifespan=lifespan,
    # Swagger assets are served locally; the default CDN can be unreachable.
    docs_url=None,
    redoc_url=None,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/docs")


@app.get("/docs", include_in_schema=False)
def custom_swagger_ui():
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="DataOps Copilot - Swagger UI",
        swagger_js_url="/static/swagger/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger/swagger-ui.css",
        swagger_favicon_url="/static/swagger/favicon.png",
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS or ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, Any]:
    with session_scope() as session:
        session.execute(select(1))
    return {
        "status": "ok",
        "version": "0.3.0",
        "database": "postgresql" if config.DATABASE_URL.startswith("postgresql") else "sqlite",
        "llm_model": config.LLM_MODEL,
        "mock_llm": config.USE_MOCK_LLM,
        "beta_gate": bool(config.BETA_ACCESS_CODE),
        "auto_approve_allowed": config.ALLOW_AUTO_APPROVE,
        "max_upload_mb": round(config.MAX_UPLOAD_BYTES / (1024 * 1024), 2),
        "max_rows": config.MAX_ROWS,
        "allowed_upload_suffixes": sorted(config.ALLOWED_UPLOAD_SUFFIXES),
        "semantic_sampling_enabled": config.ENABLE_SEMANTIC_SAMPLING,
        "semantic_max_rows": config.SEMANTIC_MAX_ROWS,
        "semantic_sample_rows": config.SEMANTIC_SAMPLE_ROWS,
    }


@app.post("/datasets/upload", response_model=DatasetOut)
async def upload_dataset(
    file: UploadFile = File(...),
    _auth: None = Depends(require_access),
    _rate: None = Depends(upload_rate_limit),
) -> DatasetOut:
    filename = file.filename or "upload.csv"
    suffix = Path(filename).suffix.lower()
    if suffix not in config.ALLOWED_UPLOAD_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail=(
                "unsupported file type; allowed: "
                + ", ".join(sorted(config.ALLOWED_UPLOAD_SUFFIXES))
            ),
        )
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="empty file")
    if len(raw) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"file too large; limit is {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
        )
    dataset_id = make_id("ds")
    path = config.UPLOAD_DIR / f"{dataset_id}{suffix}"
    path.write_bytes(raw)
    try:
        df = load_table(path)
        if len(df) > config.MAX_ROWS:
            raise ValueError(f"table has {len(df)} rows > MAX_ROWS={config.MAX_ROWS}")
        if len(df.columns) > config.MAX_COLS:
            raise ValueError(f"table has {len(df.columns)} columns > MAX_COLS={config.MAX_COLS}")
        profile = profile_dataframe(df)
        schema = {
            "columns": [str(c) for c in df.columns],
            "dtypes": {str(c): str(df[c].dtype) for c in df.columns},
            "row_count": len(df),
        }
    except Exception as exc:  # noqa: BLE001
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"cannot read table: {exc}") from exc
    sha = hashlib.sha256(raw).hexdigest()
    with session_scope() as session:
        session.add(
            Dataset(
                id=dataset_id,
                name=filename,
                source_path=str(path),
                sha256=sha,
                schema_json=schema,
                row_count=len(df),
            )
        )
        audit(session, "dataset_upload", {"dataset_id": dataset_id, "name": filename, "rows": len(df)})
    return DatasetOut(
        id=dataset_id,
        name=filename,
        row_count=len(df),
        columns=[str(c) for c in df.columns],
        sha256=sha,
    )


def _get_dataset(dataset_id: str) -> Dataset:
    with session_scope() as session:
        ds = session.get(Dataset, dataset_id)
        if ds is None:
            raise HTTPException(status_code=404, detail="dataset not found")
        return ds


def _invoke(run_id: str, payload: Any) -> tuple[dict[str, Any], str]:
    try:
        result = app.state.graph.invoke(
            payload,
            {"configurable": {"thread_id": run_id}},
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("graph invocation failed")
        with session_scope() as session:
            run = session.get(Run, run_id)
            if run:
                run.status = "failed"
                run.error = str(exc)
        raise HTTPException(status_code=500, detail=f"agent execution failed: {exc}") from exc
    state = _clean_state(result)
    status = "awaiting_approval" if result.get("__interrupt__") else state.get("status", "completed")
    return state, status


@app.post("/runs")
def create_run(
    req: RunCreate,
    _auth: None = Depends(require_access),
    _rate: None = Depends(run_rate_limit),
) -> dict[str, Any]:
    if req.auto_approve and not config.ALLOW_AUTO_APPROVE:
        raise HTTPException(
            status_code=403,
            detail="auto_approve is disabled on this deployment; approve the plan manually",
        )
    ds = _get_dataset(req.dataset_id)
    run_id = make_id("run")
    with session_scope() as session:
        session.add(Run(id=run_id, dataset_id=ds.id, status="created", state_json={}))
        audit(session, "run_created", {"dataset_id": ds.id, "auto_approve": req.auto_approve})
    initial = {
        "run_id": run_id,
        "dataset_name": ds.name,
        "file_path": ds.source_path,
        "auto_approve": bool(
            req.auto_approve or (config.ALLOW_AUTO_APPROVE and config.AUTO_APPROVE_DEFAULT)
        ),
        "trace": [],
        "repair_count": 0,
        "plan_calls": 0,
        "approved": False,
    }
    state, status = _invoke(run_id, initial)
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=500, detail="run disappeared")
        run.state_json = state
        run.status = status
        if status in {"completed", "needs_review", "rejected"}:
            from .models import utcnow

            run.finished_at = utcnow()
        audit(session, "run_finished", {"status": status})
        return _run_dict(run)


@app.post("/runs/{run_id}/approve")
def approve_run(
    run_id: str,
    req: ApproveRequest,
    _auth: None = Depends(require_access),
) -> dict[str, Any]:
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        if run.status not in {"awaiting_approval"}:
            raise HTTPException(
                status_code=409,
                detail=f"run is {run.status}, not awaiting_approval",
            )
    payload = {
        "decision": req.decision,
        "actions": [a.model_dump() for a in req.actions] if req.actions else None,
        "actor": req.actor,
        "comment": req.comment,
    }
    state, status = _invoke(run_id, Command(resume=payload))
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=500, detail="run disappeared")
        run.state_json = state
        run.status = status
        if status in {"completed", "needs_review", "rejected"}:
            from .models import utcnow

            run.finished_at = utcnow()
        audit(session, "run_finished", {"status": status})
        return _run_dict(run)


@app.get("/runs")
def list_runs(_auth: None = Depends(require_access)) -> list[dict[str, Any]]:
    with session_scope() as session:
        runs = (
            session.query(Run).order_by(Run.created_at.desc()).limit(100).all()
        )
        return [_run_dict(r) for r in runs]


@app.get("/runs/{run_id}")
def get_run(run_id: str, _auth: None = Depends(require_access)) -> dict[str, Any]:
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return _run_dict(run)


@app.get("/runs/{run_id}/report")
def get_report(run_id: str, _auth: None = Depends(require_access)) -> dict[str, Any]:
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        report = (run.state_json or {}).get("report")
        if report is None:
            raise HTTPException(status_code=404, detail="report not ready")
        return report


@app.get("/runs/{run_id}/trace")
def get_trace(run_id: str, _auth: None = Depends(require_access)) -> list[dict[str, Any]]:
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return (run.state_json or {}).get("trace", [])


@app.get("/rules", response_model=list[RuleOut])
def list_rules(_auth: None = Depends(require_access)) -> list[RuleOut]:
    with session_scope() as session:
        rules = session.query(Rule).order_by(Rule.success_count.desc()).limit(100).all()
        return [
            RuleOut(
                id=r.id,
                issue_type=r.issue_type,
                pattern=r.pattern,
                action_template=r.action_template_json,
                success_count=r.success_count,
            )
            for r in rules
        ]


def _run_payload(run_id: str) -> dict[str, Any]:
    with session_scope() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        dataset = session.get(Dataset, run.dataset_id)
        artifact = (
            session.query(Artifact)
            .filter(Artifact.run_id == run_id, Artifact.kind == "cleaned")
            .order_by(Artifact.created_at.desc())
            .first()
        )
        return {
            "state": dict(run.state_json or {}),
            "dataset_name": dataset.name if dataset else "dataset",
            "artifact": artifact.content if artifact else None,
            "artifact_format": artifact.format if artifact else None,
        }


def _cleaned_dataframe(run_id: str) -> pd.DataFrame:
    info = _run_payload(run_id)
    if info["artifact"]:
        return load_parquet_bytes(info["artifact"])
    state = info["state"]
    cleaned_path = state.get("cleaned_path")
    if cleaned_path and Path(cleaned_path).exists():
        return load_table(cleaned_path)
    raise HTTPException(
        status_code=404,
        detail="cleaned data not available; rerun this table to regenerate the artifact",
    )


@app.get("/runs/{run_id}/preview")
def preview_run(
    run_id: str,
    limit: int = Query(default=200, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    _auth: None = Depends(require_access),
) -> dict[str, Any]:
    df = _cleaned_dataframe(run_id)
    return preview_payload(
        df,
        limit=min(limit, config.MAX_PREVIEW_ROWS),
        offset=offset,
    )


@app.get("/runs/{run_id}/cleaned")
def download_cleaned(
    run_id: str,
    fmt: str = Query(default="csv", alias="format"),
    _auth: None = Depends(require_access),
) -> Response:
    fmt = fmt.lower()
    if fmt not in {"csv", "xlsx", "parquet"}:
        raise HTTPException(status_code=400, detail="format must be csv, xlsx or parquet")
    info = _run_payload(run_id)
    if fmt == "parquet" and info["artifact"]:
        content = info["artifact"]
        media_type = "application/octet-stream"
    else:
        df = _cleaned_dataframe(run_id)
        content, media_type, _ = dataframe_to_bytes(df, fmt)
    filename = safe_filename(Path(info["dataset_name"]).stem, run_id, fmt)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)
