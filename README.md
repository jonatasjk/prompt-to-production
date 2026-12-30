# prompt-to-production

`ptp` takes a Markdown ticket and delivers a tested, reviewed pull request. It coordinates agents, but it runs every command and check itself. See the [design](docs/design.md).

**Status: stage 1.** One ticket per run, up to an open PR that you merge. Automatic merging and full RFCs come later.

## How it works

1. **Setup:** creates a worktree and checks that the base branch passes its own checks.
2. **Tests:** one agent writes tests from the ticket. They must fail because the behavior is missing.
3. **Code:** another agent implements the ticket. It can't change the tests.
4. **Review:** a third agent judges the diff against each acceptance criterion.
5. **Verification:** rebases on the latest base branch and runs everything again, including e2e.
6. **PR:** pushes the branch and opens a pull request with the evidence.

Failures go back to the right agent. When a limit is reached or a decision is yours, `ptp` stops and asks.

## Before you use it

> **There's no sandbox yet.** Agents only get file tools, limited to the worktree. But `ptp` runs your project's commands on your machine, and those execute code the agents wrote before you've seen it. Only use it with tickets and repos you trust.

You need macOS or Linux, [uv](https://docs.astral.sh/uv/), Git, a logged-in [Claude Code](https://code.claude.com/docs), and a logged-in [`gh`](https://cli.github.com) for opening PRs.

```sh
uv tool install .
```

## Usage

```sh
ptp run ticket.md --repo ../my-project
ptp status
ptp status <run-id>
ptp resume <run-id>
ptp answer <escalation-id> retry --message "Only support integers"
```

| `ptp run` option | Purpose |
|---|---|
| `--config <path>` | Use a config outside the target repo |
| `--rfc <path>` | Give the agents the RFC as context |
| `--no-pr` | Stop with a verified local branch and push nothing |

When a run stops for you, `ptp status <run-id>` shows the question, the evidence and the possible answers:

- `retry` continues, with your message passed to the agents. You can also commit a fix in the run's worktree first, and it's kept.
- `approve` accepts changes to sensitive files.
- `abort` ends the run. The branch and the evidence stay.

`ptp run`, `resume` and `answer` exit with 0 when finished, 3 when they need you, and 130 when interrupted.

## Tickets

```markdown
---
id: T-12
title: Sort menu items
depends_on: [T-10]
---

## Context
Why this is needed.

## Acceptance criteria
- AC-1: Dragging an item saves its new position
- AC-2: The order is the same after a reload
```

`depends_on` is only shown as a reminder for now.

## Project config

Add `ptp.config.json` to the target repo, or pass `--config`. The samples have complete examples for [Python](fixtures/python-api/ptp.config.json) and [Node with Docker Compose](fixtures/node-web/ptp.config.json).

| Key | Meaning |
|---|---|
| `commands.test` | Required. Runs the tests |
| `commands.setup`, `check`, `e2e` | Optional. Install dependencies, lint and type-check, and run e2e tests |
| `commands.start`, `stop` | Optional. Services the tests need. `start` must return once they're ready |
| `testPaths` | Required. Files only the test agent can change. Include test configuration too |
| `escalatePaths` | Files that need your approval. Dependency files, GitHub workflows and this config always do |
| `env` | Extra variables for commands. Values can use the variables below |
| `passEnv` | Names of your own environment variables to pass to commands. Others are hidden |
| `models` | Model per role: `test`, `coder`, `reviewer`, `diagnosis` |
| `baseBranch` | Defaults to `main` |
| `limits` | Rounds, time and budget. See [the defaults](src/ptp/config.py) |

Each run gets its own `PTP_PORT_0` to `PTP_PORT_9`, `COMPOSE_PROJECT_NAME`, `PTP_RUN_ID` and `TMPDIR`, so runs don't collide.

State and evidence are kept in `~/.ptp/runs/<run-id>/`. Set `PTP_HOME` to move them.

## Development

```sh
uv run ruff check .
uv run mypy
uv run pytest -n 4
```

Those tests use fake agents, so they're free. To run a sample project with real agents, without pushing anything:

```sh
scripts/try-fixture.sh python-api
scripts/try-fixture.sh node-web
```
