"""The ticket state machine. Each handler does one step and returns the next state.

State is saved after every step. A step that was interrupted is run again from the last saved
commit, so handlers must be safe to repeat.
"""

import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ptp import prompts
from ptp.agents import AgentError, AgentRequest, AgentRunner, Role
from ptp.config import DEPENDENCY_FILES, ProjectConfig, matches
from ptp.environment import claim_ports, command_env, release_ports, repo_lock
from ptp.git import GitError, Worktree, create_excludes, git
from ptp.github import PullRequestError, PullRequests
from ptp.process import kill_group, process_started, run_process, tail
from ptp.report import pull_request_body
from ptp.store import STOPPED, Run, State, Step, Store
from ptp.ticket import Ticket

MAX_REVIEW_DIFF = 200_000
MAX_DIAGNOSIS_DIFF = 50_000


class Escalate(Exception):
    def __init__(
        self,
        kind: str,
        question: str,
        *,
        evidence: str = "",
        recommendation: str = "",
        **details: Any,
    ) -> None:
        super().__init__(question)
        self.kind = kind
        self.question = question
        self.evidence = evidence
        self.recommendation = recommendation
        self.details = details


class Pipeline:
    def __init__(
        self,
        *,
        run_dir: Path,
        store: Store,
        ticket: Ticket,
        rfc: str,
        config: ProjectConfig,
        agents: AgentRunner,
        pull_requests: PullRequests,
        log: Callable[[str], None] = lambda message: None,
    ) -> None:
        self.run_dir = run_dir
        self.store = store
        self.ticket = ticket
        self.rfc = rfc
        self.config = config
        self.agents = agents
        self.pull_requests = pull_requests
        self.log = log
        self.run = store.load()
        self.worktree = Worktree(run_dir / "worktree", run_dir / "excludes")

    @property
    def repo(self) -> Path:
        return Path(self.run.repo)

    async def drive(self) -> Run:
        """Run until the ticket is done or needs a human."""
        handlers = {
            State.PENDING: self._pending,
            State.SETUP: self._setup,
            State.WRITING_TESTS: self._writing_tests,
            State.CODING: self._coding,
            State.REVIEWING: self._reviewing,
            State.VERIFYING: self._verifying,
            State.OPENING_PR: self._opening_pr,
        }
        self._kill_leftovers()
        try:
            services_started = False
            while self.run.state not in STOPPED:
                try:
                    if self.run.checkpoint:
                        self._restore()
                        if not services_started and self.run.state != State.OPENING_PR:
                            await self._restart_services()
                    services_started = True
                    has_steps = self.run.state in (State.WRITING_TESTS, State.CODING)
                    self.log(self.run.state + (f" ({self.run.step})" if has_steps else ""))
                    state = await handlers[self.run.state]()
                except Escalate as problem:
                    self._escalate(problem)
                except GitError as error:
                    self._escalate(Escalate("git", "A Git operation failed", evidence=str(error)))
                else:
                    self.run.state = state
                    self.store.save(self.run)
        finally:
            await self._stop_services()
        if self.run.state == State.DONE:
            self.clean_up()
        return self.run

    def clean_up(self) -> None:
        """Remove the environment. The branch and the evidence stay."""
        with repo_lock(self.repo):
            git(self.repo, "worktree", "remove", "--force", str(self.worktree.path), check=False)
            shutil.rmtree(self.worktree.path, ignore_errors=True)
            git(self.repo, "worktree", "prune", check=False)
        shutil.rmtree(self.run_dir / "tmp", ignore_errors=True)
        release_ports(self.run.port_base, self.run.id)

    # States

    async def _pending(self) -> State:
        self.run.port_base = claim_ports(self.run.id)
        return State.SETUP

    async def _setup(self) -> State:
        run = self.run
        path = self.worktree.path
        with repo_lock(self.repo):
            git(self.repo, "fetch", "--quiet", "origin", run.base_branch)
            base = git(self.repo, "rev-parse", f"origin/{run.base_branch}").stdout.strip()
            git(self.repo, "worktree", "remove", "--force", str(path), check=False)
            shutil.rmtree(path, ignore_errors=True)
            git(self.repo, "worktree", "prune")
            # Without --no-track, a plain `git push` could target the base branch.
            git(self.repo, "worktree", "add", "--no-track", "-B", run.branch, str(path), base)
        create_excludes(self.repo, self.run_dir / "excludes")

        await self._install()
        await self._restart_services()
        failures = await self._checks("check", "test", "e2e")
        if failures:
            raise Escalate(
                "baseline",
                f"{run.base_branch} fails its own checks before any change",
                evidence=failures,
                recommendation=f"Fix {run.base_branch} or the config, then retry",
            )
        self.worktree.ignore_untracked()
        run.base_sha = run.checkpoint = base
        run.step = Step.AGENT
        return State.WRITING_TESTS

    async def _writing_tests(self) -> State:
        if self.run.step == Step.AGENT:
            return await self._ask_for_tests()
        self._require_approval(State.WRITING_TESTS)
        if self.run.repairing_tests:
            self.run.repairing_tests = False
            self.run.feedback = ""
            return State.CODING  # Step stays at CHECKS: the existing code may already pass.

        failures = await self._checks("test", "e2e", keep_going=True)
        if not failures:
            return self._retry_tests(
                "All tests pass before the feature exists, so they don't verify it. If the "
                "behavior really exists already, return needs_human."
            )
        diagnosis = await self._ask(
            Role.DIAGNOSIS,
            prompts.diagnose_new_tests(self.ticket, failures),
            prompts.DIAGNOSIS_SCHEMA,
        )
        if diagnosis["cause"] in ("environment", "code"):
            raise Escalate(
                "environment",
                f"The new tests can't run properly: {diagnosis['explanation']}",
                evidence=failures,
            )
        if diagnosis["cause"] == "test":
            return self._retry_tests(f"{diagnosis['explanation']}\n\n{failures}")
        self.run.feedback = ""
        self.run.step = Step.AGENT
        return State.CODING

    async def _ask_for_tests(self) -> State:
        run = self.run
        self._start_round("test", run.test_rounds, self.config.limits.testRounds)
        run.test_rounds += 1
        build = prompts.repair_tests if run.repairing_tests else prompts.write_tests
        output = await self._ask(
            Role.TEST,
            build(self.ticket, self.rfc, run.guidance, self.config, run.feedback),
            prompts.TEST_SCHEMA,
        )
        self._stop_if_human_needed(output)
        if output["status"] == "dispute_rejected":
            if not run.repairing_tests:
                return self._retry_tests("There was no dispute. Write the tests.")
            run.repairing_tests = False
            run.test_rounds = 0
            run.feedback = (
                f"{run.feedback}\n\nThe test agent says the tests are right: {output['summary']}"
            )
            run.step = Step.AGENT
            return State.CODING

        changed = self.worktree.stage()
        forbidden = [path for path in changed if not self.config.is_test(path)]
        if forbidden:
            return self._retry_tests(
                "Rejected: you changed files that don't match the test file patterns: "
                + ", ".join(forbidden)
            )
        if not changed:
            return self._retry_tests("You returned done without changing any test file.")
        covered = {item["id"]: item["tests"] for item in output["criteria"]}
        missing = [
            key
            for key in self.ticket.criteria
            if not covered.get(key)
            or not all(self._is_test_file(name.split("::")[0]) for name in covered[key])
        ]
        if missing:
            return self._retry_tests(
                f"No existing test file is listed for: {', '.join(missing)}. Cover every "
                'criterion and list its tests as "path" or "path::name".'
            )
        run.test_map = {key: covered[key] for key in self.ticket.criteria}
        self._commit("repair tests" if run.repairing_tests else "add tests")
        run.step = Step.CHECKS
        return State.WRITING_TESTS

    async def _coding(self) -> State:
        run = self.run
        if run.step == Step.AGENT:
            return await self._ask_for_code()
        self._require_approval(State.CODING)
        if any(matches(p, DEPENDENCY_FILES) for p in self.worktree.changed_since(run.base_sha)):
            await self._install()
        failures = await self._checks("check", "test")
        if failures:
            return self._retry_code(failures)
        run.coding_rounds = 0
        run.feedback = ""
        return State.REVIEWING

    async def _ask_for_code(self) -> State:
        run = self.run
        self._start_round("coding", run.coding_rounds, self.config.limits.codingRounds)
        run.coding_rounds += 1
        output = await self._ask(
            Role.CODER,
            prompts.write_code(self.ticket, self.rfc, run.guidance, self.config, run.feedback),
            prompts.CODER_SCHEMA,
        )
        self._stop_if_human_needed(output)
        if output["status"] == "dispute_test":
            run.disputes += 1
            if run.disputes > 1:
                raise Escalate(
                    "dispute",
                    f"The coding and test agents disagree about a test: {output['summary']}",
                    evidence=run.feedback,
                    recommendation="Retry with a message that settles what the ticket means",
                )
            return self._repair_tests(output["summary"])
        changed = self.worktree.stage()
        forbidden = [path for path in changed if self.config.is_test(path)]
        if forbidden:
            return self._retry_code(
                "Rejected, and all your changes were dropped: you changed protected test files: "
                + ", ".join(forbidden)
            )
        self._commit(self.ticket.title)
        run.step = Step.CHECKS
        return State.CODING

    async def _reviewing(self) -> State:
        run = self.run
        diff = self.worktree.diff_since(run.base_sha)
        if len(diff) > MAX_REVIEW_DIFF:
            raise Escalate(
                "diff_too_large",
                f"The diff has {len(diff):,} characters, too many for a reliable review",
                recommendation="Abort and split the ticket",
            )

        def complete(output: dict[str, Any]) -> str:
            reported = [item["id"] for item in output["criteria"]]
            if sorted(reported) != sorted(self.ticket.criteria):
                return "the review must judge every criterion exactly once"
            rejected = _blocking(output) or any(not c["met"] for c in output["criteria"])
            if (output["verdict"] == "approve") == bool(rejected):
                return "the verdict contradicts the findings"
            return ""

        output = await self._ask(
            Role.REVIEWER,
            prompts.review(self.ticket, self.rfc, run.guidance, run.checks, diff),
            prompts.REVIEW_SCHEMA,
            complete,
        )
        run.review = output
        if output["verdict"] == "approve":
            run.review_rounds = 0
            return State.VERIFYING

        problems = [
            f"- {f['file']}:{f.get('line', '?')}: {f['problem']} Scenario: {f['scenario']}"
            for f in _blocking(output)
        ] + [f"- {c['id']} is not met: {c['evidence']}" for c in output["criteria"] if not c["met"]]
        run.feedback = "The review found blocking problems:\n" + "\n".join(problems)
        run.review_rounds += 1
        run.step = Step.AGENT
        if run.review_rounds >= self.config.limits.reviewRounds:
            run.state = State.CODING
            raise Escalate(
                "review_limit",
                f"The review still finds blocking problems after {run.review_rounds} rounds",
                evidence=run.feedback,
            )
        return State.CODING

    async def _verifying(self) -> State:
        run = self.run
        with repo_lock(self.repo):
            git(self.repo, "fetch", "--quiet", "origin", run.base_branch)
        base = self.worktree.git("rev-parse", f"origin/{run.base_branch}").stdout.strip()
        rebase = self.worktree.git("rebase", "--quiet", base, check=False)
        if rebase.returncode:
            conflicts = self.worktree.git("diff", "--name-only", "--diff-filter=U").stdout.strip()
            self._restore()
            raise Escalate(
                "rebase_conflict",
                f"The ticket conflicts with the latest {run.base_branch}",
                evidence=conflicts or rebase.stderr.strip(),
                recommendation=(
                    f"In the worktree, run `git rebase origin/{run.base_branch}`, resolve the "
                    "conflicts, then retry"
                ),
            )
        run.base_sha, run.checkpoint = base, self.worktree.head()

        await self._install()
        await self._restart_services()
        failures = await self._checks("check", "test", "e2e")
        if not failures:
            run.feedback = ""
            return State.OPENING_PR

        run.verify_rounds += 1
        if run.verify_rounds > self.config.limits.verifyRounds:
            raise Escalate(
                "verify_limit",
                f"Verification failed {run.verify_rounds} times",
                evidence=failures,
            )
        diagnosis = await self._ask(
            Role.DIAGNOSIS,
            prompts.diagnose_failure(
                self.ticket, failures, self.worktree.diff_since(base)[:MAX_DIAGNOSIS_DIFF]
            ),
            prompts.DIAGNOSIS_SCHEMA,
        )
        if diagnosis["cause"] == "environment":
            raise Escalate(
                "environment",
                f"Verification failed for a reason outside the ticket: {diagnosis['explanation']}",
                evidence=failures,
            )
        problem = f"Verification failed: {diagnosis['explanation']}\n\n{failures}"
        if diagnosis["cause"] == "test":
            return self._repair_tests(problem)
        run.feedback = problem
        run.step = Step.AGENT
        return State.CODING

    async def _opening_pr(self) -> State:
        run = self.run
        if not run.open_pr:
            return State.DONE
        cost, seconds = self.store.usage()
        body = self.run_dir / "pull_request.md"
        body.write_text(pull_request_body(run, self.ticket, self.config, cost, seconds))
        try:
            git(
                self.repo,
                "push",
                "--quiet",
                "origin",
                f"{run.checkpoint}:refs/heads/{run.branch}",
            )
            run.pr_url = self.pull_requests.open(
                self.repo,
                branch=run.branch,
                base=run.base_branch,
                title=f"{run.ticket_id}: {run.title}",
                body=body,
            )
        except (GitError, PullRequestError) as error:
            raise Escalate(
                "pull_request", "The pull request could not be opened", evidence=str(error)
            ) from None
        return State.DONE

    # Moving between roles

    def _retry_tests(self, feedback: str) -> State:
        self.run.feedback = feedback
        self.run.step = Step.AGENT
        return State.WRITING_TESTS

    def _retry_code(self, feedback: str) -> State:
        self.run.feedback = feedback
        self.run.step = Step.AGENT
        return State.CODING

    def _repair_tests(self, problem: str) -> State:
        self.run.repairing_tests = True
        self.run.test_rounds = 0
        return self._retry_tests(problem)

    def _start_round(self, name: str, used: int, limit: int) -> None:
        if used >= limit:
            raise Escalate(
                f"{name}_limit",
                f"The {name} agent didn't succeed in {limit} rounds",
                evidence=self.run.feedback,
                recommendation="Retry with a message that explains what to do differently",
            )
        self.run.totals[name] = self.run.totals.get(name, 0) + 1

    def _stop_if_human_needed(self, output: dict[str, Any]) -> None:
        if output["status"] == "needs_human":
            raise Escalate(
                "question",
                output["summary"],
                recommendation="Retry with your answer as the message",
            )

    def _require_approval(self, state: State) -> None:
        """Ask before running anything with changes to sensitive files."""
        pending = {
            path: f"{path}@{self.worktree.blob(path)}"
            for path in self.worktree.changed_since(self.run.base_sha)
            if self.config.is_sensitive(path)
        }
        pending = {p: key for p, key in pending.items() if key not in self.run.approved}
        if pending:
            diff = self.worktree.git(
                "diff", "--no-ext-diff", f"{self.run.base_sha}...HEAD", "--", *pending
            ).stdout
            raise Escalate(
                "sensitive_changes",
                f"{state} changed files that need your approval: {', '.join(pending)}",
                evidence=diff[:20_000],
                recommendation="Approve, or retry with a message saying what to do instead",
                approve=list(pending.values()),
            )

    def _is_test_file(self, path: str) -> bool:
        return self.config.is_test(path) and (self.worktree.path / path).is_file()

    def _commit(self, message: str) -> None:
        self.run.checkpoint = self.worktree.commit(f"{self.ticket.id}: {message}")

    def _restore(self) -> None:
        self.worktree.restore(self.run.branch, self.run.checkpoint)

    def _escalate(self, problem: Escalate) -> None:
        if self.run.checkpoint:
            try:
                self._restore()
            except GitError as error:
                self.log(str(error))
        escalation = self.store.escalate(
            self.run,
            problem.kind,
            problem.question,
            problem.evidence,
            problem.recommendation or "Look at the evidence, then retry or abort",
            problem.details,
        )
        self.log(f"Needs you: {escalation.question}")

    # Commands and agents

    def _attempt_log(self, directory: str, name: str, suffix: str) -> Path:
        folder = self.run_dir / directory
        folder.mkdir(exist_ok=True)
        return folder / f"{len(self.store.attempts()) + 1:03d}-{name}{suffix}"

    async def _command(self, name: str) -> tuple[bool, str]:
        self._check_time()
        log = self._attempt_log("checks", name, ".log")
        attempt = self.store.begin_attempt("command", name, log)
        self.log(f"  {name}: {self.config.commands[name]}")
        minutes = self.config.limits.commandTimeoutMinutes
        result = await run_process(
            ["/bin/sh", "-c", self.config.commands[name]],
            cwd=self.worktree.path,
            env=command_env(
                self.config, self.run.id, self.run.port_base, self.run_dir.resolve() / "tmp"
            ),
            output=log,
            timeout_seconds=minutes * 60,
            on_start=lambda pid: self.store.attempt_process(attempt, pid, process_started(pid)),
        )
        outcome = f"timed out after {minutes:g} min" if result.timed_out else "passed"
        if not result.ok and not result.timed_out:
            outcome = f"failed with exit code {result.exit_code}"
        self.store.end_attempt(attempt, outcome, result.seconds)
        self.log(f"  {name}: {outcome} ({result.seconds:.0f}s)")
        self.run.checks[name] = outcome
        return result.ok, f"$ {self.config.commands[name]}\n[{outcome}]\n{tail(log)}"

    async def _checks(self, *names: str, keep_going: bool = False) -> str:
        """Run the configured commands. Returns the output of failed ones, or an empty string."""
        failures = []
        for name in names:
            if name not in self.config.commands:
                continue
            ok, text = await self._command(name)
            if not ok:
                failures.append(text)
                if not keep_going:
                    break
        return "\n\n".join(failures)

    async def _install(self) -> None:
        failures = await self._checks("setup")
        if failures:
            raise Escalate("environment", "The setup command failed", evidence=failures)

    async def _restart_services(self) -> None:
        await self._stop_services()
        failures = await self._checks("start")
        if failures:
            raise Escalate("environment", "The start command failed", evidence=failures)

    async def _stop_services(self) -> None:
        if "stop" in self.config.commands and self.worktree.exists:
            try:
                await self._command("stop")  # Best effort: there may be nothing to stop.
            except Escalate:
                self.log("  stop: skipped, out of time")

    async def _ask(
        self,
        role: Role,
        prompt: str,
        schema: dict[str, Any],
        validate: Callable[[dict[str, Any]], str] = lambda output: "",
    ) -> dict[str, Any]:
        limits = self.config.limits
        problem = ""
        for _ in range(2):
            self._check_time()
            spent, _seconds = self.store.usage()
            remaining = self.run.budget_usd - spent
            if remaining < 0.01:
                raise Escalate(
                    "budget",
                    f"The ticket used its budget of ${self.run.budget_usd:g}",
                    recommendation=f"Retry to add another ${limits.ticketBudgetUsd:g}, or abort",
                )
            transcript = self._attempt_log("transcripts", role, ".jsonl")
            attempt = self.store.begin_attempt("agent", role, transcript)
            self.log(f"  {role} agent working")
            started = time.monotonic()
            on_start = self._record_process(attempt)
            try:
                result = await self.agents.run(
                    AgentRequest(
                        role=role,
                        prompt=prompt,
                        cwd=self.worktree.path,
                        output_schema=schema,
                        max_budget_usd=min(remaining, limits.agentBudgetUsd),
                        timeout_seconds=limits.agentTimeoutMinutes * 60,
                        transcript_path=transcript,
                        model=self.config.models.get(role),
                        on_start=on_start,
                    )
                )
            except AgentError as error:
                seconds = time.monotonic() - started
                self.store.end_attempt(attempt, str(error), seconds, error.cost_usd)
                self.log(f"  {role} agent: {error}")
                problem = str(error)
                self._restore()
                if not error.retry:
                    break
                continue
            invalid = validate(result.output)
            outcome = f"invalid output: {invalid}" if invalid else "finished"
            seconds = time.monotonic() - started
            self.store.end_attempt(attempt, outcome, seconds, result.cost_usd)
            cost = "unknown cost" if result.cost_usd is None else f"${result.cost_usd:.2f}"
            self.log(f"  {role} agent {outcome} ({seconds:.0f}s, {cost})")
            if not role.can_write:
                self._restore()
            if not invalid:
                return result.output
            problem = f"Invalid agent output: {invalid}"
            self._restore()
        raise Escalate("agent_failure", f"The {role} agent failed", evidence=problem)

    def _record_process(self, attempt: int) -> Callable[[int], None]:
        return lambda pid: self.store.attempt_process(attempt, pid, process_started(pid))

    def _check_time(self) -> None:
        _, seconds = self.store.usage()
        if seconds >= self.run.time_limit_seconds:
            raise Escalate(
                "time",
                f"The ticket used its time limit of {self.run.time_limit_seconds / 60:g} minutes",
                recommendation="Retry to allow the same time again, or abort",
            )

    def _kill_leftovers(self) -> None:
        """If ptp was killed, its last child may still be writing to the worktree."""
        for attempt in self.store.attempts():
            if attempt["outcome"] is None:
                pid, started = attempt["pid"], attempt["pid_started"]
                if pid and started and process_started(pid) == started:
                    kill_group(pid)
                self.store.end_attempt(attempt["id"], "interrupted", 0)


def _blocking(review: dict[str, Any]) -> list[dict[str, Any]]:
    return [finding for finding in review["findings"] if finding["severity"] == "blocking"]
