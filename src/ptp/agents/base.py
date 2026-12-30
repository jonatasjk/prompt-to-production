"""The interface every agent CLI sits behind."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol


class Role(StrEnum):
    TEST = "test"
    CODER = "coder"
    REVIEWER = "reviewer"
    DIAGNOSIS = "diagnosis"

    @property
    def can_write(self) -> bool:
        return self in (Role.TEST, Role.CODER)


@dataclass(frozen=True)
class AgentRequest:
    role: Role
    prompt: str
    cwd: Path
    output_schema: dict[str, Any]
    max_budget_usd: float
    timeout_seconds: float
    transcript_path: Path
    model: str | None = None
    on_start: Callable[[int], None] | None = None


@dataclass(frozen=True)
class AgentResult:
    output: dict[str, Any]  # Validated against output_schema.
    cost_usd: float | None
    transcript_path: Path


class AgentError(Exception):
    def __init__(self, message: str, *, cost_usd: float | None = None, retry: bool = True) -> None:
        super().__init__(message)
        self.cost_usd = cost_usd
        self.retry = retry


class AgentRunner(Protocol):
    async def run(self, request: AgentRequest) -> AgentResult: ...
