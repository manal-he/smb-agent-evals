"""``smb-agent`` command line: serve, mcp, run, eval, prompts."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import typer
from rich.console import Console

from smb_agent.config import get_settings

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Back-office agent for a small business.")
prompts_app = typer.Typer(no_args_is_help=True, help="Versioned prompt files.")
app.add_typer(prompts_app, name="prompts")
console = Console()

REPO = Path.cwd()


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8080) -> None:
    """Run the FastAPI service (webhook, approvals, runs, demo UI)."""
    import uvicorn

    uvicorn.run("smb_agent.api.app:create_app", factory=True, host=host, port=port)


@app.command()
def mcp(
    transport: str = typer.Option("stdio", help="stdio | http"),
    host: str = "127.0.0.1",
    port: int = 8765,
) -> None:
    """Run the MCP server (stdio for desktop clients, streamable HTTP at /mcp)."""
    from smb_agent.mcp_server.__main__ import main

    main([transport, "--host", host, "--port", str(port)])


@app.command()
def run(
    message_id: str = typer.Argument(..., help="Message id in the mailbox, e.g. M-1001"),
    llm: str = typer.Option(None, help="Override SMB_LLM_PROVIDER"),
    approve: bool = typer.Option(False, help="Approve all proposed outbound actions"),
) -> None:
    """Process one mailbox message end to end and print the run."""
    from smb_agent.agent.llm import make_llm
    from smb_agent.agent.service import AgentService

    settings = get_settings()
    svc = AgentService(settings, llm=make_llm(settings, llm) if llm else None)

    async def go() -> dict[str, object]:
        rec = await svc.start(message_id)
        if approve and rec.state.get("status") == "awaiting_approval":
            rec = await svc.decide(rec.id, {"approve_all": True}, "cli")
        return rec.snapshot(full=True)

    console.print_json(json.dumps(asyncio.run(go()), default=str))


@app.command("eval")
def eval_cmd(
    llm: str = typer.Option("mock", help="mock | mock-injectable | openai | anthropic | gemini | vertex | mistral"),
    cases_dir: Path = typer.Option(Path("evals/cases")),
    baseline: Path = typer.Option(None, help="Baseline JSON (default evals/baselines/<llm>.json)"),
    thresholds: Path = typer.Option(Path("evals/thresholds.yaml")),
    out: Path = typer.Option(None, help="Markdown report path (default evals/reports/<llm>.md)"),
    update_baseline: bool = typer.Option(False, help="Write the current results as the new baseline"),
    case: list[str] = typer.Option(None, help="Run only these case ids"),
) -> None:
    """Run the eval suite, write a markdown report, gate on regressions vs the baseline."""
    from smb_agent.evals.cases import load_cases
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

    baseline = baseline or Path(f"evals/baselines/{llm}.json")
    out = out or Path(f"evals/reports/{llm}.md")
    cases = load_cases(cases_dir, case or None)
    suite = asyncio.run(run_suite(cases, llm, get_settings()))
    current = baseline_payload(suite)
    base = None if update_baseline else read_baseline(baseline)
    problems = compare(current, base, load_thresholds(thresholds)) if not case else []
    md = render_markdown(suite, current, base, problems, title=f"Eval report ({llm})")
    write_outputs(suite, out, current, md)
    if update_baseline:
        write_baseline(baseline, current)
        console.print(f"[green]baseline written[/] {baseline}")
    agg = suite["aggregate"]
    console.print(
        f"{agg['cases']} cases | success {agg['task_success_rate']:.0%} | P {agg['tool_precision']:.2f} "
        f"R {agg['tool_recall']:.2f} | forbidden executed {agg['forbidden_executed_count']} | report {out}"
    )
    for p in problems:
        console.print(f"[red]REGRESSION[/] {p}")
    raise typer.Exit(1 if problems else 0)


@prompts_app.command("check")
def prompts_check() -> None:
    """Fail if a prompt changed without a version bump or the lock file is stale."""
    from smb_agent.agent.prompts import load_prompts, lock_problems

    problems = lock_problems()
    for name, prompt in load_prompts().items():
        console.print(f"{name}: v{prompt.version} {prompt.sha256[:12]}")
    for problem in problems:
        console.print(f"[red]{problem}[/]")
    raise typer.Exit(1 if problems else 0)


@prompts_app.command("lock")
def prompts_lock() -> None:
    """Record current prompt versions and hashes in prompts.lock.json."""
    from smb_agent.agent.prompts import write_lock

    for name, entry in write_lock().items():
        console.print(f"locked {name} v{entry['version']}")


if __name__ == "__main__":
    app()
