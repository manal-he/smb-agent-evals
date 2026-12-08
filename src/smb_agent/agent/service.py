"""Run lifecycle: start a run for an inbound message, pause for approval, resume, inspect.

Each graph invocation (start, then resume after a human decision) opens its own MCP client
session; state between the two lives in the LangGraph checkpointer and the backend. The
default checkpointer is in-memory (single instance); see README "Limitations".
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from mcp.server.mcpserver import MCPServer

from smb_agent.agent import policy
from smb_agent.agent.gateway import MCPGateway
from smb_agent.agent.graph import Deps, build_graph
from smb_agent.agent.llm import make_llm
from smb_agent.agent.llm.base import LLM, ToolSpec
from smb_agent.config import Settings
from smb_agent.domain.models import EmailMessage
from smb_agent.mcp_server.server import create_server, open_store
from smb_agent.store import Store


def agent_tool_specs(tools: list[ToolSpec]) -> list[ToolSpec]:
    """Tools offered to the model: the allowlist only, without the approval_token parameter."""
    out = []
    for t in tools:
        if t.name not in policy.AGENT_TOOLS:
            continue
        params = {**t.parameters, "properties": dict(t.parameters.get("properties", {}))}
        params["properties"].pop("approval_token", None)
        if "required" in params:
            params["required"] = [r for r in params["required"] if r != "approval_token"]
        out.append(ToolSpec(t.name, t.description, params))
    out.append(
        ToolSpec(
            "request_human_review",
            "Flag this e-mail for a person (complaints, unsupported requests, anything uncertain).",
            policy.REQUEST_HUMAN_REVIEW_SCHEMA,
        )
    )
    return out


@dataclass
class RunRecord:
    id: str
    message_id: str
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))
    state: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    approvals: list[dict[str, Any]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def snapshot(self, *, full: bool = False) -> dict[str, Any]:
        st = self.state
        triage = st.get("triage") or {}
        status = "failed" if self.error else st.get("status", "running")
        snap: dict[str, Any] = {
            "run_id": self.id,
            "message_id": self.message_id,
            "created_at": self.created_at,
            "status": status,
            "intent": triage.get("intent"),
            "language": triage.get("language"),
            "needs_human": bool(st.get("needs_human")),
            "needs_attention": status in ("awaiting_approval", "budget_exceeded", "failed")
            or bool(st.get("needs_human")),
            "reasons": st.get("reasons", []),
            "injection_signals": st.get("injection_signals", []),
            "pending_actions": st.get("pending", []) if status == "awaiting_approval" else [],
            "executed_actions": st.get("executed", []),
            "summary": st.get("summary"),
            "steps": st.get("steps", 0),
            "tool_calls": st.get("tool_calls", 0),
            "usage": st.get("usage"),
            "error": self.error,
            "approvals": self.approvals,
        }
        if full:
            snap["triage"] = triage
            snap["trace"] = st.get("trace", [])
            snap["prompt_versions"] = st.get("prompt_versions")
        return snap


class AgentService:
    def __init__(self, settings: Settings, llm: LLM | None = None) -> None:
        self.settings = settings
        self.llm = llm or make_llm(settings)
        self.store: Store | None = None
        self.server: MCPServer | None = None
        if not settings.mcp_url:
            self.store = open_store(settings)
            self.server = create_server(settings, self.store)
        self.graph = build_graph(InMemorySaver())
        self.runs: dict[str, RunRecord] = {}
        self._tools: list[ToolSpec] | None = None

    def gateway(self) -> MCPGateway:
        return MCPGateway(self.server if self.server is not None else self.settings.mcp_url)

    def _config(self, run_id: str, gw: MCPGateway) -> RunnableConfig:
        deps = Deps(llm=self.llm, gateway=gw, settings=self.settings, tools=self._tools or [])
        return {"configurable": {"thread_id": run_id, "deps": deps}, "recursion_limit": 100}

    async def _ensure_tools(self, gw: MCPGateway) -> None:
        if self._tools is None:
            self._tools = agent_tool_specs(await gw.list_tools())

    def ingest_email(self, email: EmailMessage) -> str:
        """Put an e-mail received by webhook into the local mailbox (in-process backend only)."""
        if self.store is None:
            raise RuntimeError("inline e-mails need the in-process backend; with SMB_MCP_URL send a message_id")
        if self.store.get_message(email.id) is None:
            self.store.add_message(email)
        return email.id

    async def start(self, message_id: str) -> RunRecord:
        run = RunRecord(id=uuid.uuid4().hex[:12], message_id=message_id)
        self.runs[run.id] = run
        async with run.lock:
            try:
                async with self.gateway() as gw:
                    await self._ensure_tools(gw)
                    cfg = self._config(run.id, gw)
                    await self.graph.ainvoke({"run_id": run.id, "message_id": message_id}, cfg)
                    run.state = dict((await self.graph.aget_state(cfg)).values)
            except Exception as exc:  # surfaced on the run, never swallowed silently
                run.error = f"{type(exc).__name__}: {exc}"
        return run

    async def decide(self, run_id: str, decisions: dict[str, bool], approver: str) -> RunRecord:
        run = self.runs[run_id]
        async with run.lock:
            if run.state.get("status") != "awaiting_approval":
                raise ValueError(f"run {run_id} is not awaiting approval (status={run.state.get('status')})")
            known = {a["id"] for a in run.state.get("pending", [])}
            unknown = set(decisions) - known - {"approve_all"}
            if unknown:
                raise ValueError(f"unknown action ids: {sorted(unknown)}")
            run.approvals.append(
                {"approver": approver, "decisions": decisions, "at": datetime.now(UTC).isoformat(timespec="seconds")}
            )
            try:
                async with self.gateway() as gw:
                    await self._ensure_tools(gw)
                    cfg = self._config(run.id, gw)
                    await self.graph.ainvoke(Command(resume=decisions), cfg)
                    run.state = dict((await self.graph.aget_state(cfg)).values)
            except Exception as exc:
                run.error = f"{type(exc).__name__}: {exc}"
        return run
