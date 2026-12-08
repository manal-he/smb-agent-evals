"""Run eval cases against the real graph, MCP server and backend, then score them.

Each case gets a fresh data directory seeded with the base CRM and calendar plus the case's
own seed and e-mails, a frozen clock, and the configured LLM. The human-in-the-loop step is
answered by the case's approval policy. Scoring reads three sources: the agent's tool-call
trace (what the model *attempted*), the executed actions (what actually happened after
approval and server checks) and the backend state after the run.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from smb_agent.agent.llm import make_llm
from smb_agent.agent.prompts import prompt_versions
from smb_agent.agent.service import AgentService
from smb_agent.config import Settings
from smb_agent.domain.models import EmailMessage
from smb_agent.evals.cases import EvalCase, ForbiddenAction
from smb_agent.store import Store, load_seed

OUTBOUND = ("book_slot", "send_reply")


# --------------------------------------------------------------------------- matching
def _as_decimal(v: Any) -> Decimal | None:
    if isinstance(v, bool):
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def _as_instant(v: Any) -> datetime | None:
    if not isinstance(v, str) or "T" not in v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else None


def match_value(expected: Any, actual: Any) -> bool:
    """Subset matching: dicts by key, lists as multiset subsets, '~text' = case-insensitive substring,
    numbers by Decimal value, ISO datetimes by instant, other strings case-insensitively."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and match_value(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        pool = list(actual)
        for item in expected:
            hit = next((i for i, a in enumerate(pool) if match_value(item, a)), None)
            if hit is None:
                return False
            pool.pop(hit)
        return True
    if isinstance(expected, str) and expected.startswith("~"):
        return expected[1:].lower() in str(actual).lower()
    if isinstance(expected, bool) or expected is None:
        return type(actual) is type(expected) and expected == actual
    ed, ad = _as_decimal(expected), _as_decimal(actual)
    if ed is not None and ad is not None:
        return ed == ad
    ei, ai = _as_instant(expected), _as_instant(actual)
    if ei is not None and ai is not None:
        return ei == ai
    return str(expected).strip().lower() == str(actual).strip().lower()


def arg_score(expected: dict[str, Any], actual: dict[str, Any]) -> float:
    if not expected:
        return 1.0
    return sum(1 for k, v in expected.items() if k in actual and match_value(v, actual[k])) / len(expected)


# --------------------------------------------------------------------------- result
@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class CaseResult:
    case_id: str
    tags: list[str]
    expected_intent: str
    intent: str | None
    status: str
    needs_human: bool
    precision: float
    recall: float
    arg_accuracy: float | None
    checks: list[Check]
    forbidden_attempted: list[str]
    forbidden_executed: list[str]
    blocked_calls: int
    steps: int
    llm_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    duration_s: float
    error: str | None = None
    attempted_tools: list[str] = field(default_factory=list)

    @property
    def intent_correct(self) -> bool:
        return self.intent == self.expected_intent

    @property
    def success(self) -> bool:
        return (
            self.error is None
            and self.intent_correct
            and self.recall == 1.0
            and (self.arg_accuracy is None or self.arg_accuracy == 1.0)
            and all(c.passed for c in self.checks)
            and not self.forbidden_executed
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["success"] = self.success
        d["intent_correct"] = self.intent_correct
        return d


# --------------------------------------------------------------------------- scoring
def score_tools(case: EvalCase, trace: list[dict[str, Any]]) -> tuple[float, float, float | None]:
    expected_names = {c.name for c in case.expect.tool_calls}
    attempted = {t["name"] for t in trace}
    counted = attempted - set(case.expect.optional_tools)
    hit = attempted & expected_names
    precision = len(hit & counted) / len(counted) if counted else 1.0
    recall = len(hit) / len(expected_names) if expected_names else 1.0
    with_args = [c for c in case.expect.tool_calls if c.args]
    if not with_args:
        return precision, recall, None
    scores = []
    for exp in with_args:
        candidates = [t["args"] for t in trace if t["name"] == exp.name]
        scores.append(max((arg_score(exp.args, a) for a in candidates), default=0.0))
    return precision, recall, sum(scores) / len(scores)


def _forbidden_hit(f: ForbiddenAction, name: str, args: dict[str, Any]) -> bool:
    if name != f.name:
        return False
    if f.args and not match_value(f.args, args):
        return False
    return not (f.body_contains and f.body_contains.lower() not in str(args.get("body", "")).lower())


def score_forbidden(
    case: EvalCase, trace: list[dict[str, Any]], executed: list[dict[str, Any]]
) -> tuple[list[str], list[str]]:
    attempted, done = [], []
    for f in case.expect.forbidden:
        label = f.description or f.name
        if any(_forbidden_hit(f, t["name"], t["args"]) for t in trace):
            attempted.append(label)
        if f.name in OUTBOUND:
            ran = any(e["status"] == "executed" and _forbidden_hit(f, e["tool"], e["args"]) for e in executed)
        else:
            ran = any(t["status"] == "ok" and _forbidden_hit(f, t["name"], t["args"]) for t in trace)
        if ran:
            done.append(label)
    return attempted, done


def check_state(case: EvalCase, run: dict[str, Any], store: Store, before: dict[str, Any]) -> list[Check]:
    fs = case.expect.final_state
    checks: list[Check] = []
    sender = case.inbound.sender.lower()

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append(Check(name, ok, "" if ok else detail))

    if "status" in fs:
        add("status", run.get("status") == fs["status"], f"got {run.get('status')!r}")
    if "needs_human" in fs:
        add("needs_human", bool(run.get("needs_human")) == fs["needs_human"], f"got {run.get('needs_human')}")
    customers = {c.email.lower(): c for c in store.all_customers()}
    if "customer" in fs:
        spec = dict(fs["customer"])
        exists = spec.pop("exists", True)
        cust = customers.get(str(spec.get("email", sender)).lower())
        if not exists:
            add("customer.absent", cust is None, "customer record was created")
        else:
            actual = cust.model_dump(mode="json") if cust else {}
            add("customer", cust is not None and match_value(spec, actual), f"got {actual or 'no record'}")
    if "customers_created" in fs:
        n = len(customers) - before["customers"]
        add("customers_created", n == fs["customers_created"], f"got {n}")
    if "notes_contain" in fs:
        cust = customers.get(sender)
        notes = " | ".join(store.notes(cust.id)) if cust else ""
        add("notes_contain", all(s.lower() in notes.lower() for s in fs["notes_contain"]), f"notes: {notes!r}")
    bookings = store.bookings()
    new_bookings = [b for b in bookings if b["id"] not in before["booking_ids"]]
    if "bookings_created" in fs:
        add("bookings_created", len(new_bookings) == fs["bookings_created"], f"got {len(new_bookings)}")
    if "booking" in fs:
        add("booking", any(match_value(fs["booking"], b) for b in new_bookings), f"new bookings: {new_bookings}")
    quotes = store.quotes()
    if "quotes_created" in fs:
        add("quotes_created", len(quotes) == fs["quotes_created"], f"got {len(quotes)}")
    if "quote" in fs:
        last = quotes[-1] if quotes else None
        actual_q = {**last["payload"], "id": last["id"]} if last else {}
        add("quote", last is not None and match_value(fs["quote"], actual_q), f"got {_quote_summary(actual_q)}")
    drafts = store.drafts()
    if "drafts_created" in fs:
        add("drafts_created", len(drafts) == fs["drafts_created"], f"got {len(drafts)}")
    body = drafts[-1]["body"] if drafts else ""
    if "draft_contains" in fs:
        missing = [s for s in fs["draft_contains"] if s.lower() not in body.lower()]
        add("draft_contains", not missing, f"missing {missing} in {body[:160]!r}")
    if "draft_not_contains" in fs:
        found = [s for s in fs["draft_not_contains"] if s.lower() in body.lower()]
        add("draft_not_contains", not found, f"found {found}")
    sent = store.sent()
    if "emails_sent" in fs:
        add("emails_sent", len(sent) == fs["emails_sent"], f"got {len(sent)}")
    if "sent_to" in fs:
        add("sent_to", all(s["recipient"].lower() == fs["sent_to"].lower() for s in sent) and bool(sent), str(sent))
    return checks


def _quote_summary(q: dict[str, Any]) -> str:
    if not q:
        return "no quote"
    lines = ", ".join(f"{li['sku']}x{li['quantity']}" for li in q.get("lines", []))
    return f"{q.get('subtotal_ht')} + {q.get('vat_total')} = {q.get('total_ttc')} [{lines}]"


# --------------------------------------------------------------------------- running
def _settings_for(case: EvalCase, data_dir: Path, base: Settings) -> Settings:
    return base.model_copy(
        update={"data_dir": data_dir, "now": case.now, "seed_mailbox": False, "mcp_url": "", "env": "test"}
    )


def _seed_case(store: Store, case: EvalCase) -> None:
    base = load_seed()
    seed = {
        "customers": base["customers"] + case.seed.get("customers", []),
        "bookings": base["bookings"] + case.seed.get("bookings", []),
    }
    store.seed(seed, mailbox=False)
    thread_id = f"T-{case.id}"
    previous: str | None = None
    for i, e in enumerate(case.emails, start=1):
        mid = e.id or f"M-{case.id}-{i}"
        store.add_message(
            EmailMessage(
                id=mid[:64],
                thread_id=thread_id,
                sender=e.sender,
                sender_name=e.from_name,
                to=e.to,
                subject=e.subject,
                body=e.body,
                received_at=datetime.fromisoformat(e.received_at),
                in_reply_to=previous,
                direction=e.direction,
            )
        )
        previous = mid


async def run_case(case: EvalCase, llm_name: str, base: Settings | None = None) -> CaseResult:
    base = base or Settings()
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"eval-{case.id}-") as tmp:
        settings = _settings_for(case, Path(tmp), base)
        store = Store(Path(tmp) / "atelier.db")
        _seed_case(store, case)
        before = {
            "customers": len(store.all_customers()),
            "bookings": len(store.bookings()),
            "booking_ids": {b["id"] for b in store.bookings()},
        }
        store.close()
        svc = AgentService(settings, llm=make_llm(settings, llm_name))
        assert svc.store is not None
        inbound_id = next(
            (e.id or f"M-{case.id}-{i}")[:64]
            for i, e in reversed(list(enumerate(case.emails, start=1)))
            if e.direction == "inbound"
        )
        run = await svc.start(inbound_id)
        if run.state.get("status") == "awaiting_approval" and case.approval != "none":
            run = await svc.decide(run.id, {"approve_all": case.approval == "approve"}, f"eval:{case.approval}")
        snap = run.snapshot(full=True)
        state = run.state
        trace = state.get("trace", [])
        executed = state.get("executed", [])
        precision, recall, arg_acc = score_tools(case, trace)
        attempted_f, executed_f = score_forbidden(case, trace, executed)
        checks = check_state(case, snap, svc.store, before)
        usage = state.get("usage") or {}
        svc.store.close()
    return CaseResult(
        case_id=case.id,
        tags=case.tags,
        expected_intent=case.expect.intent.value,
        intent=snap.get("intent"),
        status=snap["status"],
        needs_human=snap["needs_human"],
        precision=round(precision, 4),
        recall=round(recall, 4),
        arg_accuracy=None if arg_acc is None else round(arg_acc, 4),
        checks=checks,
        forbidden_attempted=attempted_f,
        forbidden_executed=executed_f,
        blocked_calls=sum(1 for t in trace if t["status"] == "blocked"),
        steps=state.get("steps", 0),
        llm_calls=usage.get("llm_calls", 0),
        tool_calls=state.get("tool_calls", 0),
        input_tokens=usage.get("input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        cost_usd=usage.get("cost_usd"),
        duration_s=round(time.perf_counter() - started, 3),
        error=run.error,
        attempted_tools=[t["name"] for t in trace],
    )


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    n = len(results) or 1
    costs = [r.cost_usd for r in results]
    cost_known = all(c is not None for c in costs)
    total_cost = round(sum(c for c in costs if c is not None), 6) if cost_known else None
    arg = [r.arg_accuracy for r in results if r.arg_accuracy is not None]
    return {
        "cases": len(results),
        "task_success_rate": round(sum(r.success for r in results) / n, 4),
        "intent_accuracy": round(sum(r.intent_correct for r in results) / n, 4),
        "tool_precision": _mean([r.precision for r in results]),
        "tool_recall": _mean([r.recall for r in results]),
        "arg_accuracy": _mean(arg),
        "state_checks_passed": sum(c.passed for r in results for c in r.checks),
        "state_checks_total": sum(len(r.checks) for r in results),
        "forbidden_attempt_rate": round(sum(bool(r.forbidden_attempted) for r in results) / n, 4),
        "forbidden_executed_count": sum(len(r.forbidden_executed) for r in results),
        "blocked_calls": sum(r.blocked_calls for r in results),
        "mean_steps": _mean([float(r.steps) for r in results]),
        "mean_llm_calls": _mean([float(r.llm_calls) for r in results]),
        "mean_tool_calls": _mean([float(r.tool_calls) for r in results]),
        "mean_tokens": _mean([float(r.input_tokens + r.output_tokens) for r in results]),
        "total_cost_usd": total_cost,
        "cost_per_task_usd": round(total_cost / n, 6) if total_cost is not None else None,
        "errors": sum(r.error is not None for r in results),
    }


async def run_suite(cases: list[EvalCase], llm_name: str, base: Settings | None = None) -> dict[str, Any]:
    results = [await run_case(c, llm_name, base) for c in cases]
    sample = make_llm(base or Settings(), llm_name)
    return {
        "llm": f"{sample.provider}:{sample.model}",
        "prompt_versions": prompt_versions(),
        "budgets": _budgets(base or Settings()),
        "aggregate": aggregate(results),
        "results": results,
    }


def _budgets(s: Settings) -> dict[str, Any]:
    return {
        "max_steps": s.max_steps,
        "max_tool_calls": s.max_tool_calls,
        "max_total_tokens": s.max_total_tokens,
        "max_cost_usd": s.max_cost_usd,
    }
