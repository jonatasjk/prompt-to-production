"""Saved state for one run. Everything needed to resume is here or in Git."""

import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class State(StrEnum):
    PENDING = "PENDING"
    SETUP = "SETUP"
    WRITING_TESTS = "WRITING_TESTS"
    CODING = "CODING"
    REVIEWING = "REVIEWING"
    VERIFYING = "VERIFYING"
    OPENING_PR = "OPENING_PR"
    DONE = "DONE"
    ESCALATED = "ESCALATED"
    ABORTED = "ABORTED"


STOPPED = (State.DONE, State.ESCALATED, State.ABORTED)


class Step(StrEnum):
    """Position inside WRITING_TESTS and CODING, saved so finished agent work isn't redone."""

    AGENT = "agent"
    CHECKS = "checks"


@dataclass
class Run:
    id: str
    ticket_id: str
    title: str
    repo: str
    base_branch: str
    branch: str
    budget_usd: float
    time_limit_seconds: float
    open_pr: bool = True
    state: State = State.PENDING
    step: Step = Step.AGENT
    # The commit to return to before each step. Anything after it is unfinished work.
    checkpoint: str = ""
    base_sha: str = ""
    feedback: str = ""
    repairing_tests: bool = False
    test_rounds: int = 0
    coding_rounds: int = 0
    review_rounds: int = 0
    verify_rounds: int = 0
    disputes: int = 0
    totals: dict[str, int] = field(default_factory=dict)
    guidance: list[str] = field(default_factory=list)
    approved: list[str] = field(default_factory=list)
    test_map: dict[str, list[str]] = field(default_factory=dict)
    review: dict[str, Any] = field(default_factory=dict)
    checks: dict[str, str] = field(default_factory=dict)
    port_base: int = 0
    pr_url: str = ""


@dataclass(frozen=True)
class Escalation:
    id: str
    kind: str
    return_state: State
    question: str
    evidence: str
    recommendation: str
    details: dict[str, Any]
    answer: str | None


SCHEMA = """
CREATE TABLE IF NOT EXISTS run (one INTEGER PRIMARY KEY CHECK (one = 1), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transitions (
    at REAL NOT NULL, state TEXT NOT NULL, step TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, started REAL NOT NULL,
    seconds REAL, outcome TEXT, cost_usd REAL, log TEXT NOT NULL, pid INTEGER, pid_started TEXT
);
CREATE TABLE IF NOT EXISTS escalations (
    number INTEGER PRIMARY KEY, kind TEXT NOT NULL, return_state TEXT NOT NULL,
    question TEXT NOT NULL, evidence TEXT NOT NULL, recommendation TEXT NOT NULL,
    details TEXT NOT NULL, answer TEXT
);
"""


class Store:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path, timeout=30)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def save(self, run: Run) -> None:
        with self._db:
            self._save(run)

    def _save(self, run: Run) -> None:
        self._db.execute(
            "INSERT INTO run VALUES (1, ?) ON CONFLICT (one) DO UPDATE SET data = excluded.data",
            (json.dumps(asdict(run)),),
        )
        self._db.execute(
            "INSERT INTO transitions VALUES (?, ?, ?)", (time.time(), run.state, run.step)
        )

    def load(self) -> Run:
        row = self._db.execute("SELECT data FROM run").fetchone()
        if row is None:
            raise LookupError("This run was never fully created")
        data = json.loads(row["data"])
        data["state"], data["step"] = State(data["state"]), Step(data["step"])
        return Run(**data)

    def begin_attempt(self, kind: str, name: str, log: Path) -> int:
        with self._db:
            cursor = self._db.execute(
                "INSERT INTO attempts (kind, name, started, log) VALUES (?, ?, ?, ?)",
                (kind, name, time.time(), str(log)),
            )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def attempt_process(self, attempt: int, pid: int, pid_started: str) -> None:
        with self._db:
            self._db.execute(
                "UPDATE attempts SET pid = ?, pid_started = ? WHERE id = ?",
                (pid, pid_started, attempt),
            )

    def end_attempt(
        self, attempt: int, outcome: str, seconds: float, cost_usd: float | None = None
    ) -> None:
        with self._db:
            self._db.execute(
                "UPDATE attempts SET outcome = ?, seconds = ?, cost_usd = ? WHERE id = ?",
                (outcome, seconds, cost_usd, attempt),
            )

    def attempts(self) -> list[sqlite3.Row]:
        return self._db.execute("SELECT * FROM attempts ORDER BY id").fetchall()

    def usage(self) -> tuple[float, float]:
        """Total cost in USD and total active seconds."""
        row = self._db.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS cost, COALESCE(SUM(seconds), 0) AS seconds"
            " FROM attempts"
        ).fetchone()
        return float(row["cost"]), float(row["seconds"])

    def escalate(
        self,
        run: Run,
        kind: str,
        question: str,
        evidence: str,
        recommendation: str,
        details: dict[str, Any],
    ) -> Escalation:
        return_state = run.state
        run.state = State.ESCALATED
        with self._db:
            self._db.execute(
                "INSERT INTO escalations"
                " (kind, return_state, question, evidence, recommendation, details)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (kind, return_state, question, evidence, recommendation, json.dumps(details)),
            )
            self._save(run)
        escalation = self.open_escalation(run.id)
        assert escalation is not None
        return escalation

    def open_escalation(self, run_id: str) -> Escalation | None:
        row = self._db.execute(
            "SELECT * FROM escalations WHERE answer IS NULL ORDER BY number DESC"
        ).fetchone()
        if row is None:
            return None
        return Escalation(
            id=f"{run_id}.{row['number']}",
            kind=row["kind"],
            return_state=State(row["return_state"]),
            question=row["question"],
            evidence=row["evidence"],
            recommendation=row["recommendation"],
            details=json.loads(row["details"]),
            answer=row["answer"],
        )

    def answer(self, run: Run, escalation: Escalation, answer: str) -> None:
        number = int(escalation.id.rsplit(".", 1)[1])
        with self._db:
            self._db.execute("UPDATE escalations SET answer = ? WHERE number = ?", (answer, number))
            self._save(run)
