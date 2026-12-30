"""Command line interface."""

import argparse
import asyncio
import signal
import sys
import time
from pathlib import Path

from ptp import core
from ptp.agents.claude import ClaudeRunner
from ptp.config import ConfigError
from ptp.environment import LockedError
from ptp.git import GitError
from ptp.github import GitHubPullRequests
from ptp.notify import notify
from ptp.store import State
from ptp.ticket import TicketError

EXIT_ESCALATED = 3
EXIT_INTERRUPTED = 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ptp", description="Take a ticket and deliver a tested, reviewed pull request."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run one ticket")
    run.add_argument("ticket", type=Path, help="Markdown ticket")
    run.add_argument("--repo", type=Path, default=Path(), help="target repository")
    run.add_argument("--config", type=Path, help="config file, if not ptp.config.json in the repo")
    run.add_argument("--rfc", type=Path, help="RFC to give the agents as context")
    run.add_argument(
        "--no-pr", action="store_true", help="stop with a verified local branch, push nothing"
    )

    status = commands.add_parser("status", help="show states, attempts and cost")
    status.add_argument("run_id", nargs="?")

    resume = commands.add_parser("resume", help="continue after a stop or crash")
    resume.add_argument("run_id")

    answer = commands.add_parser("answer", help="answer an escalation and continue")
    answer.add_argument("escalation_id")
    answer.add_argument("action", choices=core.ACTIONS)
    answer.add_argument("--message", "-m", default="", help="guidance for the agents")
    return parser


def _log(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


def _print_status(item: core.RunStatus) -> None:
    run = item.run
    print(f"{run.id}: {run.title}")
    print(f"  state:    {run.state}")
    print(f"  cost:     ${item.cost_usd:.2f} of ${run.budget_usd:g}")
    print(f"  time:     {item.seconds / 60:.0f} of {run.time_limit_seconds / 60:.0f} min")
    print(f"  branch:   {run.branch}")
    if run.pr_url:
        print(f"  PR:       {run.pr_url}")
    print(f"  evidence: {item.directory}")
    if item.escalation:
        _print_escalation(item)


def _print_escalation(item: core.RunStatus) -> None:
    escalation = item.escalation
    assert escalation is not None
    print(f"\nNeeds you [{escalation.kind}]: {escalation.question}")
    if escalation.evidence:
        print("\n" + "\n".join(f"  | {line}" for line in escalation.evidence.splitlines()[-40:]))
    print(f"\nSuggestion: {escalation.recommendation}")
    if item.run.checkpoint:
        print(f"You can also commit a fix in {item.directory / 'worktree'}, then retry.")
    print("\nAnswer with one of:")
    if escalation.kind == "sensitive_changes":
        print(f"  ptp answer {escalation.id} approve")
    print(f'  ptp answer {escalation.id} retry --message "..."')
    print(f"  ptp answer {escalation.id} abort")


def _drive(run_id: str) -> int:
    async def main() -> None:
        # Stop children and services first. SIGINT is explicit because background jobs ignore it.
        task = asyncio.current_task()
        assert task is not None
        for number in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(number, task.cancel)
        await core.resume(run_id, ClaudeRunner(), GitHubPullRequests(), _log)

    try:
        asyncio.run(main())
    except asyncio.CancelledError:
        print(f"\nStopped. Continue with: ptp resume {run_id}")
        return EXIT_INTERRUPTED
    item = core.status(run_id)
    print()
    _print_status(item)
    if item.run.state == State.ESCALATED:
        assert item.escalation is not None
        notify(f"ptp needs you: {item.run.ticket_id}", item.escalation.question)
        return EXIT_ESCALATED
    if item.run.state == State.DONE:
        notify(f"ptp finished {item.run.ticket_id}", item.run.pr_url or item.run.branch)
    return 0


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "run":
        run_id = core.create_run(args.ticket, args.repo, args.config, args.rfc, not args.no_pr)
        print(f"Run {run_id}")
        dependencies = core.ticket_dependencies(run_id)
        if dependencies:
            print(f"Note: make sure these are already merged: {', '.join(dependencies)}")
        return _drive(run_id)
    if args.command == "resume":
        return _drive(args.run_id)
    if args.command == "answer":
        run_id = core.answer(
            args.escalation_id, args.action, args.message, ClaudeRunner(), GitHubPullRequests()
        )
        if args.action == "abort":
            print(f"Aborted {run_id}. The branch and evidence were kept.")
            return 0
        return _drive(run_id)
    if args.run_id:
        _print_status(core.status(args.run_id))
        return 0
    for item in core.all_runs():
        run = item.run
        print(f"{run.id:<24} {run.state:<14} ${item.cost_usd:>6.2f}  {run.title}")
    return 0


def main() -> int:
    args = _parser().parse_args()
    try:
        return _dispatch(args)
    except (core.PtpError, ConfigError, TicketError, LockedError, GitError) as error:
        print(f"ptp: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
