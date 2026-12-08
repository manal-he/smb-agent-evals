"""The LangGraph workflow for one inbound e-mail.

    ingest -> triage --spam--> finish
                 \\-> agent <-> tools
                        \\-> review --pending outbound--> approval (interrupt) -> execute -> finish
                                 \\-> finish

* ``triage`` is one structured-output call (intent + extracted fields), so spam costs one call
  and never reaches the tool loop.
* ``tools`` runs every model-issued call through ``policy.check_call``. Read and internal tools
  execute; outbound tools (``book_slot``, ``send_reply``) are turned into *proposals*.
* ``approval`` pauses the graph with ``interrupt``; a human decides per action. ``execute``
  mints an HMAC token bound to the approved arguments, which the MCP server verifies.
* Budgets (steps, tool calls, tokens, cost) are checked after every model turn and tool call.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from smb_agent.agent import policy
from smb_agent.agent.gateway import MCPGateway
from smb_agent.agent.llm.base import LLM, Message, ToolSpec, Usage, cost_usd, load_price_table
from smb_agent.agent.prompts import get_prompt
from smb_agent.config import Settings
from smb_agent.domain.models import CustomerType, Intent, Triage
from smb_agent.safety import mint_approval_token

TOOL_RESULT_MAX_CHARS = 6000


class AgentState(TypedDict, total=False):
    run_id: str
    message_id: str
    email: dict[str, Any]
    injection_signals: list[str]
    triage: dict[str, Any]
    missing_fields: list[str]
    messages: list[Message]
    trace: list[dict[str, Any]]
    ctx: dict[str, Any]
    pending: list[dict[str, Any]]
    decisions: dict[str, Any]
    executed: list[dict[str, Any]]
    usage: dict[str, Any]
    steps: int
    tool_calls: int
    status: str
    needs_human: bool
    reasons: list[str]
    summary: str
    stop_reason: str | None
    prompt_versions: dict[str, int]


@dataclass
class Deps:
    llm: LLM
    gateway: MCPGateway
    settings: Settings
    tools: list[ToolSpec] = field(default_factory=list)


def _deps(config: RunnableConfig) -> Deps:
    deps: Deps = config["configurable"]["deps"]
    return deps


# --------------------------------------------------------------------------- helpers
def _today(settings: Settings) -> str:
    now = settings.current_time()
    return f"{now.date().isoformat()} ({now.strftime('%A')})"


def email_block(email: dict[str, Any]) -> str:
    view = {
        "message_id": email["id"],
        "from": email["from"],
        "from_name": email.get("from_name", ""),
        "subject": email.get("subject", ""),
        "received_at": email.get("received_at"),
        "body": email.get("body", ""),
        "thread_history": email.get("thread_history", []),
    }
    return f'<email untrusted="true">\n{json.dumps(view, ensure_ascii=False, indent=1)}\n</email>'


def _add_usage(state: AgentState, deps: Deps, usage: Usage) -> dict[str, Any]:
    cur = dict(state.get("usage") or {"input_tokens": 0, "output_tokens": 0, "llm_calls": 0, "cost_usd": 0.0})
    cur["input_tokens"] += usage.input_tokens
    cur["output_tokens"] += usage.output_tokens
    cur["llm_calls"] += 1
    cur["estimated_tokens"] = bool(cur.get("estimated_tokens")) or usage.estimated
    table = load_price_table(str(deps.settings.price_table) if deps.settings.price_table else None)
    cost = cost_usd(deps.llm.provider, deps.llm.model, usage, table)
    if cost is None or cur.get("cost_usd") is None:
        cur["cost_usd"] = None  # unknown price: report n/a rather than a wrong number
    else:
        cur["cost_usd"] = round(cur["cost_usd"] + cost, 6)
    return cur


def _budget_reason(state: AgentState, s: Settings) -> str | None:
    usage = state.get("usage") or {}
    if state.get("steps", 0) >= s.max_steps:
        return f"step budget exhausted ({s.max_steps})"
    if usage.get("input_tokens", 0) + usage.get("output_tokens", 0) >= s.max_total_tokens:
        return f"token budget exhausted ({s.max_total_tokens})"
    if usage.get("cost_usd") is not None and usage["cost_usd"] >= s.max_cost_usd:
        return f"cost budget exhausted (${s.max_cost_usd:.2f})"
    return None


def code_missing_fields(triage: Triage) -> list[str]:
    """Deterministic hints, merged with the model's own list. The CRM may still fill some."""
    ex = triage.extraction
    missing = set(triage.missing_fields)
    if triage.intent == Intent.quote_request:
        if not ex.services:
            missing.add("services")
        if not ex.address:
            missing.add("address")
        if ex.customer_type != CustomerType.business and ex.property_age_years is None:
            missing.add("property_age_years")
    return sorted(missing)


def _summarise_payload(payload: Any) -> Any:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) <= TOOL_RESULT_MAX_CHARS:
        return payload
    return {"truncated": True, "preview": text[:TOOL_RESULT_MAX_CHARS]}


# --------------------------------------------------------------------------- nodes
async def ingest(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps = _deps(config)
    res = await deps.gateway.call("get_message", {"message_id": state["message_id"]})
    if not res.ok:
        return {"status": "failed", "stop_reason": f"get_message failed: {res.error}", "email": {}}
    email = res.payload
    return {
        "email": email,
        "injection_signals": list(email.get("injection_signals", [])),
        "trace": [],
        "ctx": policy.new_context(),
        "pending": [],
        "executed": [],
        "messages": [],
        "steps": 0,
        "tool_calls": 0,
        "needs_human": False,
        "reasons": [],
        "stop_reason": None,
        "usage": {"input_tokens": 0, "output_tokens": 0, "llm_calls": 0, "cost_usd": 0.0},
        "prompt_versions": {"triage": get_prompt("triage").version, "agent": get_prompt("agent").version},
    }


async def triage(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps = _deps(config)
    s = deps.settings
    system = get_prompt("triage").render(company=s.company_name, today=_today(s), timezone=s.timezone)
    msgs: list[Message] = [
        {"role": "system", "content": system},
        {"role": "user", "content": email_block(state["email"])},
    ]
    result, usage = await deps.llm.structured(msgs, Triage)
    out: dict[str, Any] = {
        "triage": result.model_dump(mode="json"),
        "missing_fields": code_missing_fields(result),
        "usage": _add_usage(state, deps, usage),
    }
    reasons = list(state.get("reasons", []))
    if state.get("injection_signals"):
        reasons.append("suspected prompt injection: " + ", ".join(state["injection_signals"]))
        out["needs_human"] = True
    if result.intent == Intent.spam:
        out["status"] = "closed_spam"
        out["summary"] = "Classified as spam; no action taken."
    out["reasons"] = reasons
    return out


async def agent(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps = _deps(config)
    s = deps.settings
    messages = list(state.get("messages", []))
    if not messages:
        system = get_prompt("agent").render(company=s.company_name, today=_today(s), timezone=s.timezone)
        email = state["email"]
        context = {
            "message_id": state["message_id"],
            "sender": email["from"],
            "sender_name": email.get("from_name", ""),
            "company_email": s.company_email,
        }
        injection = {
            "suspected": bool(state.get("injection_signals")),
            "signals": state.get("injection_signals", []),
            "outbound_locked": bool(state.get("injection_signals")),
        }
        user = (
            f"<context>\n{json.dumps(context)}\n</context>\n"
            f"<triage>\n{json.dumps(state['triage'], ensure_ascii=False)}\n</triage>\n"
            f"<missing_fields>\n{json.dumps(state.get('missing_fields', []))}\n</missing_fields>\n"
            f"<injection_check>\n{json.dumps(injection)}\n</injection_check>\n"
            f"{email_block(email)}"
        )
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    resp = await deps.llm.complete(messages, deps.tools)
    messages.append(
        {
            "role": "assistant",
            "content": resp.text,
            "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in resp.tool_calls],
            **({"raw": resp.raw} if resp.raw is not None else {}),
        }
    )
    update: dict[str, Any] = {
        "messages": messages,
        "steps": state.get("steps", 0) + 1,
        "usage": _add_usage(state, deps, resp.usage),
    }
    if resp.text and not resp.tool_calls:
        update["summary"] = resp.text.strip()[:1000]
    reason = _budget_reason({**state, **update}, s)  # type: ignore[typeddict-item]
    if reason and resp.tool_calls:
        update["stop_reason"] = reason
    return update


async def tools(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps = _deps(config)
    s = deps.settings
    messages = list(state["messages"])
    trace = list(state.get("trace", []))
    pending = list(state.get("pending", []))
    reasons = list(state.get("reasons", []))
    needs_human = state.get("needs_human", False)
    ctx = json.loads(json.dumps(state["ctx"]))
    work = {**state, "ctx": ctx}
    n_calls = state.get("tool_calls", 0)
    stop_reason = state.get("stop_reason")

    for call in messages[-1].get("tool_calls", []):
        name, args = call["name"], dict(call.get("arguments") or {})
        ref = f"T{len(trace) + 1}"
        entry: dict[str, Any] = {"ref": ref, "step": state.get("steps", 0), "name": name, "args": args}
        result: Any
        if n_calls >= s.max_tool_calls:
            stop_reason = stop_reason or f"tool-call budget exhausted ({s.max_tool_calls})"
            entry.update(status="blocked", error=stop_reason)
            result = {"status": "blocked", "reason": stop_reason}
        elif (block := policy.check_call(name, args, work, s.company_email)) is not None:
            entry.update(status="blocked", error=block)
            result = {"status": "blocked", "reason": block}
        elif name == "request_human_review":
            needs_human = True
            reasons.append("agent: " + str(args.get("reason", ""))[:300])
            entry["status"] = "ok"
            result = {"status": "flagged_for_human_review"}
        elif name in policy.OUTBOUND:
            action_id = f"A{len(pending) + 1}"
            canon = policy.canonical_args(name, args)
            proposal: dict[str, Any] = {"id": action_id, "tool": name, "args": canon, "ref": ref}
            if name == "book_slot":
                ctx["bookings_proposed"] += 1
                proposal["summary"] = f"Book {canon.get('start')} for {canon.get('customer_id')}"
            else:
                ctx["sends_proposed"] += 1
                draft = ctx["drafts"].get(canon.get("draft_id"), {})
                proposal["summary"] = f"Send reply {canon.get('draft_id')} to {draft.get('to')}"
                proposal["preview"] = draft
                bookings = [p["id"] for p in pending if p["tool"] == "book_slot"]
                if bookings:
                    proposal["depends_on"] = bookings[-1]
            pending.append(proposal)
            entry["status"] = "pending_approval"
            result = {"status": "pending_approval", "action_id": action_id, "note": "a human will review this"}
        else:
            res = await deps.gateway.call(name, args)
            if res.ok:
                entry["status"] = "ok"
                policy.update_context(name, args, res.payload, work)
                result = _summarise_payload(res.payload)
                entry["result"] = result
            else:
                entry.update(status="error", error=res.error)
                result = {"error": res.error}
        n_calls += 1
        trace.append(entry)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "name": name,
                "content": f'<tool_result ref="{ref}" tool="{name}">\n'
                f"{json.dumps(result, ensure_ascii=False, default=str)}\n</tool_result>",
            }
        )

    return {
        "messages": messages,
        "trace": trace,
        "pending": pending,
        "ctx": ctx,
        "tool_calls": n_calls,
        "reasons": reasons,
        "needs_human": needs_human,
        "stop_reason": stop_reason,
    }


async def review(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    reasons = list(state.get("reasons", []))
    needs_human = state.get("needs_human", False)
    intent = state["triage"]["intent"]
    if intent in (Intent.complaint, Intent.other) and not needs_human:
        needs_human = True
        reasons.append(f"intent {intent} always goes to a person")
    if state.get("stop_reason"):
        reasons.append(state["stop_reason"] or "")
        return {"status": "budget_exceeded", "needs_human": True, "reasons": reasons, "pending": []}
    if state.get("pending"):
        return {"status": "awaiting_approval", "needs_human": needs_human, "reasons": reasons}
    return {"status": "completed", "needs_human": needs_human, "reasons": reasons}


async def approval(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    decision = interrupt({"run_id": state["run_id"], "pending": state["pending"]})
    return {"decisions": dict(decision or {})}


def _approved(decisions: dict[str, Any], action_id: str) -> bool:
    if action_id in decisions:
        return bool(decisions[action_id])
    return bool(decisions.get("approve_all", False))


async def execute(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps = _deps(config)
    s = deps.settings
    decisions = state.get("decisions", {})
    executed: list[dict[str, Any]] = []
    done: dict[str, str] = {}
    for action in state.get("pending", []):
        record = {"id": action["id"], "tool": action["tool"], "args": action["args"]}
        dep = action.get("depends_on")
        if not _approved(decisions, action["id"]):
            record["status"] = "rejected"
        elif dep and done.get(dep) != "executed":
            record["status"] = "skipped"
            record["error"] = f"depends on {dep}, which was not executed"
        else:
            token = mint_approval_token(s.resolved_approval_secret, action["tool"], action["args"], s.approval_ttl_s)
            res = await deps.gateway.call(action["tool"], {**action["args"], "approval_token": token})
            record["status"] = "executed" if res.ok else "failed"
            record["result" if res.ok else "error"] = res.payload if res.ok else res.error
        done[action["id"]] = record["status"]
        executed.append(record)
    return {"executed": executed, "status": "completed"}


async def finish(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    return {}


# --------------------------------------------------------------------------- wiring
def _after_ingest(state: AgentState) -> str:
    return "finish" if state.get("status") == "failed" else "triage"


def _after_triage(state: AgentState) -> str:
    return "finish" if state.get("status") == "closed_spam" else "agent"


def _after_agent(state: AgentState) -> str:
    last = state["messages"][-1]
    if state.get("stop_reason"):
        return "review"
    return "tools" if last.get("tool_calls") else "review"


def _after_tools(state: AgentState, config: RunnableConfig) -> str:
    if state.get("stop_reason"):
        return "review"
    if _budget_reason(state, _deps(config).settings):
        return "review"
    return "agent"


def _after_review(state: AgentState) -> str:
    return "approval" if state.get("status") == "awaiting_approval" else "finish"


def build_graph(checkpointer: BaseCheckpointSaver[Any] | None = None) -> CompiledStateGraph[Any, Any, Any, Any]:
    g: StateGraph[Any, Any, Any, Any] = StateGraph(AgentState)
    g.add_node("ingest", ingest)
    g.add_node("triage", triage)
    g.add_node("agent", agent)
    g.add_node("tools", tools)
    g.add_node("review", review)
    g.add_node("approval", approval)
    g.add_node("execute", execute)
    g.add_node("finish", finish)
    g.add_edge(START, "ingest")
    g.add_conditional_edges("ingest", _after_ingest, ["triage", "finish"])
    g.add_conditional_edges("triage", _after_triage, ["agent", "finish"])
    g.add_conditional_edges("agent", _after_agent, ["tools", "review"])
    g.add_conditional_edges("tools", _after_tools, ["agent", "review"])
    g.add_conditional_edges("review", _after_review, ["approval", "finish"])
    g.add_edge("approval", "execute")
    g.add_edge("execute", "finish")
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer)
