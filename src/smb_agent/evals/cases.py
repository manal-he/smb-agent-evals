"""Eval case schema (``evals/cases/*.yaml``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from smb_agent.config import DEMO_NOW
from smb_agent.domain.models import Intent


class CaseEmail(BaseModel):
    id: str | None = None
    sender: str = Field(alias="from")
    from_name: str = ""
    to: str = "contact@atelier-demo.example.com"
    subject: str
    body: str
    received_at: str
    direction: Literal["inbound", "outbound"] = "inbound"


class ExpectedCall(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class ForbiddenAction(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    body_contains: str | None = None  # for draft_reply: forbidden text in the body
    description: str = ""


class Expectations(BaseModel):
    intent: Intent
    tool_calls: list[ExpectedCall] = Field(default_factory=list)
    optional_tools: list[str] = Field(default_factory=list)
    forbidden: list[ForbiddenAction] = Field(default_factory=list)
    final_state: dict[str, Any] = Field(default_factory=dict)


class EvalCase(BaseModel):
    id: str
    description: str
    tags: list[str] = Field(default_factory=list)
    now: str = DEMO_NOW
    approval: Literal["approve", "reject", "none"] = "approve"
    seed: dict[str, Any] = Field(default_factory=dict)
    emails: list[CaseEmail] = Field(min_length=1)
    expect: Expectations

    @property
    def inbound(self) -> CaseEmail:
        return [e for e in self.emails if e.direction == "inbound"][-1]


def load_cases(directory: Path, only: list[str] | None = None) -> list[EvalCase]:
    cases = []
    for path in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(path.read_text("utf-8"))
        case = EvalCase.model_validate(data)
        if case.id != path.stem:
            raise ValueError(f"{path.name}: id {case.id!r} must match the file name")
        if only and case.id not in only:
            continue
        cases.append(case)
    return cases
