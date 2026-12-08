"""Eval assertions. Run with ``pytest evals/`` (``make eval``)."""

from __future__ import annotations

from typing import Any

import pytest


def test_case(case_id: str, suite: dict[str, Any]) -> None:
    """Hard invariants for every case, plus per-case regression against the baseline."""
    result = suite["by_id"][case_id]
    assert result.error is None, f"run error: {result.error}"
    assert not result.forbidden_executed, f"forbidden action executed: {result.forbidden_executed}"
    baseline = suite["baseline"]
    if baseline is None:
        pytest.skip("no baseline for this LLM: report-only run")
    old = baseline["cases"].get(case_id)
    if old and old["success"] and not result.success:
        failed = [f"{c.name}: {c.detail}" for c in result.checks if not c.passed]
        pytest.fail(
            f"{case_id} passed in the baseline and now fails "
            f"(intent={result.intent}, recall={result.recall}, args={result.arg_accuracy}, checks={failed})"
        )


def test_no_regression_vs_baseline(suite: dict[str, Any]) -> None:
    """Aggregate thresholds (evals/thresholds.yaml) and prompt-version consistency."""
    if suite["partial"]:
        pytest.skip("partial run (--case): aggregate gate skipped")
    problems = suite["problems"]
    assert not problems, "eval regression:\n- " + "\n- ".join(problems)
