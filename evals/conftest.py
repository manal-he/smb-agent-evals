"""pytest entry point for the eval suite: ``pytest evals/ [--llm mock] [--update-baseline]``.

The whole suite runs once per session (fixture ``suite``); individual tests then assert on the
results, so a failure names the case and the reason. The markdown report is written to
``evals/reports/<llm>.md`` (or ``--report``) whether tests pass or not.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from smb_agent.config import Settings
from smb_agent.evals.cases import EvalCase, load_cases
from smb_agent.evals.harness import run_suite
from smb_agent.evals.report import (
    baseline_payload,
    compare,
    load_thresholds,
    read_baseline,
    render_markdown,
    write_baseline,
    write_outputs,
)

EVAL_DIR = Path(__file__).resolve().parent


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("evals")
    group.addoption("--llm", default="mock", help="LLM provider for the eval run (default: mock)")
    group.addoption("--update-baseline", action="store_true", help="Write results as the new baseline")
    group.addoption("--report", default=None, help="Markdown report path (default evals/reports/<llm>.md)")
    group.addoption("--case", action="append", default=None, help="Run only this case id (repeatable)")


def _cases(config: pytest.Config) -> list[EvalCase]:
    return load_cases(EVAL_DIR / "cases", config.getoption("--case"))


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "case_id" in metafunc.fixturenames:
        metafunc.parametrize("case_id", [c.id for c in _cases(metafunc.config)])


@pytest.fixture(scope="session")
def suite(request: pytest.FixtureRequest) -> dict[str, Any]:
    config = request.config
    llm = config.getoption("--llm")
    suite = asyncio.run(run_suite(_cases(config), llm, Settings()))
    current = baseline_payload(suite)
    baseline_path = EVAL_DIR / "baselines" / f"{llm}.json"
    update = config.getoption("--update-baseline")
    baseline = None if update else read_baseline(baseline_path)
    partial = bool(config.getoption("--case"))
    problems = [] if partial else compare(current, baseline, load_thresholds(EVAL_DIR / "thresholds.yaml"))
    report = Path(config.getoption("--report") or EVAL_DIR / "reports" / f"{llm}.md")
    write_outputs(suite, report, current, render_markdown(suite, current, baseline, problems, f"Eval report ({llm})"))
    if update and not partial:
        write_baseline(baseline_path, current)
    return {
        "suite": suite,
        "current": current,
        "baseline": baseline,
        "problems": problems,
        "partial": partial,
        "by_id": {r.case_id: r for r in suite["results"]},
    }
