"""Everything ptp can do, without any user interface."""

import json
import re
import secrets
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ptp.agents import AgentRunner
from ptp.config import CONFIG_NAME, load_config
from ptp.environment import home, lock
from ptp.git import GitError, Worktree, git, output
from ptp.github import PullRequests
from ptp.pipeline import Pipeline
from ptp.store import Escalation, Run, State, Step, Store
from ptp.ticket import parse_ticket

RUN_ID = re.compile(r"[a-z0-9_-]+")
ACTIONS = ("retry", "approve", "abort")


class PtpError(Exception):
    pass


@dataclass(frozen=True)
class RunStatus:
    run: Run
    cost_usd: float
    seconds: float
    escalation: Escalation | None
    directory: Path


def runs_dir() -> Path:
    return home() / "runs"


def _run_dir(run_id: str) -> Path:
    directory = runs_dir() / run_id
    if not RUN_ID.fullmatch(run_id) or not (directory / "state.sqlite").exists():
        raise PtpError(f"There is no run {run_id}")
    return directory


def create_run(
    ticket_path: Path,
    repo: Path,
    config_path: Path | None = None,
    rfc_path: Path | None = None,
    open_pr: bool = True,
) -> str:
    """Validate the inputs and copy them, so later edits don't affect the run."""
    try:
        text = ticket_path.read_text()
        rfc = rfc_path.read_text() if rfc_path else ""
    except OSError as error:
        raise PtpError(f"Can't read {error.filename}: {error.strerror}") from None
    ticket = parse_ticket(text)
    try:
        root = Path(output(repo, "rev-parse", "--show-toplevel"))
        git(root, "remote", "get-url", "origin")
    except (GitError, OSError):
        raise PtpError(f"{repo} must be a Git repository with an origin remote") from None
    config_source = config_path or root / CONFIG_NAME
    config = load_config(config_source)

    run_id = f"{ticket.id.lower()}-{secrets.token_hex(3)}"
    directory = runs_dir() / run_id
    directory.mkdir(parents=True)
    (directory / "ticket.md").write_text(text)
    (directory / "rfc.md").write_text(rfc)
    shutil.copyfile(config_source, directory / "config.json")
    store = Store(directory / "state.sqlite")
    store.save(
        Run(
            id=run_id,
            ticket_id=ticket.id,
            title=ticket.title,
            repo=str(root),
            base_branch=config.base_branch,
            branch=f"ptp/{run_id}",
            budget_usd=config.limits.ticketBudgetUsd,
            time_limit_seconds=config.limits.ticketTimeoutMinutes * 60,
            open_pr=open_pr,
        )
    )
    store.close()
    return run_id


def _pipeline(
    directory: Path,
    store: Store,
    agents: AgentRunner,
    pull_requests: PullRequests,
    log: Callable[[str], None],
) -> Pipeline:
    return Pipeline(
        run_dir=directory,
        store=store,
        ticket=parse_ticket((directory / "ticket.md").read_text()),
        rfc=(directory / "rfc.md").read_text(),
        config=load_config(directory / "config.json"),
        agents=agents,
        pull_requests=pull_requests,
        log=log,
    )


async def resume(
    run_id: str,
    agents: AgentRunner,
    pull_requests: PullRequests,
    log: Callable[[str], None] = lambda message: None,
) -> Run:
    """Continue a run from its last saved step. Also starts new ones."""
    directory = _run_dir(run_id)
    with lock(directory / "lock", wait=False):
        store = Store(directory / "state.sqlite")
        try:
            return await _pipeline(directory, store, agents, pull_requests, log).drive()
        finally:
            store.close()


def answer(
    escalation_id: str,
    action: str,
    message: str,
    agents: AgentRunner,
    pull_requests: PullRequests,
) -> str:
    """Record a human decision and make the run ready to resume. Returns the run id."""
    run_id = escalation_id.partition(".")[0]
    directory = _run_dir(run_id)
    with lock(directory / "lock", wait=False):
        store = Store(directory / "state.sqlite")
        try:
            run = store.load()
            escalation = store.open_escalation(run_id)
            if escalation is None or escalation.id != escalation_id:
                raise PtpError(f"{escalation_id} is not waiting for an answer")
            _apply(run, escalation, action, message, directory)
            store.answer(run, escalation, json.dumps({"action": action, "message": message}))
            if action == "abort":
                _pipeline(directory, store, agents, pull_requests, lambda _: None).clean_up()
        finally:
            store.close()
    return run_id


def _apply(run: Run, escalation: Escalation, action: str, message: str, directory: Path) -> None:
    if action not in ACTIONS:
        raise PtpError(f"The action must be one of: {', '.join(ACTIONS)}")
    sensitive = escalation.kind == "sensitive_changes"
    if action == "approve" and not sensitive:
        raise PtpError("Only sensitive changes can be approved. Use retry or abort")
    if action == "retry" and not message and (sensitive or escalation.kind == "question"):
        raise PtpError("This needs a --message saying what to do")
    if action == "abort":
        run.state = State.ABORTED
        return

    run.state = escalation.return_state
    adopted = _adopt_human_commits(run, Worktree(directory / "worktree", directory / "excludes"))
    if message:
        run.guidance.append(message)
    if action == "approve":
        run.approved += escalation.details["approve"]
        return
    if escalation.kind == "budget":
        run.budget_usd += load_config(directory / "config.json").limits.ticketBudgetUsd
    elif escalation.kind == "time":
        run.time_limit_seconds += (
            load_config(directory / "config.json").limits.ticketTimeoutMinutes * 60
        )
    elif sensitive and not adopted:
        run.step = Step.AGENT
        run.feedback = f"A human rejected your changes to sensitive files: {message}"
    run.test_rounds = run.coding_rounds = run.review_rounds = run.verify_rounds = 0
    run.disputes = 0
    if adopted and run.state in (State.WRITING_TESTS, State.CODING):
        # The human did the work of this step, so go straight to checking it.
        run.step = Step.CHECKS


def _adopt_human_commits(run: Run, worktree: Worktree) -> bool:
    """Keep commits a human made in the worktree while the run was waiting."""
    if not run.checkpoint or not worktree.exists:
        return False
    if worktree.rebasing() or not worktree.is_clean():
        raise PtpError(f"Commit or discard your changes in {worktree.path} first")
    head = worktree.head()
    if head == run.checkpoint:
        return False
    run.checkpoint = head
    run.base_sha = worktree.git("merge-base", head, f"origin/{run.base_branch}").stdout.strip()
    return True


def ticket_dependencies(run_id: str) -> tuple[str, ...]:
    return parse_ticket((_run_dir(run_id) / "ticket.md").read_text()).depends_on


def status(run_id: str) -> RunStatus:
    directory = _run_dir(run_id)
    store = Store(directory / "state.sqlite")
    try:
        cost, seconds = store.usage()
        return RunStatus(store.load(), cost, seconds, store.open_escalation(run_id), directory)
    finally:
        store.close()


def all_runs() -> list[RunStatus]:
    """Newest first."""
    if not runs_dir().exists():
        return []
    databases = sorted(
        runs_dir().glob("*/state.sqlite"), key=lambda path: path.stat().st_ctime, reverse=True
    )
    return [status(path.parent.name) for path in databases]
