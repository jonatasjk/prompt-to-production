"""The real CLI and Claude runner, with small stand-ins for the claude and gh programs."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import GOOD_CODE, GOOD_TEST, Project
from ptp import core
from ptp.store import State

FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, pathlib, sys, time
prompt = sys.stdin.read()
here = pathlib.Path(__file__).parent
with (here / "claude.log").open("a") as log:
    log.write(json.dumps({{"args": sys.argv[1:], "env": dict(os.environ)}}) + "\\n")
if "write the tests" in prompt:
    pathlib.Path("tests/test_add.py").write_text({GOOD_TEST!r})
    out = {{"status": "done", "summary": "", "criteria": [{{"id": "AC-1", "tests": ["tests/test_add.py"]}}]}}
elif "implement this ticket" in prompt:
    if (here / "hang").exists():
        pathlib.Path("calc.py").write_text("unfinished")
        (here / "hanging").write_text(str(os.getpid()))
        time.sleep(60)
    pathlib.Path("calc.py").write_text({GOOD_CODE!r})
    out = {{"status": "done", "summary": ""}}
elif "review this change" in prompt:
    out = {{"verdict": "approve", "findings": [], "criteria": [{{"id": "AC-1", "met": True, "evidence": "calc.py:2"}}]}}
else:
    out = {{"cause": "missing_behavior", "explanation": ""}}
print(json.dumps({{"type": "system"}}))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "structured_output": out, "total_cost_usd": 0.25}}))
"""  # noqa: E501
FAKE_GH = """#!/bin/sh
echo "$@" >> "$(dirname "$0")/gh.log"
[ "$2" = create ] && echo https://github.test/pull/1
exit 0
"""


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "bin"
    directory.mkdir()
    for name, text in (("claude", FAKE_CLAUDE), ("gh", FAKE_GH)):
        (directory / name).write_text(text)
        (directory / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("SECRET_TOKEN", "hunter2")
    return directory


def ptp(*args: str) -> list[str]:
    return [sys.executable, "-m", "ptp.cli", *args]


def test_run_from_the_command_line(project: Project, programs: Path) -> None:
    (project.repo / "ptp.config.json").write_text(json.dumps(project.config))
    result = subprocess.run(
        ptp("run", str(project.ticket), "--repo", str(project.repo)), capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "https://github.test/pull/1" in result.stdout

    calls = [json.loads(line) for line in (programs / "claude.log").read_text().splitlines()]
    assert len(calls) == 4
    for call in calls:
        assert "--restricted" in call["args"]
        assert not any("Bash" in arg for arg in call["args"])
        assert "SECRET_TOKEN" not in call["env"]
    assert "--tools=Read,Glob,Grep" in calls[-1]["args"]  # The reviewer can't write.
    assert "pr create" in (programs / "gh.log").read_text()


@pytest.mark.parametrize("sent", [signal.SIGKILL, signal.SIGTERM, signal.SIGINT])
def test_killed_run_resumes(project: Project, programs: Path, sent: signal.Signals) -> None:
    run_id = project.create()
    (programs / "hang").touch()
    process = subprocess.Popen(ptp("resume", run_id), stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 30
    while not (programs / "hanging").exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    time.sleep(0.2)
    process.send_signal(sent)
    process.wait(timeout=20)
    (programs / "hang").unlink()

    result = subprocess.run(ptp("resume", run_id), capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert core.status(run_id).run.state == State.DONE
    with pytest.raises(ProcessLookupError):  # The orphaned agent is gone.
        os.kill(int((programs / "hanging").read_text()), 0)


def test_errors_are_short(project: Project) -> None:
    result = subprocess.run(
        ptp("run", str(project.ticket), "--repo", str(project.repo)), capture_output=True, text=True
    )
    assert result.returncode == 1
    assert result.stderr.startswith("ptp: No config at")
    assert "Traceback" not in result.stderr
