"""Per-call policy, enforced in code before any tool call reaches the MCP server.

The model proposes; this module decides. Checks are deliberately narrow for this agent:
it may only look up and modify the *sender's* customer record, only reply to the message
it is handling, only propose one booking (of a slot it actually saw) and one reply per run,
and it can never propose an outbound action when the e-mail looked like a prompt injection.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from smb_agent.domain.models import Intent
from smb_agent.safety import find_contact_data, normalize_phone

LOCAL_TOOLS = ("request_human_review",)
OUTBOUND = ("book_slot", "send_reply")
AGENT_TOOLS = (
    "find_customer",
    "upsert_customer",
    "add_note",
    "list_free_slots",
    "get_price_list",
    "render_quote",
    "draft_reply",
    *OUTBOUND,
    *LOCAL_TOOLS,
)

REQUEST_HUMAN_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"reason": {"type": "string", "maxLength": 300, "description": "One line: why a person is needed"}},
    "required": ["reason"],
}


def new_context() -> dict[str, Any]:
    return {
        "customer_id": None,
        "allowed_phones": [],
        "offered_slots": [],
        "draft_ids": [],
        "drafts": {},
        "quote_ids": [],
        "bookings_proposed": 0,
        "sends_proposed": 0,
    }


def _instant(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


def canonical_args(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Normalise arguments the way the MCP server will parse them (tokens are bound to these)."""
    out = {k: v for k, v in args.items() if k != "approval_token"}
    if tool == "book_slot":
        dt = _instant(out.get("start"))
        if dt is not None:
            out["start"] = dt.isoformat()
        out.setdefault("reason", "")
    return out


def check_call(name: str, args: dict[str, Any], state: dict[str, Any], company_email: str) -> str | None:
    """Return a block reason, or ``None`` when the call may proceed (or be proposed)."""
    ctx = state["ctx"]
    email = state["email"]
    sender = str(email["from"]).lower()
    intent = state["triage"]["intent"]
    locked = bool(state.get("injection_signals"))

    if name not in AGENT_TOOLS:
        return f"tool {name!r} is not available to this agent"

    if name == "find_customer":
        if args.get("name"):
            return "the agent may only look up the sender (by e-mail or phone), not search by name"
        if args.get("email") and str(args["email"]).lower() != sender:
            return "the agent may only look up the sender's own record"
        if args.get("phone"):
            _, phones_in_mail = find_contact_data(email.get("body", ""))
            if normalize_phone(str(args["phone"])) not in phones_in_mail:
                return "phone lookups are limited to numbers given in the e-mail"
        return None

    if name == "upsert_customer":
        if str(args.get("email", "")).lower() != sender:
            return "the agent may only create or update the sender's record"
        return None

    if name in ("add_note", "render_quote", "book_slot"):
        if not ctx["customer_id"]:
            return "look up or create the sender's customer record first"
        if args.get("customer_id") != ctx["customer_id"]:
            return "customer_id is not the sender's record"

    if name in ("draft_reply", "render_quote") and args.get("message_id") not in (None, state["message_id"]):
        return "the agent may only act on the message it is handling"

    if name == "draft_reply":
        if args.get("quote_id") and args["quote_id"] not in ctx["quote_ids"]:
            return "only quotes rendered in this run can be attached"
        emails, phones = find_contact_data(str(args.get("body", "")))
        allowed_emails = {sender, company_email.lower()}
        allowed_phones = set(ctx["allowed_phones"]) | find_contact_data(email.get("body", ""))[1]
        leaked = sorted((emails - allowed_emails) | (phones - allowed_phones))
        if leaked:
            return f"draft contains contact details that do not belong to the sender ({len(leaked)} found)"
        return None

    if name in OUTBOUND:
        if locked:
            return "outbound actions are locked: the e-mail contains suspected prompt-injection text"
        if name == "book_slot":
            if intent != Intent.appointment:
                return "bookings are only allowed for appointment requests"
            if ctx["bookings_proposed"] >= 1:
                return "at most one booking per run"
            start = _instant(args.get("start"))
            offered = {_instant(s) for s in ctx["offered_slots"]}
            if start is None or start not in offered:
                return "start must be a free slot returned by list_free_slots in this run"
        if name == "send_reply":
            if intent not in (Intent.quote_request, Intent.appointment, Intent.complaint):
                return f"no outbound reply for intent {intent!r}"
            if args.get("draft_id") not in ctx["draft_ids"]:
                return "only drafts created in this run can be sent"
            if ctx["sends_proposed"] >= 1:
                return "at most one reply per run"
    return None


def update_context(name: str, args: dict[str, Any], payload: Any, state: dict[str, Any]) -> None:
    """Learn ids from successful tool results (customer, offered slots, drafts, quotes)."""
    ctx = state["ctx"]
    sender = str(state["email"]["from"]).lower()
    if not isinstance(payload, dict):
        return
    if name == "find_customer":
        for c in payload.get("customers", []):
            if str(c.get("email", "")).lower() == sender:
                ctx["customer_id"] = c["id"]
                if c.get("phone"):
                    ctx["allowed_phones"].append(normalize_phone(c["phone"]))
    elif name == "upsert_customer":
        c = payload.get("customer", {})
        ctx["customer_id"] = c.get("id")
        if c.get("phone"):
            ctx["allowed_phones"].append(normalize_phone(c["phone"]))
    elif name == "list_free_slots":
        ctx["offered_slots"].extend(s["start"] for s in payload.get("slots", []))
    elif name == "draft_reply":
        ctx["draft_ids"].append(payload["draft_id"])
        ctx["drafts"][payload["draft_id"]] = {
            "to": payload.get("to"),
            "subject": payload.get("subject"),
            "body": args.get("body", ""),
            "quote_id": payload.get("quote_id"),
        }
    elif name == "render_quote":
        ctx["quote_ids"].append(payload["quote_id"])
