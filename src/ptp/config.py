"""Target project configuration. This is all ptp knows about a project's stack."""

import json
from dataclasses import dataclass, field, fields
from pathlib import Path, PurePosixPath
from typing import Any

CONFIG_NAME = "ptp.config.json"

# Changing these can alter what runs on the machine or how gates behave, so a human decides.
DEPENDENCY_FILES = (
    "**/package.json",
    "**/package-lock.json",
    "**/npm-shrinkwrap.json",
    "**/yarn.lock",
    "**/pnpm-lock.yaml",
    "**/pnpm-workspace.yaml",
    "**/bun.lock",
    "**/bun.lockb",
    "**/.npmrc",
    "**/pyproject.toml",
    "**/uv.lock",
    "**/poetry.lock",
    "**/Pipfile",
    "**/Pipfile.lock",
    "**/setup.py",
    "**/setup.cfg",
    "**/requirements*.txt",
    "**/go.mod",
    "**/go.sum",
    "**/Cargo.toml",
    "**/Cargo.lock",
    "**/Gemfile",
    "**/Gemfile.lock",
    "**/composer.json",
    "**/composer.lock",
    "**/pom.xml",
    "**/*.gradle",
    "**/*.gradle.kts",
    "**/*.csproj",
)
ALWAYS_ESCALATE = (CONFIG_NAME, ".github/**", ".gitlab-ci.yml", *DEPENDENCY_FILES)

COMMAND_NAMES = ("setup", "start", "stop", "check", "test", "e2e")
ROLES = ("test", "coder", "reviewer", "diagnosis")


class ConfigError(Exception):
    pass


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    # Case-insensitive because macOS file systems usually are: Tests/a.py is tests/a.py there.
    pure = PurePosixPath(path.lower())
    return any(pure.full_match(pattern.lower()) for pattern in patterns)


@dataclass(frozen=True)
class Limits:
    parallelTickets: int = 3  # Accepted now, used from stage 3.
    testRounds: int = 3
    codingRounds: int = 3
    reviewRounds: int = 2
    verifyRounds: int = 2
    ticketBudgetUsd: float = 20
    agentBudgetUsd: float = 5
    agentTimeoutMinutes: float = 30
    commandTimeoutMinutes: float = 20
    ticketTimeoutMinutes: float = 240


@dataclass(frozen=True)
class ProjectConfig:
    commands: dict[str, str]
    test_paths: tuple[str, ...]
    base_branch: str = "main"
    escalate_paths: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    pass_env: tuple[str, ...] = ()
    models: dict[str, str] = field(default_factory=dict)
    limits: Limits = Limits()

    def is_test(self, path: str) -> bool:
        return matches(path, self.test_paths)

    def is_sensitive(self, path: str) -> bool:
        return matches(path, self.escalate_paths + ALWAYS_ESCALATE)


def _strings(data: dict[str, Any], key: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f"{key} must be a list of non-empty strings")
    return tuple(value)


def _string_map(data: dict[str, Any], key: str) -> dict[str, str]:
    value = data.get(key, {})
    if not isinstance(value, dict) or not all(isinstance(v, str) and v for v in value.values()):
        raise ConfigError(f"{key} must map names to non-empty strings")
    return dict(value)


def _reject_unknown(section: str, given: Any, allowed: tuple[str, ...]) -> None:
    unknown = sorted(set(given) - set(allowed))
    if unknown:
        raise ConfigError(f"Unknown {section}: {', '.join(unknown)}")


def parse_config(data: Any) -> ProjectConfig:
    if not isinstance(data, dict):
        raise ConfigError("The config must be a JSON object")
    _reject_unknown(
        "config keys",
        data,
        (
            "baseBranch",
            "commands",
            "testPaths",
            "escalatePaths",
            "env",
            "passEnv",
            "models",
            "limits",
        ),
    )
    commands = _string_map(data, "commands")
    _reject_unknown("commands", commands, COMMAND_NAMES)
    if "test" not in commands:
        raise ConfigError("commands.test is required")
    test_paths = _strings(data, "testPaths")
    if not test_paths:
        raise ConfigError("testPaths is required: it decides which files the coder can't change")
    models = _string_map(data, "models")
    _reject_unknown("models", models, ROLES)

    raw_limits = data.get("limits", {})
    if not isinstance(raw_limits, dict):
        raise ConfigError("limits must be an object")
    _reject_unknown("limits", raw_limits, tuple(f.name for f in fields(Limits)))
    for name, value in raw_limits.items():
        whole = name == "parallelTickets" or name.endswith("Rounds")
        valid = isinstance(value, int) or (isinstance(value, float) and not whole)
        if isinstance(value, bool) or not valid or value <= 0:
            kind = "whole number" if whole else "number"
            raise ConfigError(f"limits.{name} must be a positive {kind}")

    base_branch = data.get("baseBranch", "main")
    if not isinstance(base_branch, str) or not base_branch or base_branch.startswith("-"):
        raise ConfigError("baseBranch must be a branch name")
    return ProjectConfig(
        commands=commands,
        test_paths=test_paths,
        base_branch=base_branch,
        escalate_paths=_strings(data, "escalatePaths"),
        env=_string_map(data, "env"),
        pass_env=_strings(data, "passEnv"),
        models=models,
        limits=Limits(**raw_limits),
    )


def load_config(path: Path) -> ProjectConfig:
    try:
        return parse_config(json.loads(path.read_text()))
    except FileNotFoundError:
        raise ConfigError(f"No config at {path}. Add {CONFIG_NAME} or pass --config") from None
    except json.JSONDecodeError as error:
        raise ConfigError(f"{path} is not valid JSON: {error}") from None
