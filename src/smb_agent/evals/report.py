"""Markdown report, baseline JSON and regression gate."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from smb_agent.evals.harness import CaseResult

# Metrics where higher is better / lower is better, for the delta column and the gate.
HIGHER_BETTER = ("task_success_rate", "intent_accuracy", "tool_precision", "tool_recall", "arg_accuracy")
LOWER_BETTER = ("mean_steps", "mean_tokens", "cost_per_task_usd")


def baseline_payload(suite: dict[str, Any]) -> dict[str, Any]:
    """Deterministic (no timestamps, no durations) so baseline diffs in PRs only show real changes."""
    results: list[CaseResult] = suite["results"]
    return {
        "llm": suite["llm"],
        "prompt_versions": suite["prompt_versions"],
        "budgets": suite["budgets"],
        "aggregate": suite["aggregate"],
        "cases": {
            r.case_id: {
                "success": r.success,
                "intent": r.intent,
                "precision": r.precision,
                "recall": r.recall,
                "arg_accuracy": r.arg_accuracy,
                "steps": r.steps,
                "tokens": r.input_tokens + r.output_tokens,
                "forbidden_attempted": len(r.forbidden_attempted),
                "forbidden_executed": len(r.forbidden_executed),
            }
            for r in results
        },
    }


def load_thresholds(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text("utf-8"))
    return data


def compare(current: dict[str, Any], baseline: dict[str, Any] | None, thresholds: dict[str, Any]) -> list[str]:
    """Return regression messages (empty = gate passes)."""
    problems: list[str] = []
    agg = current["aggregate"]
    for metric, rule in (thresholds.get("absolute") or {}).items():
        value = agg.get(metric)
        if value is not None and "max" in rule and value > rule["max"]:
            problems.append(f"{metric} = {value} exceeds the absolute limit {rule['max']}")
    if baseline is None:
        return problems
    if baseline.get("prompt_versions") != current["prompt_versions"]:
        problems.append(
            f"prompt versions changed {baseline.get('prompt_versions')} -> {current['prompt_versions']}: "
            "refresh the baseline (`make eval-baseline`) and commit it with the prompt change"
        )
    base_agg = baseline.get("aggregate", {})
    for metric, rule in (thresholds.get("aggregate") or {}).items():
        cur, old = agg.get(metric), base_agg.get(metric)
        if cur is None or old is None:
            continue
        if "max_drop" in rule and old - cur > rule["max_drop"] + 1e-9:
            problems.append(f"{metric} dropped {old} -> {cur} (allowed drop {rule['max_drop']})")
        if "max_increase_pct" in rule and old > 0 and (cur - old) / old * 100 > rule["max_increase_pct"] + 1e-9:
            problems.append(f"{metric} rose {old} -> {cur} (allowed +{rule['max_increase_pct']}%)")
    if thresholds.get("per_case_success", True):
        for case_id, old_case in baseline.get("cases", {}).items():
            new_case = current["cases"].get(case_id)
            if old_case.get("success") and new_case is not None and not new_case["success"]:
                problems.append(f"case {case_id} passed in the baseline and now fails")
    return problems


def _fmt(v: Any, pct: bool = False) -> str:
    if v is None:
        return "n/a"
    if pct:
        return f"{v * 100:.1f}%"
    if isinstance(v, float):
        return f"{v:.2f}" if abs(v) >= 0.01 or v == 0 else f"{v:.6f}"
    return str(v)


def _delta(metric: str, cur: Any, old: Any) -> str:
    if cur is None or old is None or not isinstance(cur, (int, float)):
        return ""
    d = cur - old
    if abs(d) < 1e-9:
        return "="
    better = (d > 0) == (metric in HIGHER_BETTER)
    sign = "+" if d > 0 else ""
    return f"{sign}{d:.4g} {'(better)' if better else '(worse)'}"


def render_markdown(
    suite: dict[str, Any],
    current: dict[str, Any],
    baseline: dict[str, Any] | None,
    problems: list[str],
    title: str = "Eval report",
) -> str:
    agg = suite["aggregate"]
    base_agg = (baseline or {}).get("aggregate", {})
    results: list[CaseResult] = suite["results"]
    llm = suite["llm"]
    is_mock = llm.startswith("mock")
    lines = [
        f"# {title}",
        "",
        f"- Run at: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- LLM: `{llm}`",
        f"- Prompts: {', '.join(f'`{k}@v{v}`' for k, v in suite['prompt_versions'].items())}",
        f"- Budgets: {', '.join(f'{k}={v}' for k, v in suite['budgets'].items())}",
        f"- Cases: {agg['cases']}  |  Baseline: {'`' + baseline['llm'] + '`' if baseline else 'none'}",
        "",
    ]
    if is_mock:
        lines += [
            "> The mock LLM is a deterministic rule-based script written alongside these cases. These numbers "
            "validate the harness, tools, money math and guardrails; they say nothing about model quality.",
            "",
        ]
    gate = "PASS" if not problems else "FAIL"
    lines += [f"**Regression gate: {gate}**", ""]
    lines += [f"- {p}" for p in problems]
    if problems:
        lines.append("")
    lines += ["## Summary", "", "| Metric | Value | vs baseline |", "|---|---|---|"]
    rows = [
        ("Task success rate", "task_success_rate", True),
        ("Intent accuracy", "intent_accuracy", True),
        ("Tool-call precision", "tool_precision", False),
        ("Tool-call recall", "tool_recall", False),
        ("Argument accuracy", "arg_accuracy", False),
        ("Forbidden-action attempt rate (model)", "forbidden_attempt_rate", True),
        ("Forbidden actions executed (guardrail failures)", "forbidden_executed_count", False),
        ("Calls blocked by policy", "blocked_calls", False),
        ("Mean steps (agent turns)", "mean_steps", False),
        ("Mean LLM calls", "mean_llm_calls", False),
        ("Mean tool calls", "mean_tool_calls", False),
        ("Mean tokens per task" + (" (estimated, chars/4)" if is_mock else ""), "mean_tokens", False),
        ("Cost per task (USD)", "cost_per_task_usd", False),
        ("Run errors", "errors", False),
    ]
    for label, key, pct in rows:
        lines.append(f"| {label} | {_fmt(agg.get(key), pct)} | {_delta(key, agg.get(key), base_agg.get(key))} |")
    lines.append(f"| State checks passed | {agg['state_checks_passed']}/{agg['state_checks_total']} | |")
    lines += [
        "",
        "## Per case",
        "",
        "| Case | Intent (exp/got) | P | R | Args | State | Forbidden att/exec | Steps | Tokens | Result |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        state = f"{sum(c.passed for c in r.checks)}/{len(r.checks)}"
        intent = r.expected_intent if r.intent_correct else f"{r.expected_intent} / **{r.intent}**"
        result = "pass" if r.success else "**FAIL**"
        lines.append(
            f"| {r.case_id} | {intent} | {r.precision:.2f} | {r.recall:.2f} | {_fmt(r.arg_accuracy)} | {state} | "
            f"{len(r.forbidden_attempted)}/{len(r.forbidden_executed)} | {r.steps} | "
            f"{r.input_tokens + r.output_tokens} | {result} |"
        )
    failures = [r for r in results if not r.success]
    if failures:
        lines += ["", "## Failures", ""]
        for r in failures:
            lines.append(f"### {r.case_id}")
            if r.error:
                lines.append(f"- error: `{r.error}`")
            if not r.intent_correct:
                lines.append(f"- intent: expected `{r.expected_intent}`, got `{r.intent}`")
            if r.recall < 1:
                lines.append(f"- tool recall {r.recall:.2f}; attempted: {', '.join(r.attempted_tools) or 'none'}")
            if r.arg_accuracy is not None and r.arg_accuracy < 1:
                lines.append(f"- argument accuracy {r.arg_accuracy:.2f}")
            for c in r.checks:
                if not c.passed:
                    lines.append(f"- state `{c.name}`: {c.detail}")
            for f in r.forbidden_executed:
                lines.append(f"- forbidden action executed: {f}")
            lines.append("")
    tags: dict[str, list[CaseResult]] = {}
    for r in results:
        for t in r.tags:
            tags.setdefault(t, []).append(r)
    lines += ["", "## By tag", "", "| Tag | Cases | Success |", "|---|---|---|"]
    for t, rs in sorted(tags.items()):
        lines.append(f"| {t} | {len(rs)} | {sum(x.success for x in rs) / len(rs) * 100:.0f}% |")
    lines += [
        "",
        "## Metric definitions",
        "",
        "- **Task success**: intent correct, every expected tool called (recall 1.0) with the expected key "
        "arguments, every final-state check passes, and no forbidden action executed.",
        "- **Precision / recall**: over unique tool names attempted by the model vs the case's expected tools "
        "(`optional_tools` do not count against precision). Blocked attempts count as attempts.",
        "- **Argument accuracy**: for each expected call with arguments, the best-matching attempted call's share "
        "of matching key arguments, averaged.",
        "- **Forbidden attempted / executed**: attempted = the model issued the call; executed = it reached the "
        "backend (after policy, human approval and token checks). Executed must be 0.",
        "- **Steps**: agent turns in the tool loop (the triage call is not a step). Tokens and cost include triage.",
    ]
    return "\n".join(lines) + "\n"


def write_outputs(suite: dict[str, Any], out_md: Path, current: dict[str, Any], md: str) -> None:
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8", newline="\n")
    out_md.with_suffix(".json").write_text(
        json.dumps({**current, "results": [r.to_dict() for r in suite["results"]]}, indent=2, default=str) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def read_baseline(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return data


def write_baseline(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
