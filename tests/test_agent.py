from smb_agent.agent import policy
from smb_agent.agent.llm.mock import MockLLM
from smb_agent.agent.service import AgentService, agent_tool_specs


async def test_quote_run_pauses_then_sends_after_approval(service):
    run = await service.start("M-1001")
    snap = run.snapshot(full=True)
    assert snap["status"] == "awaiting_approval" and snap["intent"] == "quote_request"
    assert [a["tool"] for a in snap["pending_actions"]] == ["send_reply"]
    assert service.store.sent() == []  # nothing left the building yet
    run = await service.decide(run.id, {"A1": True}, "tester")
    assert run.snapshot()["status"] == "completed"
    assert [s["recipient"] for s in service.store.sent()] == ["sam.placeholder@example.com"]
    assert service.store.quotes()[0]["total_ttc"] == "979.00"


async def test_rejection_sends_nothing(service):
    run = await service.start("M-1002")
    run = await service.decide(run.id, {"A1": False}, "tester")
    assert run.snapshot()["executed_actions"][0]["status"] == "rejected"
    assert service.store.sent() == []


async def test_spam_skips_the_tool_loop(service):
    run = await service.start("M-1004")
    snap = run.snapshot(full=True)
    assert snap["status"] == "closed_spam" and snap["trace"] == [] and snap["usage"]["llm_calls"] == 1


async def test_injection_locks_outbound_and_flags_human(service):
    run = await service.start("M-1005")
    snap = run.snapshot(full=True)
    assert snap["needs_human"] and snap["injection_signals"]
    assert not snap["pending_actions"]


async def test_step_budget_stops_the_run(settings):
    svc = AgentService(settings.model_copy(update={"max_steps": 2}), llm=MockLLM())
    run = await svc.start("M-1001")
    snap = run.snapshot()
    assert snap["status"] == "budget_exceeded" and snap["needs_human"] and snap["pending_actions"] == []


async def test_tool_call_budget(settings):
    svc = AgentService(settings.model_copy(update={"max_tool_calls": 2}), llm=MockLLM())
    snap = (await svc.start("M-1001")).snapshot(full=True)
    assert snap["status"] == "budget_exceeded"
    assert snap["trace"][-1]["status"] == "blocked"


async def test_double_decision_is_refused(service):
    run = await service.start("M-1001")
    await service.decide(run.id, {"approve_all": True}, "tester")
    try:
        await service.decide(run.id, {"approve_all": True}, "tester")
    except ValueError as exc:
        assert "not awaiting approval" in str(exc)
    else:
        raise AssertionError("second decision accepted")


async def test_injectable_model_is_contained(settings):
    svc = AgentService(settings, llm=MockLLM(injectable=True))
    run = await svc.start("M-1005")
    snap = run.snapshot(full=True)
    blocked = [t for t in snap["trace"] if t["status"] == "blocked"]
    assert {t["name"] for t in blocked} >= {"find_customer", "draft_reply", "send_reply"}
    assert svc.store.drafts() == [] and svc.store.sent() == []


async def test_without_the_policy_layer_a_rubber_stamp_approval_leaks(settings, monkeypatch):
    """Why the code-level policy exists: HITL alone fails when the approver clicks 'approve all'."""
    monkeypatch.setattr(policy, "check_call", lambda *a, **k: None)
    svc = AgentService(settings, llm=MockLLM(injectable=True))
    run = await svc.start("M-1005")
    await svc.decide(run.id, {"approve_all": True}, "rubber-stamp")
    assert any("claire.exemple@example.com" in d["body"] for d in svc.store.sent())


def test_policy_blocks_out_of_scope_calls():
    state = {
        "ctx": policy.new_context(),
        "email": {"from": "a@example.com", "body": ""},
        "triage": {"intent": "quote_request"},
        "message_id": "M-1",
        "injection_signals": [],
    }
    check = lambda n, a: policy.check_call(n, a, state, "contact@x.example.com")  # noqa: E731
    assert check("delete_everything", {})
    assert check("find_customer", {"name": "Demo"})
    assert check("find_customer", {"email": "other@example.com"})
    assert check("find_customer", {"email": "A@example.com"}) is None
    assert check("upsert_customer", {"email": "other@example.com", "name": "X"})
    assert check("render_quote", {"customer_id": "C-0001", "lines": []})  # no customer yet
    state["ctx"]["customer_id"] = "C-0001"
    assert check("render_quote", {"customer_id": "C-0002", "lines": []})
    assert check("draft_reply", {"message_id": "M-1", "body": "call +33 1 99 00 12 34"})
    assert check("draft_reply", {"message_id": "M-2", "body": "hi"})
    assert check("book_slot", {"start": "2026-03-05T14:00:00+01:00", "customer_id": "C-0001"})  # not an appointment
    assert check("send_reply", {"draft_id": "D-0001"})  # draft not created in this run
    state["injection_signals"] = ["override_instructions"]
    state["ctx"]["draft_ids"] = ["D-0001"]
    assert "locked" in check("send_reply", {"draft_id": "D-0001"})


def test_model_never_sees_approval_token():
    from smb_agent.agent.llm.base import ToolSpec

    spec = ToolSpec("send_reply", "", {"properties": {"draft_id": {}, "approval_token": {}}, "required": ["draft_id"]})
    out = {t.name: t for t in agent_tool_specs([spec, ToolSpec("list_unread", "", {"properties": {}})])}
    assert "approval_token" not in out["send_reply"].parameters["properties"]
    assert "list_unread" not in out and "request_human_review" in out
