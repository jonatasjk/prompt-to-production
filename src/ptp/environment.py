"""Isolated ports, names and variables for one run."""

import contextlib
import fcntl
import hashlib
import os
import random
import socket
from collections.abc import Iterator
from pathlib import Path
from string import Template

from ptp.config import ProjectConfig
from ptp.process import base_env

PORTS_PER_RUN = 10


def home() -> Path:
    return Path(os.environ.get("PTP_HOME") or Path.home() / ".ptp")


class LockedError(Exception):
    pass


@contextlib.contextmanager
def lock(path: Path, *, wait: bool) -> Iterator[None]:
    """A lock the system releases if the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise LockedError(f"{path} is in use by another ptp process") from None
        yield


def repo_lock(repo: Path) -> contextlib.AbstractContextManager[None]:
    name = hashlib.sha256(str(repo).encode()).hexdigest()[:16]
    return lock(home() / "locks" / name, wait=True)


def _is_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def claim_ports(run_id: str) -> int:
    """Reserve a block of ports across all runs. Below macOS and Linux ephemeral ranges."""
    directory = home() / "ports"
    directory.mkdir(parents=True, exist_ok=True)
    for claimed in directory.iterdir():
        if claimed.read_text() == run_id:
            return int(claimed.name)
    bases = list(range(20_000, 30_000, PORTS_PER_RUN))
    random.shuffle(bases)
    for base in bases:
        if not all(_is_free(port) for port in range(base, base + PORTS_PER_RUN)):
            continue
        try:
            with (directory / str(base)).open("x") as file:
                file.write(run_id)
        except FileExistsError:
            continue
        return base
    raise RuntimeError("No free ports between 20000 and 29999")


def release_ports(base: int, run_id: str) -> None:
    claim = home() / "ports" / str(base)
    if claim.is_file() and claim.read_text() == run_id:
        claim.unlink()


def command_env(config: ProjectConfig, run_id: str, port_base: int, tmp: Path) -> dict[str, str]:
    tmp.mkdir(exist_ok=True)
    env = base_env(config.pass_env)
    env |= {
        "CI": "1",
        "TMPDIR": str(tmp),
        "PTP_RUN_ID": run_id,
        "COMPOSE_PROJECT_NAME": f"ptp-{run_id}",
        **{f"PTP_PORT_{i}": str(port_base + i) for i in range(PORTS_PER_RUN)},
    }
    return env | {name: Template(value).safe_substitute(env) for name, value in config.env.items()}
