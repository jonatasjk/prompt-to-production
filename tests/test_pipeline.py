from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import (
    BAD_CODE,
    GOOD_CODE,
    GOOD_TEST,
    FakeAgents,
    Project,
    code_done,
    diagnosed,
    reviewed,
    sh,
    wrote_tests,
)
from ptp import core
from ptp.agents import AgentError, AgentRequest, AgentResult, Role
from ptp.environment import LockedError, home, lock
from ptp.store import Run, State, Store

Kind = Callable[[Run], str]


def test_ticket_becomes_a_pull_request(project: Project) -> None:
    run = project.start(FakeAgents())

    assert run.state == State.DONE
    assert project.show(run, "calc.py") == GOOD_CODE.strip()
    assert run.branch in project.pushed()
    pull_request = project.pull_requests.opened[run.branch]
    assert pull_request["title"] == "T-1: Add numbers"
    for text in ("**AC-1**", "calc.py:2", "test: passed", "e2e: **skipped**", "$2.00"):
        assert text in pull_request["body"]
    assert not (core.status(run.id).directory / "worktree").exists()
    assert not list((home() / "ports").iterdir())
    assert sh(project.repo, "git", "status", "--porcelain") == ""


def test_no_pr_keeps_everything_local(project: Project) -> None:
    run = project.resume(project.create(open_pr=False), FakeAgents())
    assert run.state == State.DONE
    assert project.pushed() == ["main"]
    assert project.show(run, "calc.py")


class Crash(BaseException):
    pass


class FailsOnce(FakeAgents):
    """Writes bad code until told about it, so repeating a step gives the same result."""

    async def run(self, request: AgentRequest) -> AgentResult:
        fixing = "<what_to_fix_now>" in request.prompt
        self.scripts["coder"] = [code_done({"calc.py": GOOD_CODE if fixing else BAD_CODE})]
        return await super().run(request)


def count_saves(monkeypatch: pytest.MonkeyPatch, crash_at: int = 0) -> list[int]:
    """Count saves, and die right before (negative) or right after (positive) one of them."""
    save, saves = Store.save, [0]

    def counting_save(store: Store, run: Run) -> None:
        saves[0] += 1
        if saves[0] == -crash_at:
            raise Crash
        save(store, run)
        if saves[0] == crash_at:
            raise Crash

    monkeypatch.setattr(Store, "save", counting_save)
    return saves


SAVES = 11


def test_crash_cases_cover_every_save(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = project.create()
    saves = count_saves(monkeypatch)
    project.resume(run_id, FailsOnce())
    assert saves == [SAVES]


@pytest.mark.parametrize("crash_at", [n for n in range(-SAVES, SAVES + 1) if n])
def test_crash_at_every_step_resumes(
    project: Project, monkeypatch: pytest.MonkeyPatch, crash_at: int
) -> None:
    run_id = project.create()
    with monkeypatch.context() as patch, pytest.raises(Crash):
        count_saves(patch, crash_at)
        project.resume(run_id, FailsOnce())
    run = project.resume(run_id, FailsOnce())
    assert run.state == State.DONE
    assert project.show(run, "calc.py") == GOOD_CODE.strip()
    assert sh(project.repo, "git", "rev-list", "--count", f"main..{run.branch}") == "3"


def test_coder_cannot_change_tests(project: Project) -> None:
    cheat = code_done({"calc.py": BAD_CODE, "tests/test_add.py": "pass\n"})
    agents = FakeAgents(coder=[cheat, code_done()])
    run = project.start(agents)

    assert run.state == State.DONE
    assert project.show(run, "tests/test_add.py") == GOOD_TEST.strip()
    assert "protected test files: tests/test_add.py" in agents.prompts(Role.CODER)[1]


@pytest.mark.parametrize(
    "files", [{"tests/test_add.py": None}, {"tests/conftest.py": "x"}, {"Tests/extra.py": "x"}]
)
def test_deleting_or_adding_tests_is_also_rejected(
    project: Project, kind: Kind, files: dict[str, str | None]
) -> None:
    run = project.start(FakeAgents(coder=[code_done({"calc.py": GOOD_CODE, **files})]))
    assert kind(run) == "coding_limit"


def test_test_agent_cannot_write_code(project: Project, kind: Kind) -> None:
    files: dict[str, str | None] = {"tests/test_add.py": GOOD_TEST, "calc.py": GOOD_CODE}
    run = project.start(FakeAgents(test=[wrote_tests(files)]))
    assert kind(run) == "test_limit"


def test_failures_go_back_to_the_coder_until_the_limit(project: Project, kind: Kind) -> None:
    agents = FakeAgents(coder=[code_done({"calc.py": BAD_CODE})])
    run = project.start(agents)

    assert kind(run) == "coding_limit"
    assert len(agents.prompts(Role.CODER)) == 3
    assert "AssertionError" in agents.prompts(Role.CODER)[1]

    agents.scripts["coder"] = [code_done()]
    run = project.answer(run.id, "retry", "Addition, not subtraction", agents)
    assert run.state == State.DONE
    assert "Addition, not subtraction" in agents.prompts(Role.CODER)[-1]


def test_tests_must_fail_before_the_code_exists(project: Project) -> None:
    agents = FakeAgents(test=[wrote_tests({"tests/test_add.py": "pass\n"}), wrote_tests()])
    assert project.start(agents).state == State.DONE
    assert "All tests pass before the feature exists" in agents.prompts(Role.TEST)[1]


def test_tests_that_fail_for_the_wrong_reason_go_back(project: Project) -> None:
    agents = FakeAgents(
        test=[wrote_tests({"tests/test_add.py": "syntax error"}), wrote_tests()],
        diagnosis=[diagnosed("test"), diagnosed("missing_behavior")],
    )
    assert project.start(agents).state == State.DONE
    assert "SyntaxError" in agents.prompts(Role.TEST)[1]


def test_every_criterion_needs_a_real_test(project: Project) -> None:
    missing = wrote_tests(criteria=[{"id": "AC-1", "tests": ["tests/test_nothing.py"]}])
    agents = FakeAgents(test=[missing, wrote_tests()])
    assert project.start(agents).state == State.DONE
    assert "No existing test file is listed for: AC-1" in agents.prompts(Role.TEST)[1]


def test_broken_baseline_escalates_before_spending(project: Project, kind: Kind) -> None:
    project.push({"tests/test_base.py": "assert False\n"})
    agents = FakeAgents()
    run = project.start(agents)
    assert kind(run) == "baseline"
    assert not agents.requests

    project.push({"tests/test_base.py": ""})
    assert project.answer(run.id, "retry", "", agents).state == State.DONE


def test_dispute_can_fix_a_test(project: Project) -> None:
    wrong = {"tests/test_add.py": "from calc import add\n\nassert add(2, 3) == 6\n"}
    agents = FakeAgents(
        test=[wrote_tests(wrong), wrote_tests()],
        coder=[code_done(), code_done({}, status="dispute_test", summary="2+3 is 5"), code_done()],
    )
    run = project.start(agents)
    assert run.state == State.DONE
    assert "2+3 is 5" in agents.prompts(Role.TEST)[1]
    assert project.show(run, "tests/test_add.py") == GOOD_TEST.strip()


def test_repeated_dispute_escalates(project: Project, kind: Kind) -> None:
    agents = FakeAgents(
        test=[
            wrote_tests(),
            wrote_tests({}, status="dispute_rejected", summary="the test is right"),
        ],
        coder=[code_done({}, status="dispute_test", summary="wrong test")],
    )
    run = project.start(agents)
    assert kind(run) == "dispute"
    assert "the test is right" in agents.prompts(Role.CODER)[1]


def test_blocking_review_goes_back_then_escalates(project: Project, kind: Kind) -> None:
    agents = FakeAgents(reviewer=[reviewed("no validation"), reviewed()])
    assert project.start(agents).state == State.DONE
    assert "no validation" in agents.prompts(Role.CODER)[1]

    run = project.start(FakeAgents(reviewer=[reviewed("no validation")]))
    assert kind(run) == "review_limit"
    assert run.coding_rounds == 0


def test_inconsistent_review_is_not_accepted(project: Project, kind: Kind) -> None:
    files, verdict = reviewed("a blocking problem")
    assert isinstance(verdict, dict)
    run = project.start(FakeAgents(reviewer=[(files, verdict | {"verdict": "approve"})]))
    assert kind(run) == "agent_failure"


def test_reviewer_never_sees_the_coders_summary(project: Project) -> None:
    agents = FakeAgents(coder=[code_done(summary="SECRET REASONING")])
    project.start(agents)
    assert "SECRET REASONING" not in agents.prompts(Role.REVIEWER)[0]


def test_sensitive_changes_need_approval_before_running(project: Project, kind: Kind) -> None:
    marker = project.repo.parent / "installed"
    project.push({"requirements.txt": ""})
    project.config["commands"]["setup"] = f"cat requirements.txt >> {marker}"
    agents = FakeAgents(coder=[code_done({"calc.py": GOOD_CODE, "requirements.txt": "evil\n"})])
    run = project.start(agents)

    assert kind(run) == "sensitive_changes"
    assert marker.read_text() == ""

    run = project.answer(run.id, "approve", "", agents)
    assert run.state == State.DONE
    assert "evil" in marker.read_text()
    assert "`requirements.txt`" in project.pull_requests.opened[run.branch]["body"]


def test_approval_covers_only_the_approved_content(project: Project, kind: Kind) -> None:
    agents = FakeAgents(
        coder=[
            code_done({"calc.py": BAD_CODE, "requirements.txt": "one\n"}),
            code_done({"calc.py": GOOD_CODE, "requirements.txt": "two\n"}),
        ]
    )
    run = project.start(agents)
    run = project.answer(run.id, "approve", "", agents)
    assert kind(run) == "sensitive_changes"


def test_rejected_sensitive_changes_go_back(project: Project) -> None:
    agents = FakeAgents(
        coder=[
            code_done({"calc.py": GOOD_CODE, "requirements.txt": "left-pad\n"}),
            code_done({"requirements.txt": None}),
        ]
    )
    run = project.start(agents)
    run = project.answer(run.id, "retry", "No new packages", agents)
    assert run.state == State.DONE
    assert "No new packages" in agents.prompts(Role.CODER)[1]


def test_rebases_on_changes_made_meanwhile(project: Project) -> None:
    class BusyMain(FakeAgents):
        async def run(self, request: AgentRequest) -> AgentResult:
            if request.role == Role.REVIEWER:
                project.push({"other.py": "x = 1\n"})
            return await super().run(request)

    run = project.start(BusyMain())
    assert run.state == State.DONE
    assert project.show(run, "other.py") == "x = 1"


def test_human_can_resolve_a_conflict(project: Project, kind: Kind) -> None:
    class Conflict(FakeAgents):
        async def run(self, request: AgentRequest) -> AgentResult:
            if request.role == Role.REVIEWER:
                project.push({"calc.py": "def sub(a, b):\n    return a - b\n"})
            return await super().run(request)

    run = project.start(Conflict())
    assert kind(run) == "rebase_conflict"

    worktree = core.status(run.id).directory / "worktree"
    assert sh(worktree, "git", "status", "--porcelain") == ""
    both = f"def sub(a, b):\n    return a - b\n\n\n{GOOD_CODE}"
    (worktree / "calc.py").write_text(both)
    with pytest.raises(core.PtpError, match="Commit or discard"):
        project.answer(run.id, "retry", "", FakeAgents())
    sh(worktree, "git", "checkout", "-q", ".")
    with pytest.raises(Exception, match="rebase"):
        sh(worktree, "git", "rebase", "origin/main")
    (worktree / "calc.py").write_text(both)
    sh(worktree, "git", "add", "-A")
    sh(worktree, "git", "-c", "core.editor=true", "rebase", "--continue")

    run = project.answer(run.id, "retry", "", FakeAgents())
    assert run.state == State.DONE
    assert project.show(run, "calc.py") == both.strip()


@pytest.mark.parametrize(("cause", "role"), [("code", Role.CODER), ("test", Role.TEST)])
def test_verification_failure_goes_to_the_right_role(
    project: Project, cause: str, role: Role
) -> None:
    flag = project.repo.parent / "e2e-count"
    # Runs: baseline, new tests, first verification (fails), second verification.
    project.config["commands"]["e2e"] = f'echo x >> {flag}; [ "$(grep -c x {flag})" != 3 ]'
    fixed = wrote_tests({"tests/test_add.py": GOOD_TEST + "\n# repaired\n"})
    agents = FakeAgents(
        test=[wrote_tests(), fixed],
        coder=[code_done(), code_done({"calc.py": GOOD_CODE + "\n# fixed\n"})],
        diagnosis=[diagnosed("missing_behavior"), diagnosed(cause)],
    )
    assert project.start(agents).state == State.DONE
    assert len(agents.prompts(role)) == 2
    assert f"it is {cause}" in agents.prompts(role)[1]


def test_agent_failure_is_retried_once(project: Project, kind: Kind) -> None:
    failure = {"calc.py": "half-writ"}, AgentError("crashed", cost_usd=0.1)
    assert project.start(FakeAgents(coder=[failure, code_done()])).state == State.DONE
    assert kind(project.start(FakeAgents(coder=[failure]))) == "agent_failure"


def test_budget_stops_the_run_and_can_be_extended(project: Project, kind: Kind) -> None:
    project.config["limits"] = {"ticketBudgetUsd": 1}
    agents = FakeAgents()
    run = project.start(agents)
    assert kind(run) == "budget"
    assert core.status(run.id).cost_usd == 1

    run = project.answer(run.id, "retry", "", agents)
    assert run.state == State.DONE
    assert run.budget_usd == 2


def test_command_timeout_fails_the_check(project: Project, kind: Kind) -> None:
    project.config["commands"]["check"] = "sleep 30"
    project.config["limits"] = {"commandTimeoutMinutes": 0.005}
    run = project.start(FakeAgents())
    assert kind(run) == "baseline"
    assert "timed out" in core.status(run.id).escalation.evidence  # type: ignore[union-attr]


def test_question_needs_an_answer(project: Project) -> None:
    question = wrote_tests({}, status="needs_human", summary="Integers only?")
    agents = FakeAgents(test=[question, wrote_tests()])
    run = project.start(agents)
    with pytest.raises(core.PtpError, match="--message"):
        project.answer(run.id, "retry", "", agents)
    with pytest.raises(core.PtpError, match="Only sensitive"):
        project.answer(run.id, "approve", "", agents)
    assert project.answer(run.id, "retry", "Yes, integers", agents).state == State.DONE
    assert "Yes, integers" in agents.prompts(Role.REVIEWER)[0]


def test_abort_cleans_up(project: Project) -> None:
    run = project.start(FakeAgents(coder=[code_done({"calc.py": BAD_CODE})]))
    run = project.answer(run.id, "abort", "", FakeAgents())
    assert run.state == State.ABORTED
    assert not (core.status(run.id).directory / "worktree").exists()
    assert not list((home() / "ports").iterdir())


def test_files_made_by_commands_stay_out_of_commits(project: Project) -> None:
    project.config["commands"]["setup"] = "mkdir -p 'my deps' && echo lib > 'my deps/lib'"
    project.config["commands"]["check"] = "test -f 'my deps/lib' && echo log > check.log"
    run = project.start(FakeAgents())
    assert run.state == State.DONE
    files = sh(project.repo, "git", "ls-tree", "-r", "--name-only", run.branch).splitlines()
    assert files == ["README.md", "calc.py", "tests/test_add.py", "tests/test_base.py"]


def test_commands_do_not_see_secrets(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = project.repo.parent / "env"
    monkeypatch.setenv("SECRET_TOKEN", "hunter2")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/agent")
    project.config["commands"]["check"] = f"env > {seen}"
    project.config["env"]["PORT"] = "${PTP_PORT_1}"
    project.start(FakeAgents())
    env = dict(line.split("=", 1) for line in seen.read_text().splitlines() if "=" in line)
    assert "SECRET_TOKEN" not in env
    assert "SSH_AUTH_SOCK" not in env
    assert env["PORT"] == env["PTP_PORT_1"]


def test_services_are_always_stopped(project: Project) -> None:
    log = project.repo.parent / "services"
    project.config["commands"] |= {"start": f"echo up >> {log}", "stop": f"echo down >> {log}"}
    project.start(FakeAgents(coder=[code_done({"calc.py": BAD_CODE})]))
    assert log.read_text().splitlines()[-1] == "down"


def test_two_runs_do_not_collide(project: Project) -> None:
    first, second = project.create(), project.create()

    class Nested(FakeAgents):
        """Runs the second ticket while the first is in the middle of coding."""

        async def run(self, request: AgentRequest) -> AgentResult:
            if request.role == Role.CODER:
                other = await core.resume(second, FakeAgents(), project.pull_requests)
                assert other.state == State.DONE
                ports.add(other.port_base)
            return await super().run(request)

    ports: set[int] = set()
    run = project.resume(first, Nested())
    assert run.state == State.DONE
    assert run.port_base not in ports
    assert len(project.pull_requests.opened) == 2


def test_a_run_cannot_be_driven_twice(project: Project) -> None:
    run_id = project.create()
    directory: Path = core.status(run_id).directory
    with lock(directory / "lock", wait=False), pytest.raises(LockedError):
        project.resume(run_id, FakeAgents())
