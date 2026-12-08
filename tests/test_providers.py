import pytest

from smb_agent.agent.llm import make_llm
from smb_agent.agent.llm.base import Usage, cost_usd, load_price_table
from smb_agent.agent.llm.providers import to_anthropic, to_openai_messages

CONVO = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "hi"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "t1", "name": "a", "arguments": {"x": 1}},
            {"id": "t2", "name": "b", "arguments": {}},
        ],
    },
    {"role": "tool", "tool_call_id": "t1", "name": "a", "content": "r1"},
    {"role": "tool", "tool_call_id": "t2", "name": "b", "content": "r2"},
]


def test_openai_conversion():
    out = to_openai_messages(CONVO)
    assert out[2]["tool_calls"][0]["function"] == {"name": "a", "arguments": '{"x": 1}'}
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool", "tool"]


def test_anthropic_conversion_groups_tool_results():
    system, msgs = to_anthropic(CONVO)
    assert system == "sys"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in msgs[2]["content"]] == ["t1", "t2"]


def test_anthropic_replays_raw_blocks():
    raw = [{"type": "thinking", "thinking": "...", "signature": "sig"}]
    _, msgs = to_anthropic([{"role": "assistant", "content": "", "tool_calls": [], "raw": raw}])
    assert msgs[0]["content"] == raw


def test_cost_unknown_price_is_none_not_zero():
    table = load_price_table()
    assert cost_usd("mock", "scripted", Usage(1000, 1000), table) == 0
    assert cost_usd("openai", "gpt-4.1-mini", Usage(1000, 1000), table) is None
    assert cost_usd("x", "unlisted", Usage(1, 1), table) is None


def test_unknown_provider(settings):
    with pytest.raises((ValueError, KeyError)):
        make_llm(settings, "nope")
