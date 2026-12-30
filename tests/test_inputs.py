from typing import Any

import pytest

from ptp.config import ConfigError, parse_config
from ptp.ticket import TicketError, parse_ticket

VALID: dict[str, Any] = {"commands": {"test": "true"}, "testPaths": ["tests/**", "**/*.test.ts"]}


def test_ticket_is_parsed() -> None:
    ticket = parse_ticket(
        "---\nid: T-12\ntitle: Sort items\ndepends_on: [T-10]\n---\n\n## Context\n- AC-9: not one\n"
        "\n## Acceptance criteria\n- AC-1: Dragging saves\n  the position\n- [ ] AC-2: Survives\n"
        "\n## Out of scope\n- AC-3: neither\n"
    )
    assert ticket.id == "T-12"
    assert ticket.depends_on == ("T-10",)
    assert ticket.criteria == {"AC-1": "Dragging saves the position", "AC-2": "Survives"}


@pytest.mark.parametrize(
    "text",
    [
        "no front matter",
        "---\nid: T-1\ntitle: x\n---\nno criteria",
        "---\nid: ../x\ntitle: x\n---\n## Acceptance criteria\n- AC-1: a",
        "---\nid: T-1\n---\n## Acceptance criteria\n- AC-1: a",
        "---\nid: T-1\ntitle: x\n---\n## Acceptance criteria\n- AC-1: a\n- AC-1: b",
    ],
)
def test_bad_tickets_are_rejected(text: str) -> None:
    with pytest.raises(TicketError):
        parse_ticket(text)


@pytest.mark.parametrize(
    ("path", "is_test", "is_sensitive"),
    [
        ("tests/a.py", True, False),
        ("Tests/deep/a.py", True, False),
        ("src/x.test.ts", True, False),
        ("src/x.ts", False, False),
        ("package.json", False, True),
        ("apps/web/package.json", False, True),
        (".github/workflows/ci.yml", False, True),
        ("ptp.config.json", False, True),
        ("src/auth/login.py", False, True),
    ],
)
def test_paths_are_classified(path: str, is_test: bool, is_sensitive: bool) -> None:
    config = parse_config(VALID | {"escalatePaths": ["**/auth/**"]})
    assert config.is_test(path) == is_test
    assert config.is_sensitive(path) == is_sensitive


@pytest.mark.parametrize(
    "change",
    [
        {"commands": {}},
        {"commands": {"test": "true", "tset": "x"}},
        {"testPaths": []},
        {"testPaths": "tests/**"},
        {"typo": 1},
        {"limits": {"codingRounds": 0}},
        {"limits": {"codingRounds": 1.5}},
        {"limits": {"ticketBudgetUsd": True}},
        {"models": {"planner": "opus"}},
        {"baseBranch": "--upload-pack=x"},
    ],
)
def test_bad_configs_are_rejected(change: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        parse_config(VALID | change)
