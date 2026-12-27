"""LangGraph state machine for the cleaning workflow.

Flow:
    ingest -> profile -> diagnose -> plan -> approve -> execute -> validate
                                                   ^            |
                                                   +-- repair <-+
                                                           |
                                                         report
`approve` calls LangGraph interrupt/resume. The checkpointer is supplied by
the API layer (PostgresSaver) or by tests (MemorySaver/no checkpointer).
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, TypedDict

import pandas as pd
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import config
from .actions import apply_plan, validate_action, validate_actions
from .db import audit, make_id, session_scope
from .models import Approval, Artifact, PlanRecord, Run, Rule, ValidationRecord
from .planner import plan_actions
from .profiler import detect_issues, load_table, profile_dataframe
from .schemas import Action, Issue
from .semantic import run_semantic_review
from .validator import validate_result

logger = logging.getLogger(__name__)


class CleaningState(TypedDict, total=False):
    run_id: str
    dataset_name: str
    file_path: str
    original_path: str
    working_path: str
    cleaned_path: str
    diff_path: str
    profile: dict[str, Any]
    issues: list[dict[str, Any]]
    plan: list[dict[str, Any]]
    plan_source: str
    plan_summary: str
    plan_context: dict[str, Any]
    semantic_findings: list[dict[str, Any]]
    semantic_context: dict[str, Any]
    approved: bool
    decision: str
    actor: str
    comment: str
    execution: list[dict[str, Any]]
    validation: dict[str, Any]
    repair_count: int
    status: str
    report: dict[str, Any]
    trace: list[dict[str, Any]]
    error: str
    auto_approve: bool
    plan_calls: int
    page_mode: bool
    page_index: int
    page_calls: int
    fallback_exhausted: bool


def _run_dir(run_id: str) -> Path:
    path = config.RUNS_DIR / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _trace(state: dict[str, Any], node: str, **details: Any) -> list[dict[str, Any]]:
    trace = list(state.get("trace", []))
    trace.append(
        {
            "node": node,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "details": details,
        }
    )
    return trace


def _audit_event(run_id: str, event: str, payload: dict[str, Any]) -> None:
    if not config.PERSIST_DB:
        return
    try:
        with session_scope() as session:
            audit(session, event, payload, run_id=run_id)
    except Exception:  # noqa: BLE001 - evaluation may run without a DB
        logger.debug("audit skipped", exc_info=True)


def _load_rules() -> list[dict[str, Any]]:
    if not config.PERSIST_DB:
        return []
    try:
        with session_scope() as session:
            rules = session.query(Rule).order_by(Rule.success_count.desc()).limit(20).all()
            return [
                {
                    "issue_type": r.issue_type,
                    "action": r.action_template_json,
                    "success_count": r.success_count,
                }
                for r in rules
            ]
    except Exception:  # noqa: BLE001
        return []


def _save_plan(run_id: str, issues: list[dict], actions: list[dict], source: str) -> None:
    if not config.PERSIST_DB:
        return
    try:
        risk = "low"
        rank = {"low": 0, "medium": 1, "high": 2}
        for action in actions:
            if rank.get(action.get("risk", "low"), 0) > rank.get(risk, 0):
                risk = action.get("risk", "low")
        with session_scope() as session:
            if session.get(Run, run_id) is not None:
                session.add(
                    PlanRecord(
                        id=make_id("plan"),
                        run_id=run_id,
                        issues_json=issues,
                        actions_json=actions,
                        risk=risk,
                        source=source,
                    )
                )
    except Exception:  # noqa: BLE001
        logger.debug("plan persistence skipped", exc_info=True)


def _save_approval(
    run_id: str,
    decision: str,
    actions: list[dict] | None,
    actor: str,
    comment: str,
) -> None:
    if not config.PERSIST_DB:
        return
    try:
        with session_scope() as session:
            session.add(
                Approval(
                    id=make_id("appr"),
                    run_id=run_id,
                    decision=decision,
                    edited_actions_json=actions,
                    actor=actor,
                    comment=comment,
                )
            )
            audit(
                session,
                "approval",
                {"decision": decision, "actions": actions, "comment": comment},
                run_id=run_id,
                actor=actor,
            )
    except Exception:  # noqa: BLE001
        logger.debug("approval persistence skipped", exc_info=True)


def _save_validation(run_id: str, validation: dict[str, Any]) -> None:
    if not config.PERSIST_DB:
        return
    try:
        with session_scope() as session:
            if session.get(Run, run_id) is not None:
                session.add(
                    ValidationRecord(
                        id=make_id("val"),
                        run_id=run_id,
                        checks_json=validation.get("checks", []),
                        passed=bool(validation.get("passed", False)),
                    )
                )
    except Exception:  # noqa: BLE001
        logger.debug("validation persistence skipped", exc_info=True)


def _match_approved_action(issue: dict, actions: list[dict]) -> dict:
    """Find the human-approved action for this issue (fallback: suggested)."""
    suggested = issue.get("suggested_action") or {}
    name = suggested.get("name", "")
    column = issue.get("column")
    for action in actions:
        if action.get("name") != name:
            continue
        params = action.get("params", {})
        if column and params.get("column") not in (None, column):
            continue
        if column and "columns" in params and column not in params["columns"]:
            continue
        return action
    return suggested


def _save_rules(run_id: str, issues: list[dict], actions: list[dict]) -> None:
    """Store human-approved issue→action templates as lightweight memory."""
    if not config.PERSIST_DB:
        return
    try:
        with session_scope() as session:
            for issue in issues:
                action = _match_approved_action(issue, actions)
                if not action:
                    continue
                # Re-validate so the stored template uses the registry risk
                # (e.g. fill_missing=medium), not the Pydantic default "low".
                try:
                    action = validate_action(action).model_dump()
                except Exception:  # noqa: BLE001
                    continue
                existing = (
                    session.query(Rule)
                    .filter(
                        Rule.issue_type == issue.get("type", ""),
                        Rule.pattern == action.get("name", ""),
                    )
                    .first()
                )
                if existing:
                    existing.success_count += 1
                    existing.action_template_json = action
                else:
                    session.add(
                        Rule(
                            id=make_id("rule"),
                            issue_type=issue.get("type", ""),
                            pattern=action.get("name", ""),
                            action_template_json=action,
                            success_count=1,
                        )
                    )
    except Exception:  # noqa: BLE001
        logger.debug("rule persistence skipped", exc_info=True)


def _save_artifact(run_id: str, cleaned_path: str) -> None:
    """Persist final cleaned Parquet bytes for restart-safe download/preview."""
    if not config.PERSIST_DB or not cleaned_path:
        return
    path = Path(cleaned_path)
    if not path.exists():
        return
    try:
        content = path.read_bytes()
        with session_scope() as session:
            existing = (
                session.query(Artifact)
                .filter(Artifact.run_id == run_id, Artifact.kind == "cleaned")
                .order_by(Artifact.created_at.desc())
                .first()
            )
            if existing:
                existing.content = content
                existing.size = len(content)
                existing.format = "parquet"
                existing.filename = f"{run_id}.cleaned.parquet"
            else:
                session.add(
                    Artifact(
                        id=make_id("art"),
                        run_id=run_id,
                        kind="cleaned",
                        format="parquet",
                        filename=f"{run_id}.cleaned.parquet",
                        content=content,
                        size=len(content),
                    )
                )
    except Exception:  # noqa: BLE001
        logger.debug("artifact persistence skipped", exc_info=True)


def ingest_node(state: CleaningState) -> dict[str, Any]:
    run_id = state["run_id"]
    run_dir = _run_dir(run_id)
    file_path = Path(state["file_path"])
    df = load_table(file_path)
    if len(df) > config.MAX_ROWS:
        raise ValueError(f"table has {len(df)} rows > MAX_ROWS={config.MAX_ROWS}")
    if len(df.columns) > config.MAX_COLS:
        raise ValueError(f"table has {len(df.columns)} columns > MAX_COLS={config.MAX_COLS}")
    original = run_dir / "original.parquet"
    df.to_parquet(original, index=False)
    _audit_event(run_id, "ingest", {"rows": len(df), "columns": list(map(str, df.columns))})
    return {
        "original_path": str(original),
        "working_path": str(original),
        "dataset_name": state.get("dataset_name", file_path.stem),
        "status": "running",
        "trace": _trace(state, "ingest", rows=len(df), columns=len(df.columns)),
    }


def profile_node(state: CleaningState) -> dict[str, Any]:
    df = load_table(state["original_path"])
    profile = profile_dataframe(df)
    _audit_event(state["run_id"], "profile", {"rows": len(df), "duplicate_rows": profile["duplicate_rows"]})
    return {
        "profile": profile,
        "trace": _trace(state, "profile", rows=len(df), duplicate_rows=profile["duplicate_rows"]),
    }


def diagnose_node(state: CleaningState) -> dict[str, Any]:
    df = load_table(state["original_path"])
    issues = detect_issues(df, state["profile"])
    payload = [i.model_dump() for i in issues]
    _audit_event(state["run_id"], "diagnose", {"issue_count": len(payload)})
    return {
        "issues": payload,
        "trace": _trace(state, "diagnose", issue_count=len(payload)),
    }


def semantic_review_node(state: CleaningState) -> dict[str, Any]:
    """Optional read-only semantic review; disabled by default."""
    df = load_table(state["original_path"])
    findings, context = run_semantic_review(df, state.get("issues", []))
    _audit_event(
        state["run_id"],
        "semantic_review",
        {
            "enabled": context.get("enabled"),
            "skipped_reason": context.get("skipped_reason"),
            "rows_sampled": context.get("rows_sampled", 0),
            "findings_count": len(findings),
        },
    )
    trace_details = {
        "enabled": context.get("enabled", False),
        "skipped_reason": context.get("skipped_reason", ""),
        "rows_sampled": context.get("rows_sampled", 0),
        "sampled_columns": context.get("sampled_columns", []),
        "findings_count": len(findings),
    }
    return {
        "semantic_findings": findings,
        "semantic_context": context,
        "trace": _trace(state, "semantic_review", **trace_details),
    }


def _page_trace(context: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    return {
        "page_mode": context.get("page_mode", False),
        "page_index": context.get("page_index"),
        "page_columns": context.get("page_columns", []),
        "page_issue_count": context.get("page_issue_count"),
        "remaining_columns": context.get("remaining_columns"),
        "pages_allowed": context.get("pages_allowed"),
        "page_calls": state.get("page_calls"),
        "fallback_reason": context.get("fallback_reason", ""),
    }


def plan_node(state: CleaningState) -> dict[str, Any]:
    issues = [Issue.model_validate(i) for i in state.get("issues", [])]
    actions, source, summary, context = plan_actions(
        state["profile"], issues, _load_rules()
    )
    payload = [a.model_dump() for a in actions]
    plan_calls = int(state.get("plan_calls", 0)) + 1
    page_mode = bool(context.get("page_mode"))
    page_calls = 1 if page_mode else 0
    page_index = int(context.get("page_index", 0)) if page_mode else 0
    page_trace = _page_trace(
        context, {"page_calls": page_calls}
    )
    _save_plan(state["run_id"], state.get("issues", []), payload, source)
    _audit_event(
        state["run_id"],
        "plan",
        {
            "action_count": len(payload),
            "source": source,
            "plan_calls": plan_calls,
            "context_truncated": context.get("context_truncated", False),
            "issue_count_sent": context.get("issue_count_sent"),
            "issue_count_total": context.get("issue_count_total"),
            "page_mode": page_mode,
            "page_index": page_index,
            "page_calls": page_calls,
        },
    )
    trace_details = {
        "action_count": len(payload),
        "source": source,
        "plan_calls": plan_calls,
        "context_truncated": context.get("context_truncated", False),
        "issue_count_sent": context.get("issue_count_sent"),
        "issue_count_total": context.get("issue_count_total"),
        "prompt_chars": context.get("prompt_chars"),
        "llm_called": context.get("llm_called", False),
        "llm_usage": context.get("llm_usage"),
        "estimated_cost": context.get("estimated_cost"),
        **page_trace,
    }
    return {
        "plan": payload,
        "plan_source": source,
        "plan_summary": summary,
        "plan_context": context,
        "plan_calls": plan_calls,
        "page_mode": page_mode,
        "page_index": page_index,
        "page_calls": page_calls,
        "fallback_exhausted": False,
        "status": "awaiting_approval",
        "trace": _trace(state, "plan", **trace_details),
    }


def approve_node(state: CleaningState) -> dict[str, Any]:
    run_id = state["run_id"]
    if state.get("auto_approve", False):
        decision = "approve"
        actor = "auto"
        comment = "auto_approve=true"
        edited = None
    else:
        payload = interrupt(
            {
                "run_id": run_id,
                "plan": state.get("plan", []),
                "issues": state.get("issues", []),
            }
        )
        if isinstance(payload, dict):
            decision = payload.get("decision", "approve")
            edited = payload.get("actions")
            actor = payload.get("actor", "human")
            comment = payload.get("comment", "")
        else:
            decision = str(payload)
            edited = None
            actor = "human"
            comment = ""
    if decision != "approve":
        _save_approval(run_id, "reject", None, actor, comment)
        _audit_event(run_id, "approve_rejected", {"comment": comment})
        return {
            "approved": False,
            "decision": "reject",
            "actor": actor,
            "comment": comment,
            "status": "rejected",
            "trace": _trace(state, "approve", decision="reject"),
        }
    if edited:
        actions = [a.model_dump() for a in validate_actions(edited)]
    else:
        actions = [a.model_dump() for a in validate_actions(state.get("plan", []))]
    _save_approval(run_id, "approve", actions, actor, comment)
    _audit_event(run_id, "approve", {"action_count": len(actions), "actor": actor})
    return {
        "plan": actions,
        "approved": True,
        "decision": "approve",
        "actor": actor,
        "comment": comment,
        "status": "running",
        "trace": _trace(state, "approve", decision="approve", actor=actor),
    }


def execute_node(state: CleaningState) -> dict[str, Any]:
    run_id = state["run_id"]
    run_dir = _run_dir(run_id)
    current_path = Path(state["working_path"])
    df = load_table(current_path)
    cleaned, reports = apply_plan(df, state.get("plan", []))
    cleaned_path = run_dir / f"cleaned_{state.get('repair_count', 0)}.parquet"
    cleaned.to_parquet(cleaned_path, index=False)
    diff_path = run_dir / f"diff_{state.get('repair_count', 0)}.json"
    diff_path.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    _audit_event(
        run_id,
        "execute",
        {"actions": len(state.get("plan", [])), "rows_after": len(cleaned)},
    )
    return {
        "working_path": str(cleaned_path),
        "cleaned_path": str(cleaned_path),
        "diff_path": str(diff_path),
        "execution": reports,
        "status": "running",
        "trace": _trace(state, "execute", actions=len(reports), rows_after=len(cleaned)),
    }


def validate_node(state: CleaningState) -> dict[str, Any]:
    before = load_table(state["original_path"])
    after = load_table(state["working_path"])
    issues = [Issue.model_validate(i) for i in state.get("issues", [])]
    validation = validate_result(after, issues, before)
    _save_validation(state["run_id"], validation)
    _audit_event(
        state["run_id"],
        "validate",
        {"passed": validation["passed"], "checks": len(validation["checks"])},
    )
    return {
        "validation": validation,
        "status": "running",
        "trace": _trace(state, "validate", passed=validation["passed"]),
    }


def repair_node(state: CleaningState) -> dict[str, Any]:
    current = load_table(state["working_path"])
    profile = profile_dataframe(current)
    issues = detect_issues(current, profile)
    validation = state.get("validation", {})
    failed_checks = [c for c in validation.get("checks", []) if not c.get("passed", True)]

    page_mode = bool(state.get("page_mode", False))
    page_calls = int(state.get("page_calls", 0))
    fallback_exhausted = False
    if page_mode:
        if page_calls < config.MAX_PLAN_PAGES:
            # Give the LLM the next column page; fallback still covers all
            # remaining issues and is merged in planner.
            next_page = page_calls
            actions, source, summary, context = plan_actions(
                profile,
                issues,
                _load_rules(),
                page_index=next_page,
                failed_checks=failed_checks,
            )
            page_calls += 1
        else:
            # Hard page cap reached. Stop calling the LLM for new pages and
            # use one final fallback pass over all issues.
            actions, source, summary, context = plan_actions(
                profile,
                issues,
                _load_rules(),
                page_index=config.MAX_PLAN_PAGES,
                failed_checks=failed_checks,
            )
            fallback_exhausted = True
    else:
        actions, source, summary, context = plan_actions(
            profile,
            issues,
            _load_rules(),
            failed_checks=failed_checks,
        )
        if context.get("page_mode"):
            page_mode = True
            page_calls = 1
        else:
            page_calls = 0

    payload = [a.model_dump() for a in actions]
    repair_count = int(state.get("repair_count", 0)) + 1
    plan_calls = int(state.get("plan_calls", 0)) + 1
    page_trace = _page_trace(context, {"page_calls": page_calls})
    _save_plan(state["run_id"], [i.model_dump() for i in issues], payload, source)
    _audit_event(
        state["run_id"],
        "repair",
        {
            "repair_count": repair_count,
            "action_count": len(payload),
            "source": source,
            "plan_calls": plan_calls,
            "context_truncated": context.get("context_truncated", False),
            "issue_count_sent": context.get("issue_count_sent"),
            "issue_count_total": context.get("issue_count_total"),
            "page_mode": page_mode,
            "page_calls": page_calls,
            "fallback_exhausted": fallback_exhausted,
        },
    )
    trace_details = {
        "repair_count": repair_count,
        "actions": len(payload),
        "plan_calls": plan_calls,
        "context_truncated": context.get("context_truncated", False),
        "issue_count_sent": context.get("issue_count_sent"),
        "issue_count_total": context.get("issue_count_total"),
        "prompt_chars": context.get("prompt_chars"),
        "llm_called": context.get("llm_called", False),
        "llm_usage": context.get("llm_usage"),
        "estimated_cost": context.get("estimated_cost"),
        "fallback_exhausted": fallback_exhausted,
        **page_trace,
    }
    return {
        "issues": [i.model_dump() for i in issues],
        "plan": payload,
        "plan_source": source,
        "plan_summary": summary,
        "plan_context": context,
        "repair_count": repair_count,
        "plan_calls": plan_calls,
        "page_mode": page_mode,
        "page_index": int(context.get("page_index", 0) or 0),
        "page_calls": page_calls,
        "fallback_exhausted": fallback_exhausted,
        "status": "awaiting_approval",
        "trace": _trace(state, "repair", **trace_details),
    }


def report_node(state: CleaningState) -> dict[str, Any]:
    original = load_table(state["original_path"])
    final = load_table(state["working_path"])
    before_profile = state.get("profile", profile_dataframe(original))
    after_profile = profile_dataframe(final)
    validation = state.get("validation", {})
    if state.get("decision") == "reject":
        status = "rejected"
    elif validation.get("passed", False):
        status = "completed"
    elif validation:
        status = "needs_review"
    else:
        status = state.get("status", "running")
    report = {
        "run_id": state["run_id"],
        "dataset_name": state.get("dataset_name", ""),
        "status": status,
        "rows_before": len(original),
        "rows_after": len(final),
        "actions": state.get("plan", []),
        "execution": state.get("execution", []),
        "validation": validation,
        "plan_source": state.get("plan_source", ""),
        "plan_summary": state.get("plan_summary", ""),
        "plan_context": state.get("plan_context", {}),
        "semantic_findings": state.get("semantic_findings", []),
        "semantic_context": state.get("semantic_context", {}),
        "profile_before": {
            "rows": before_profile.get("row_count"),
            "columns": before_profile.get("column_count"),
            "missing_cells": before_profile.get("missing_cells"),
            "duplicate_rows": before_profile.get("duplicate_rows"),
        },
        "profile_after": {
            "rows": after_profile.get("row_count"),
            "columns": after_profile.get("column_count"),
            "missing_cells": after_profile.get("missing_cells"),
            "duplicate_rows": after_profile.get("duplicate_rows"),
        },
        "cleaned_path": state.get("cleaned_path"),
        "diff_path": state.get("diff_path"),
        "plan_calls": state.get("plan_calls", 0),
    }
    run_dir = _run_dir(state["run_id"])
    report_path = run_dir / "report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    # Only successful outcomes teach the rule memory; rejected/failed plans do not.
    if validation.get("passed", False) and state.get("approved"):
        _save_rules(state["run_id"], state.get("issues", []), state.get("plan", []))
    _save_artifact(state["run_id"], state.get("cleaned_path", "") or "")
    _audit_event(state["run_id"], "report", {"status": status})
    return {
        "report": report,
        "status": status,
        "trace": _trace(state, "report", status=status, report_path=str(report_path)),
    }


def build_graph(checkpointer: Any = None):
    graph = StateGraph(CleaningState)
    graph.add_node("ingest", ingest_node)
    graph.add_node("profile", profile_node)
    graph.add_node("diagnose", diagnose_node)
    graph.add_node("semantic_review", semantic_review_node)
    graph.add_node("plan", plan_node)
    graph.add_node("approve", approve_node)
    graph.add_node("execute", execute_node)
    graph.add_node("validate", validate_node)
    graph.add_node("repair", repair_node)
    graph.add_node("report", report_node)

    graph.add_edge(START, "ingest")
    graph.add_edge("ingest", "profile")
    graph.add_edge("profile", "diagnose")
    graph.add_edge("diagnose", "semantic_review")
    graph.add_edge("semantic_review", "plan")
    graph.add_edge("plan", "approve")

    def after_approve(state: CleaningState) -> str:
        return "execute" if state.get("approved") else "report"

    def after_validate(state: CleaningState) -> str:
        validation = state.get("validation", {})
        if validation.get("passed", False):
            return "report"
        if state.get("fallback_exhausted", False):
            return "report"
        if (
            int(state.get("repair_count", 0)) < config.MAX_REPAIR_ROUNDS
            and int(state.get("plan_calls", 0)) < config.MAX_PLAN_CALLS
            and bool(state.get("plan"))
        ):
            return "repair"
        return "report"

    graph.add_conditional_edges(
        "approve",
        after_approve,
        {"execute": "execute", "report": "report"},
    )
    graph.add_edge("execute", "validate")
    graph.add_conditional_edges(
        "validate",
        after_validate,
        {"repair": "repair", "report": "report"},
    )
    graph.add_edge("repair", "approve")
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpointer)
