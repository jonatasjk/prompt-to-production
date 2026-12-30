# prompt-to-production: design

Status: stage 1 is built, with two checks left (see section 13). Stages 2 and 3 are planned. Last updated: 2026-12-30.

## 1. Goal

Give `ptp` an RFC and its tickets, and get back tested, reviewed code merged into `main`. A human approves the plan at the start and is only interrupted for decisions that need one.

`ptp` works with any Git project hosted on GitHub, whatever its language or stack. Everything it needs to know about a project comes from a config file.

**Success means:**

- Every merged ticket has passed the same gates, in the same order.
- Every gate decision can be traced to evidence: an exit code, a diff or a structured verdict.
- A crashed or stopped run resumes where it left off.
- When the system can't finish safely, it stops and asks.

**Out of scope for now:** production deploys, writing RFCs, a web application, and running on more than one machine.

## 2. Main decisions

| Decision | Reason |
|---|---|
| The coordinator is a program, not an agent | Code can't skip a gate, lose track over a long run, or accept a claim without proof |
| Agents only do work that needs judgment | Running tests, rebasing and merging are commands. Agents step in when those fail |
| The orchestrator runs every check itself | An agent saying "tests pass" is not evidence |
| Tests are written before the code, by a different agent | The coder can't shape the tests to fit its implementation |
| Coding is parallel, merging is serial | Each change is tested against the exact `main` it will join |
| The orchestrator and agent code are written in Python | One language for the CLI, state machine and agent runners |
| The orchestrator knows nothing about the target's stack | It only runs configured commands and reads exit codes, so any project can be used |
| Tickets are Markdown files in stage 1 | No tracker integration is needed, and tickets can be versioned and reviewed |
| Agents get file tools but no shell | Only the orchestrator runs commands, so an agent can't push, install packages or touch Git |
| No web application at first | The CLI, herdr and GitHub PRs cover one user on one machine. See section 12 |
| Agents sit behind one interface | Claude Code and pi can be swapped per role |
| herdr is for visibility and alerts only | Workflow state stays in one place, owned by the orchestrator |

## 3. Architecture

```
RFC + tickets
      |
      v
   Planner (agent) --> human approves the plan
      |
      v
   Scheduler: starts tickets whose dependencies are done
      |
      +--> Ticket pipeline (worktree A) --+
      +--> Ticket pipeline (worktree B) --+--> Merge queue --> main --> e2e on main
      +--> Ticket pipeline (worktree C) --+     (serial)
                    |
                    v
            Escalations --> human
```

| Component | Responsibility |
|---|---|
| CLI | Start, inspect, resume and answer runs |
| Planner | Turn the RFC and tickets into a dependency graph with testable criteria |
| Scheduler | Start ready tickets, up to the concurrency limit |
| Ticket pipeline | Move one ticket through its states and enforce the gates |
| Agent runner | Call Claude Code or pi, apply limits, and validate the output |
| Environment manager | Create and remove worktrees, ports, databases and Compose projects |
| Merge queue | Rebase, verify, merge, check `main`, and revert if needed |
| State store | Save state, attempts, costs and evidence |
| Notifier | Tell the human when a decision is needed |

### Where it runs

| Part | Where |
|---|---|
| `ptp` | On the developer's machine, as a Python CLI installed with uv |
| The project's services | Docker Compose or anything else the project uses, isolated per run |
| Agents and project commands, stage 1 | On the developer's machine, in the run's worktree |
| Agents and project commands, from stage 2 | In a disposable container per ticket |

`ptp` itself doesn't run in Docker Compose. It isn't a long-running service, it would need the Docker socket, which gives root access to the host, and it uses local logins that agents shouldn't reach.

## 4. Ticket pipeline

This is the full pipeline. Stage 1 goes from `VERIFYING` to `OPENING_PR` and then `DONE`, and a human merges.

| State | Actor | Gate to leave the state |
|---|---|---|
| `PENDING` | Scheduler | All dependencies are `DONE` and a slot is free |
| `SETUP` | Script | Environment starts and the existing tests pass on a clean checkout |
| `WRITING_TESTS` | Test agent | New tests fail because the behavior is missing, not because of a syntax or setup error |
| `CODING` | Coding agent | Tests, lint and type checks pass, and protected test files are unchanged |
| `REVIEWING` | Review agent | No blocking findings |
| `READY` | Merge queue | The ticket reaches the front of the queue |
| `VERIFYING` | Script | Rebased on the latest `main`; all tests and e2e pass |
| `MERGING` | Script | CI is green and the merge succeeds |
| `CHECKING_MAIN` | Script | E2e passes on `main` |
| `DONE` | - | - |

Any state can move to `ESCALATED`. After the human answers, the ticket resumes from the state it left. A human can also commit a fix in the worktree before answering, and the run keeps it. Aborting moves the ticket to `ABORTED`.

**What happens on failure**

| Failure | Next step |
|---|---|
| Existing tests fail during `SETUP` | Escalate: the baseline is broken |
| New tests already pass before coding | Back to the test agent. Escalate if the behavior already exists |
| Tests, lint or types fail during `CODING` | Back to the coder with the output |
| Coder disputes a test | Test agent decides against the ticket. Escalate if they still disagree |
| Blocking review findings | Back to the coder, then rerun checks and review |
| Rebase conflict | Resolver agent, then rerun checks and review |
| Tests or e2e fail during `VERIFYING` | A diagnosis agent classifies it as a code, test or environment problem, and the ticket goes to the matching role |
| E2E fails on `main` | See section 8 |

**Default limits:** 3 test rounds, 3 coding rounds, 2 review rounds, 2 returns from verification, 2 conflict resolution attempts (stage 2), plus a time limit and budget for each agent call and each ticket. Reaching a limit escalates.

## 5. Agent roles

| Role | Sees | Can write | Returns |
|---|---|---|---|
| Planner | RFC, tickets, repo | Nothing | Dependency graph, criteria, risk, predicted files |
| Test agent | Ticket, relevant RFC sections, repo | Test files only | Tests mapped to acceptance criteria |
| Coding agent | Ticket, RFC sections, tests, failure output | Everything except protected test files | Summary, or a test dispute |
| Review agent | RFC sections, ticket, diff, check results | Nothing | Structured verdict |
| Resolver | Both tickets, both diffs, conflicts | Conflicted files | Resolution and reasoning |
| Diagnosis agent | Failing output, diff, logs | Nothing | Cause and the role that should fix it |

- Agents can only read, search and, for the test and coding roles, edit files in the worktree. The cost is that the coder sees test results only between rounds. Once agents run in containers, giving the coder a shell there is worth reconsidering.
- Each call starts with fresh context. The reviewer never sees the coder's reasoning.
- Write limits are enforced by the orchestrator, which checks the diff after each call. Prompts alone aren't enough.
- The orchestrator makes the commits, so each step is a clean checkpoint.

**Runner interface**

```python
@dataclass(frozen=True)
class AgentRequest:
    role: Role
    prompt: str
    cwd: Path
    output_schema: dict[str, Any]
    max_budget_usd: float
    timeout_seconds: float
    transcript_path: Path
    model: str | None


@dataclass(frozen=True)
class AgentResult:
    output: dict[str, Any]  # validated against output_schema
    cost_usd: float | None
    transcript_path: Path


class AgentRunner(Protocol):
    async def run(self, request: AgentRequest) -> AgentResult: ...
```

The runners call the agent CLIs as subprocesses, so Claude Code and pi work the same way.

- **Claude Code:** `claude -p` with `--output-format json`, `--json-schema`, `--max-budget-usd`, `--restricted`, and per-role tool flags. The budget is a stop threshold and a run can slightly exceed it.
- **pi:** `pi -p --mode json`, with the tool allowlist set per role. The orchestrator validates the output and enforces limits itself.

**Review verdict**

```json
{
  "verdict": "approve | request_changes",
  "criteria": [{ "id": "AC-1", "met": true, "evidence": "src/orders.ts:42" }],
  "findings": [
    {
      "severity": "blocking | minor",
      "file": "src/orders.ts",
      "line": 57,
      "problem": "Total ignores the discount when quantity is 0",
      "scenario": "Cart with a coupon and an empty line item"
    }
  ]
}
```

Only `blocking` findings send work back. Minor ones are listed in the PR.

## 6. Inputs

**Ticket**

In stage 1, each ticket is a Markdown file. It can live in the target repo or anywhere else on disk, because `ptp run` takes a path. The run keeps its own copy, so later edits don't affect work in progress.

```markdown
---
id: T-12
title: Sort menu items
depends_on: [T-10]
---

## Context
Why this is needed, with a link to the RFC section.

## Acceptance criteria
- AC-1: Dragging an item saves its new position
- AC-2: The order is the same after a reload

## Out of scope
- Sorting categories
```

The planner adds `risk` and `predicted_files`. Changing the RFC or an approved ticket requires a new approval.

**Target project config**

Read from `ptp.config.json` in the target repo, or from a file passed with `--config`, so a project can be tried without changing it.

```json
{
  "baseBranch": "main",
  "commands": {
    "setup": "npm ci",
    "start": "docker compose up -d --wait",
    "stop": "docker compose down -v",
    "check": "npm run lint && npm run typecheck",
    "test": "npm test",
    "e2e": "npm run e2e"
  },
  "testPaths": ["tests/**", "e2e/**", "**/*.test.ts"],
  "escalatePaths": ["migrations/**", "infra/**", "**/auth/**"],
  "env": { "PORT": "${PTP_PORT_0}" },
  "limits": {
    "parallelTickets": 3,
    "codingRounds": 3,
    "reviewRounds": 2,
    "ticketBudgetUsd": 20
  }
}
```

This example is for a Node project. A Python project might use `uv sync`, `ruff check .` and `pytest` instead.

- Commands can be any shell command. Only the exit code decides whether a check passed; the output is passed to agents as text.
- `test` is required. The others are optional, and a missing one is skipped and noted in the PR.
- Without an `e2e` command, `ptp` can open PRs but never merges automatically.
- Docker isn't required. Projects without services can leave out `start` and `stop`.

## 7. Parallel work

**Tickets**

- A ticket starts when its dependencies are `DONE`, meaning merged and checked on `main`.
- Tickets predicted to change the same area heavily run one after the other.
- The first limit is 3 tickets at once.

**Sub-tasks**

Not supported at first: one coding agent handles each ticket. Tickets that seem to need several parallel sub-tasks should normally be split. If we add them later, they need an agreed contract, separate files, and one worktree each, merged into the ticket branch.

**Isolation**

Each ticket gets its own:

- worktree and branch, named after the run (`ptp/t-12-3f9a2c`), so a ticket can be run again
- port range, passed through environment variables
- database and Compose project name, if the project uses them
- logs and temporary files

To run several tickets at once, a project with services must read its ports and database settings from the environment. That may need a small change in the project first.

## 8. Merge queue

One ticket at a time:

1. Fetch and rebase onto `origin/main`.
2. If there is a conflict, call the resolver. Review any code it changed.
3. Run all checks, tests and e2e, even if the rebase was clean.
4. Push, wait for CI, and squash-merge the PR. If `main` moved in the meantime, start again from step 1.
5. Run e2e on the merged `main`.
6. Mark the ticket `DONE` and take the next one.

**If `main` fails:** pause the queue and rerun e2e once. If it passes, record a flaky test and continue. If it fails again, revert the squash commit, confirm `main` is green, reopen the ticket and escalate. The queue stays paused until `main` is green.

`ptp` has its own queue because GitHub's isn't available for every project: it needs an organization-owned repo, and Enterprise Cloud if private.

Throughput is limited by this queue. If verifying and checking `main` takes 15 minutes in total, the maximum is 4 merges an hour, regardless of how many agents are coding.

## 9. State and evidence

State lives outside the target repo's tracked files, under `~/.ptp/runs/<run-id>/`:

```
ticket.md, rfc.md     copies of the inputs
config.json           copy of the project config
state.sqlite          state, verdicts, attempts, exit codes, costs, escalations
transcripts/          one file per agent call
checks/               command output
worktree/             removed when the run ends
```

In stage 1, a run is one ticket. Stage 3 adds the plan and groups its tickets.

- State is saved after every step. An interrupted step starts again from the last saved commit.
- Steps must be safe to repeat. For example, on resume the queue checks whether the PR was already merged before merging it.
- `ptp resume` first stops any process left by a killed run, then returns the worktree to the last saved commit.

## 10. Human involvement

**Always required**

- Approving the plan
- Changes in `escalatePaths`, such as migrations, auth, payments and infrastructure
- Dependency files, CI workflows and `ptp.config.json`, always
- Any ticket that reaches a limit
- Unclear or contradictory requirements

**An escalation contains** the question, what was tried, the evidence, the options and a recommendation. Stage 1 shows it in the CLI and as a macOS notification. herdr alerts come later. From stage 3, other tickets keep running.

Changes to sensitive files are escalated before any command runs with them. Approval covers that exact content, so a later change to the same file asks again.

## 11. Security

- Agents get no production secrets. Their environment is built from an allowlist, not inherited.
- Only the merge step has credentials to push or merge.
- On a developer machine, agents could still reach local SSH keys and the `gh` login. Before auto-merge is enabled, they must run in a container that blocks this.
- The project's commands need the same container, because tests execute code the agents wrote. Only `ptp`, with its Git and GitHub credentials, stays outside.
- **Accepted risk in stage 1:** that code runs on the developer's machine before anyone has seen it. Only use trusted tickets and repos.
- Tickets, web pages and dependencies are untrusted input and can contain instructions aimed at agents. Limited permissions are the main defense.
- Agents can't change `ptp.config.json`, CI workflows or the orchestrator without escalating.

## 12. Interface

### CLI

| Command | Purpose | Stage |
|---|---|---|
| `ptp run <ticket.md> --repo <path> [--config <path>] [--rfc <path>] [--no-pr]` | Run one ticket | 1 |
| `ptp status [run-id]` | Show states, attempts and cost | 1 |
| `ptp resume <run-id>` | Continue after a stop or crash | 1 |
| `ptp answer <escalation-id> retry\|approve\|abort [--message <text>]` | Answer an escalation and continue | 1 |
| `ptp plan <rfc.md> <tickets-dir>` | Create a plan for approval | 3 |
| `ptp start <plan>` | Run an approved plan | 3 |

### Web application

Not needed for stages 1 to 3. The CLI shows status and takes answers, herdr shows live activity, and PRs hold the results.

It becomes worthwhile if several people need to follow runs or answer escalations, or if runs move to a server. To keep that option cheap, the CLI is a thin layer over a Python core that owns all logic and state. A web API could later use the same core.

## 13. Delivery stages

### Test projects

`ptp` is tested on small sample projects kept in this repo under `fixtures/`, not on one real product:

- a Python API with unit tests and no Docker
- a Node web app with a database, Docker Compose and browser e2e tests

Each is copied into a temporary Git repo for a test run. Most orchestrator tests use a fake agent runner with scripted responses, so they are fast, repeatable and free. `scripts/try-fixture.sh` runs a sample with real agents, without pushing anything.

### Stage 1: one ticket to a PR

Includes the CLI, state store, agent runner for Claude Code, isolated environment, and the pipeline through `VERIFYING`. It then opens a PR for a human to merge. A rebase conflict escalates.

Done when:

- [x] A Markdown ticket goes from file to verified branch without manual coding, on both sample projects
- [ ] A real PR is opened on GitHub (so far only tested with a stand-in for `gh`)
- [x] Both use the same orchestrator code, with only the config differing
- [ ] It also works on one real project outside this repo
- [x] Killing the process in any state and resuming works
- [x] A coder's change to a protected test is detected and rejected
- [x] Reaching a limit creates an escalation
- [x] The PR shows the criteria, check results, review and cost
- [x] Two runs on the same project don't collide

### Stage 2: automatic merge for low-risk tickets

Adds containers for agents and project commands, the serial merge queue, conflict resolver, e2e on `main`, automatic revert, and pi as a second runner.

Done when:

- [ ] Low-risk tickets merge without a human
- [ ] A deliberately broken merge is detected and reverted
- [ ] Changes in `escalatePaths` never merge automatically
- [ ] Agents can't push to `main`, confirmed by trying

### Stage 3: full RFC

Adds the planner, plan approval, scheduler and parallel tickets.

Done when:

- [ ] An RFC with at least 5 tickets, some dependent, is completed
- [ ] 3 tickets run at once without environment collisions
- [ ] One escalated ticket doesn't block independent tickets

**Moving to the next stage** depends on results: PRs rarely need correction, and the target project's e2e suite is reliable.

## 14. Metrics

- Tickets finished without human help
- Human corrections per PR
- Coding and review rounds per ticket
- Reverts and bugs found after merge
- Cost and elapsed time per ticket
- Flaky e2e runs

## 15. Risks

| Risk | Response |
|---|---|
| Weak or flaky e2e suite | Fix it before stage 2. Autonomy depends on it |
| Tests encode a misunderstanding of the ticket | Testable criteria, plan approval, and review against the ticket as well as the tests |
| Reviewer and coder share blind spots | Use a different model for review and compare results |
| Cost grows through retries | Limits per call and per ticket |
| Semantic conflicts between tickets | Full verification after every rebase |
| Local machine runs out of resources | Concurrency limit, and removal of finished environments |
