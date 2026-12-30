"""Run child processes with a time limit, and never leave them running."""

import asyncio
import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# Everything else, including tokens and the SSH agent, stays with the orchestrator.
SAFE_ENV = ("HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR", "TERM", "TZ")


def base_env(extra: Sequence[str] = ()) -> dict[str, str]:
    return {name: os.environ[name] for name in (*SAFE_ENV, *extra) if name in os.environ}


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int
    timed_out: bool
    seconds: float

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


def process_started(pid: int) -> str:
    """The process start time, which tells a live child apart from a reused pid."""
    result = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    return result.stdout.strip()


def kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


async def run_process(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    output: Path,
    timeout_seconds: float,
    stdin: str = "",
    errors: Path | None = None,
    on_start: Callable[[int], None] | None = None,
) -> ProcessResult:
    """Output goes to a file, so a service left in the background can't block us on a pipe."""
    started = time.monotonic()
    with (
        output.open("wb") as out,
        errors.open("wb") if errors else contextlib.nullcontext(asyncio.subprocess.STDOUT) as err,
    ):
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            env=dict(env),
            stdin=asyncio.subprocess.PIPE,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        timed_out = False
        try:
            if on_start:
                on_start(process.pid)
            async with asyncio.timeout(timeout_seconds):
                assert process.stdin is not None
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    process.stdin.write(stdin.encode())
                    await process.stdin.drain()
                process.stdin.close()
                await process.wait()
        except TimeoutError:
            timed_out = True
        finally:
            if process.returncode is None:
                kill_group(process.pid)
                await process.wait()
    assert process.returncode is not None
    return ProcessResult(process.returncode, timed_out, time.monotonic() - started)


def tail(path: Path, limit: int = 12_000) -> str:
    with path.open("rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(max(0, size - limit))
        text = file.read().decode(errors="replace").strip()
    return f"[only the last {limit} bytes]\n{text}" if size > limit else text
