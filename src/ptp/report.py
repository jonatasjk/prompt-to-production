"""Pull request text."""

from ptp.config import ProjectConfig
from ptp.store import Run
from ptp.ticket import Ticket


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def pull_request_body(
    run: Run, ticket: Ticket, config: ProjectConfig, cost: float, seconds: float
) -> str:
    evidence = {item["id"]: item["evidence"] for item in run.review["criteria"]}
    lines = [
        f"Implements {ticket.id}: {ticket.title}",
        "",
        "## Acceptance criteria",
        "",
        "| Criterion | Tests | Review evidence |",
        "|---|---|---|",
    ]
    for key, text in ticket.criteria.items():
        tests = "<br>".join(f"`{_cell(name)}`" for name in run.test_map[key])
        lines.append(f"| **{key}** {_cell(text)} | {tests} | {_cell(evidence[key])} |")

    lines += [
        "",
        "## Checks",
        "",
        f"Run on this branch, rebased on `{run.base_branch}` at `{run.base_sha[:9]}`.",
        "",
    ]
    for name in ("check", "test", "e2e"):
        if name in config.commands:
            lines.append(f"- {name}: {run.checks.get(name, 'not run')}")
        else:
            lines.append(f"- {name}: **skipped**, the project has no {name} command")

    lines += ["", "## Review", "", "No blocking findings."]
    findings = run.review["findings"]
    if findings:
        lines += ["", "Minor findings:", ""]
        for finding in findings:
            location = (
                f"{finding['file']}:{finding['line']}" if "line" in finding else finding["file"]
            )
            lines.append(f"- `{location}`: {' '.join(finding['problem'].split())}")
    if run.approved:
        paths = sorted({item.rsplit("@", 1)[0] for item in run.approved})
        lines += ["", "Sensitive files approved by a human: " + ", ".join(f"`{p}`" for p in paths)]

    lines += [
        "",
        "## Run",
        "",
        f"- Test rounds: {run.totals.get('test', 0)}",
        f"- Coding rounds: {run.totals.get('coding', 0)}",
        f"- Agent cost: ${cost:.2f}",
        f"- Active time: {seconds / 60:.0f} min",
        f"- Run id: `{run.id}`",
    ]
    return "\n".join(lines) + "\n"
