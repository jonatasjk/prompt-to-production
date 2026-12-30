import asyncio
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ptp import core
from ptp.agents import AgentError, AgentRequest, AgentResult, Role
from ptp.store import Run

TICKET = """---
id: T-1
title: Add numbers
---

## Acceptance criteria
- AC-1: add(2, 3) returns 5
"""
GOOD_TEST = "from calc import add\n\nassert add(2, 3) == 5\n"
GOOD_CODE = "def add(a, b):\n    return a + b\n"
BAD_CODE = "def add(a, b):\n    return a - b\n"

# Runs every tests/test_*.py file, like a very small pytest.
RUN_TESTS = (
    'for f in tests/test_*.py; do PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. "$PY" "$f" || exit 1; done'
)


def sh(cwd: Path, *args: str) -> str:
    result = subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


Files = dict[str, str | None]
Reply = dict[str, Any] | AgentError


def wrote_tests(files: Files | None = None, **changes: Any) -> tuple[Files, Reply]:
    output = {
        "status": "done",
        "summary": "tests",
        "criteria": [{"id": "AC-1", "tests": ["tests/test_add.py"]}],
    }
    return {"tests/test_add.py": GOOD_TEST} if files is None else files, output | changes


def code_done(files: Files | None = None, **changes: Any) -> tuple[Files, Reply]:
    return (
        {"calc.py": GOOD_CODE} if files is None else files,
        {"status": "done", "summary": "code"} | changes,
    )


def reviewed(problem: str = "") -> tuple[Files, Reply]:
    finding = {"severity": "blocking", "file": "calc.py", "problem": problem, "scenario": "always"}
    return {}, {
        "verdict": "request_changes" if problem else "approve",
        "criteria": [{"id": "AC-1", "met": True, "evidence": "calc.py:2"}],
        "findings": [finding] if problem else [],
    }


def diagnosed(cause: str) -> tuple[Files, Reply]:
    return {}, {"cause": cause, "explanation": f"it is {cause}"}


class FakeAgents:
    """Plays scripted replies per role. The last reply of a role repeats."""

    def __init__(self, **scripts: list[tuple[Files, Reply]]) -> None:
        self.scripts = {
            "test": [wrote_tests()],
            "coder": [code_done()],
            "reviewer": [reviewed()],
            "diagnosis": [diagnosed("missing_behavior")],
        } | scripts
        self.requests: list[AgentRequest] = []

    def prompts(self, role: Role) -> list[str]:
        return [request.prompt for request in self.requests if request.role == role]

    async def run(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        script = self.scripts[request.role]
        files, reply = script.pop(0) if len(script) > 1 else script[0]
        for name, content in files.items():
            path = request.cwd / name
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
        if isinstance(reply, AgentError):
            raise reply
        return AgentResult(reply, 0.5, request.transcript_path)


class FakePullRequests:
    def __init__(self) -> None:
        self.opened: dict[str, dict[str, Any]] = {}

    def open(self, repo: Path, *, branch: str, base: str, title: str, body: Path) -> str:
        self.opened[branch] = {"base": base, "title": title, "body": body.read_text()}
        return f"https://example.test/{branch}"


class Project:
    def __init__(self, root: Path) -> None:
        self.origin = root / "origin.git"
        self.repo = root / "repo"
        self.ticket = root / "ticket.md"
        self.ticket.write_text(TICKET)
        self.pull_requests = FakePullRequests()
        self.config: dict[str, Any] = {
            "commands": {"test": RUN_TESTS},
            "testPaths": ["tests/**"],
            "env": {"PY": sys.executable},
        }
        sh(root, "git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        sh(root, "git", "clone", "-q", str(self.origin), str(self.repo))
        self.push({"tests/test_base.py": "", "README.md": "calc\n"})

    def push(self, files: dict[str, str]) -> None:
        """Commit files straight to main, like another developer would."""
        for name, content in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        sh(self.repo, "git", "add", "-A")
        sh(self.repo, "git", "commit", "-qm", "change")
        sh(self.repo, "git", "push", "-q", "origin", "HEAD:main")

    def create(self, **options: Any) -> str:
        path = self.repo.parent / "config.json"
        path.write_text(json.dumps(self.config))
        return core.create_run(self.ticket, self.repo, path, **options)

    def resume(self, run_id: str, agents: FakeAgents) -> Run:
        return asyncio.run(core.resume(run_id, agents, self.pull_requests))

    def start(self, agents: FakeAgents) -> Run:
        return self.resume(self.create(), agents)

    def answer(self, run_id: str, action: str, message: str, agents: FakeAgents) -> Run:
        escalation = core.status(run_id).escalation
        assert escalation is not None
        core.answer(escalation.id, action, message, agents, self.pull_requests)
        return self.resume(run_id, agents)

    def show(self, run: Run, path: str) -> str:
        return sh(self.repo, "git", "show", f"{run.branch}:{path}")

    def pushed(self) -> list[str]:
        refs = sh(self.origin, "git", "for-each-ref", "--format=%(refname:short)", "refs/heads")
        return refs.splitlines()


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PTP_HOME", str(tmp_path / "ptp"))
    monkeypatch.setenv("PTP_NOTIFY", "0")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    # ptp drops GIT_* variables, so give it the same identity through HOME.
    home = tmp_path / "home"
    home.mkdir()
    text = "[user]\n\tname = Test\n\temail = test@example.test\n"
    (home / ".gitconfig").write_text(text)
    (tmp_path / "gitconfig").write_text(text)
    monkeypatch.setenv("HOME", str(home))


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


@pytest.fixture
def kind() -> Callable[[Run], str]:
    def get(run: Run) -> str:
        escalation = core.status(run.id).escalation
        return escalation.kind if escalation else ""

    return get
