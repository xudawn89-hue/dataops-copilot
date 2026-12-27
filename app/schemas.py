"""Pydantic request/response and LLM schemas."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Action(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    params: dict[str, Any] = Field(default_factory=dict)
    risk: Literal["low", "medium", "high"] = "low"
    reason: str = ""


class Issue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    column: str | None = None
    type: str
    evidence: str = ""
    severity: Literal["low", "medium", "high"] = "medium"
    suggested_action: Action | None = None


class PlanOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    actions: list[Action] = Field(default_factory=list)
    summary: str = ""


class SemanticFinding(BaseModel):
    model_config = ConfigDict(extra="ignore")

    row: int | None = None
    column: str | None = None
    issue: str
    evidence: str = ""
    severity: Literal["low", "medium", "high"] = "low"
    suggestion: str = ""


class SemanticReviewOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    findings: list[SemanticFinding] = Field(default_factory=list)
    summary: str = ""


class DatasetOut(BaseModel):
    id: str
    name: str
    row_count: int
    columns: list[str]
    sha256: str


class RunCreate(BaseModel):
    dataset_id: str
    auto_approve: bool = False


class ApproveRequest(BaseModel):
    decision: Literal["approve", "reject"] = "approve"
    actions: list[Action] | None = None
    actor: str = "human"
    comment: str = ""


class RuleOut(BaseModel):
    id: str
    issue_type: str
    pattern: str
    action_template: dict[str, Any]
    success_count: int
