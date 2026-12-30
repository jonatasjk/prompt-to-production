"""Runs roles through the Claude Code CLI."""

import json
import shutil
from pathlib import Path
from typing import Any

import jsonschema

from ptp.agents.base import AgentError, AgentRequest, AgentResult
from ptp.process import base_env, run_process, tail

AUTH_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
READ_TOOLS = "Read,Glob,Grep"
WRITE_TOOLS = f"{READ_TOOLS},Edit,Write"


class ClaudeRunner:
    def __init__(self, executable: str = "claude") -> None:
        self._executable = executable

    async def run(self, request: AgentRequest) -> AgentResult:
        executable = shutil.which(self._executable)
        if executable is None:
            raise AgentError(f"{self._executable} is not on the PATH", retry=False)
        # Agents get no shell: only the orchestrator runs commands. Restricted mode also keeps
        # the file tools inside the worktree and ignores settings an agent could have written.
        args = [
            executable,
            "--print",
            "--output-format=stream-json",
            "--verbose",
            "--restricted",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
            f"--tools={WRITE_TOOLS if request.role.can_write else READ_TOOLS}",
            "--permission-mode=acceptEdits",
            "--permission-prompts=none",
            f"--max-budget-usd={request.max_budget_usd:.2f}",
            f"--json-schema={json.dumps(request.output_schema)}",
        ]
        if request.model:
            args.append(f"--model={request.model}")

        errors = request.transcript_path.with_suffix(".stderr")
        result = await run_process(
            args,
            cwd=request.cwd,
            env=base_env(AUTH_ENV),
            output=request.transcript_path,
            errors=errors,
            timeout_seconds=request.timeout_seconds,
            stdin=request.prompt,
            on_start=request.on_start,
        )
        final = _final_message(request.transcript_path)
        cost = final.get("total_cost_usd")
        if result.timed_out:
            raise AgentError("The agent ran out of time", cost_usd=cost)
        if final.get("subtype") == "error_max_budget_usd":
            raise AgentError("The agent reached its budget", cost_usd=cost, retry=False)
        if not result.ok or final.get("is_error") or final.get("subtype") != "success":
            detail = final.get("result") or final.get("subtype") or tail(errors, 2000)
            raise AgentError(f"The agent failed: {detail}", cost_usd=cost)
        output = final.get("structured_output")
        try:
            jsonschema.validate(output, request.output_schema)
        except jsonschema.ValidationError as error:
            raise AgentError(f"Invalid agent output: {error.message}", cost_usd=cost) from None
        assert isinstance(output, dict)
        return AgentResult(output, cost, request.transcript_path)


def _final_message(transcript: Path) -> dict[str, Any]:
    final: dict[str, Any] = {}
    with transcript.open(errors="replace") as file:
        for line in file:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and message.get("type") == "result":
                final = message
    return final
