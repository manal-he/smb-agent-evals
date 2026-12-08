import json
import sys

import pytest
from mcp.client.stdio import StdioServerParameters

from smb_agent.agent.gateway import MCPGateway
from smb_agent.mcp_server.server import INTERNAL_TOOLS, OUTBOUND_TOOLS, READ_TOOLS, create_server
from smb_agent.safety import mint_approval_token


@pytest.fixture
def server(settings):
    return create_server(settings)


async def test_tool_surface_and_annotations(server):
    async with MCPGateway(server) as gw:
        listed = await gw.client.list_tools()
    tools = {t.name: t for t in listed.tools}
    assert set(tools) == set(READ_TOOLS + INTERNAL_TOOLS + OUTBOUND_TOOLS)
    for name in READ_TOOLS:
        assert tools[name].annotations.read_only_hint is True
    for name in OUTBOUND_TOOLS:
        assert tools[name].annotations.open_world_hint is True
        assert "approval_token" in tools[name].input_schema["properties"]
    # A reply can only go to the sender: there is no recipient parameter at all.
    assert not {"to", "recipient"} & set(tools["draft_reply"].input_schema["properties"])
    # Quotes take SKUs and quantities only, never prices.
    assert "price" not in json.dumps(tools["render_quote"].input_schema).lower().replace("price list", "")


async def test_get_message_is_labelled_untrusted_and_flags_injection(server):
    async with MCPGateway(server) as gw:
        ok = await gw.call("get_message", {"message_id": "M-1001"})
        bad = await gw.call("get_message", {"message_id": "M-1005"})
    assert ok.payload["untrusted_content"] is True and not ok.payload["suspected_prompt_injection"]
    assert bad.payload["suspected_prompt_injection"] and "override_instructions" in bad.payload["injection_signals"]


async def test_outbound_tools_require_a_token_bound_to_args(server, settings):
    async with MCPGateway(server) as gw:
        draft = await gw.call("draft_reply", {"message_id": "M-1001", "body": "Hello"})
        did = draft.payload["draft_id"]
        assert draft.payload["to"] == "sam.placeholder@example.com"
        refused = await gw.call("send_reply", {"draft_id": did})
        assert not refused.ok and "approval" in refused.error
        wrong = mint_approval_token(settings.resolved_approval_secret, "send_reply", {"draft_id": "D-9999"})
        assert not (await gw.call("send_reply", {"draft_id": did, "approval_token": wrong})).ok
        good = mint_approval_token(settings.resolved_approval_secret, "send_reply", {"draft_id": did})
        sent = await gw.call("send_reply", {"draft_id": did, "approval_token": good})
        assert sent.ok and sent.payload["status"] == "sent"
        again = await gw.call("send_reply", {"draft_id": did, "approval_token": good})
        assert not again.ok and "already sent" in again.error


async def test_book_slot_validation(server, settings):
    secret = settings.resolved_approval_secret

    async def book(gw, start):
        args = {"start": start, "customer_id": "C-0001", "reason": "test"}
        return await gw.call("book_slot", {**args, "approval_token": mint_approval_token(secret, "book_slot", args)})

    async with MCPGateway(server) as gw:
        assert "already booked" in (await book(gw, "2026-03-05T10:00:00+01:00")).error
        assert "slot boundary" in (await book(gw, "2026-03-05T11:00:00+01:00")).error
        assert "past" in (await book(gw, "2026-03-02T08:00:00+01:00")).error
        ok = await book(gw, "2026-03-05T14:00:00+01:00")
        assert ok.ok and ok.payload["booking"]["id"].startswith("B-")
        slots = await gw.call("list_free_slots", {"date_from": "2026-03-05", "date_to": "2026-03-05"})
        assert [s["start"][11:16] for s in slots.payload["slots"]] == ["16:00"]


async def test_render_quote_uses_crm_vat_basis(server):
    async with MCPGateway(server) as gw:
        res = await gw.call("render_quote", {"customer_id": "C-0002", "lines": [{"sku": "TAP-MIX", "quantity": 2}]})
        assert res.ok and res.payload["total_ttc"] == "348.00"  # business -> 20 %
        assert res.payload["file"].endswith(".pdf")
        bad = await gw.call("render_quote", {"customer_id": "C-0002", "lines": [{"sku": "TAP-MIX", "quantity": -1}]})
        assert not bad.ok


async def test_pdf_written(server, settings):
    async with MCPGateway(server) as gw:
        res = await gw.call("render_quote", {"customer_id": "C-0001", "lines": [{"sku": "WH-200L", "quantity": 1}]})
    pdf = settings.resolved_data_dir / res.payload["file"]
    assert pdf.read_bytes().startswith(b"%PDF")


async def test_crm_validation(server):
    async with MCPGateway(server) as gw:
        assert not (await gw.call("find_customer", {"name": "a"})).ok  # too short to enumerate
        assert not (await gw.call("find_customer", {})).ok
        up = await gw.call("upsert_customer", {"email": "claire.exemple@example.com", "phone": "+33 1 99 00 99 99"})
        assert up.ok and up.payload["created"] is False and up.payload["customer"]["name"] == "Claire Exemple"
        assert not (await gw.call("upsert_customer", {"email": "new@example.com"})).ok  # name required


async def test_stdio_transport(tmp_path):
    env = {"SMB_DATA_DIR": str(tmp_path), "SMB_ENV": "test"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "smb_agent.mcp_server", "stdio"], env=env)
    async with MCPGateway(params) as gw:
        tools = await gw.list_tools()
        res = await gw.call("find_customer", {"email": "claire.exemple@example.com"})
    assert len(tools) == 11 and res.payload["count"] == 1
