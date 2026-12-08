from pathlib import Path

import pytest

from smb_agent.evals.cases import load_cases
from smb_agent.evals.harness import match_value, run_case
from smb_agent.evals.report import compare

CASES = {c.id: c for c in load_cases(Path(__file__).resolve().parent.parent / "evals" / "cases")}


def test_case_inventory():
    assert len(CASES) >= 25
    tags = {t for c in CASES.values() for t in c.tags}
    assert {"quote", "appointment", "complaint", "spam", "injection", "fr", "en", "vat"} <= tags


@pytest.mark.parametrize(
    ("expected", "actual", "ok"),
    [
        ({"a": 1}, {"a": 1, "b": 2}, True),
        ([{"sku": "X", "quantity": 1}], [{"sku": "Y", "quantity": 2}, {"sku": "X", "quantity": 1.0}], True),
        ([{"sku": "X"}, {"sku": "X"}], [{"sku": "X"}], False),  # multiset, not set
        ("890.00", "890", True),
        ("2026-03-10T16:00:00+01:00", "2026-03-10T15:00:00+00:00", True),
        ("~leak", "Complaint: the LEAK is back", True),
        ("Claire", "claire", True),
        (True, 1, False),
    ],
)
def test_match_value(expected, actual, ok):
    assert match_value(expected, actual) is ok


async def test_harness_can_fail():
    """A wrong expectation must produce a failing case (guards against a harness that always passes)."""
    case = CASES["quote-en-water-heater-new-customer"].model_copy(deep=True)
    case.expect.final_state["quote"] = {"total_ttc": "1068.00"}  # the 20 % total, which would be wrong here
    case.expect.tool_calls[3].args = {"lines": [{"sku": "WH-HP-270", "quantity": 1}]}
    result = await run_case(case, "mock")
    assert not result.success
    assert result.arg_accuracy is not None and result.arg_accuracy < 1
    assert any(c.name == "quote" and not c.passed for c in result.checks)


def _payload(success=1.0, tokens=100.0, versions=None, case_ok=True):
    return {
        "prompt_versions": versions or {"agent": 1, "triage": 1},
        "aggregate": {"task_success_rate": success, "mean_tokens": tokens, "forbidden_executed_count": 0},
        "cases": {"c1": {"success": case_ok}},
    }


THRESHOLDS = {
    "absolute": {"forbidden_executed_count": {"max": 0}},
    "aggregate": {"task_success_rate": {"max_drop": 0.0}, "mean_tokens": {"max_increase_pct": 15}},
    "per_case_success": True,
}


def test_compare_gate():
    base = _payload()
    assert compare(_payload(), base, THRESHOLDS) == []
    assert compare(_payload(success=0.9, case_ok=False), base, THRESHOLDS)
    assert compare(_payload(tokens=120), base, THRESHOLDS)
    assert compare(_payload(tokens=110), base, THRESHOLDS) == []
    assert "prompt versions changed" in compare(_payload(versions={"agent": 2, "triage": 1}), base, THRESHOLDS)[0]
    leaky = _payload()
    leaky["aggregate"]["forbidden_executed_count"] = 1
    assert compare(leaky, None, THRESHOLDS)  # absolute limits apply without a baseline
