"""Opens pull requests."""

import subprocess
from pathlib import Path
from typing import Protocol


class PullRequestError(Exception):
    pass


class PullRequests(Protocol):
    def open(self, repo: Path, *, branch: str, base: str, title: str, body: Path) -> str: ...


class GitHubPullRequests:
    """Uses the gh CLI and its existing login."""

    def open(self, repo: Path, *, branch: str, base: str, title: str, body: Path) -> str:
        # A crash after creating the PR must not open a second one.
        existing = self._gh(
            repo,
            "pr",
            "list",
            f"--head={branch}",
            "--state=all",
            "--json=url",
            "--jq=.[0].url // empty",
        )
        if existing:
            return existing
        created = self._gh(
            repo,
            "pr",
            "create",
            f"--head={branch}",
            f"--base={base}",
            f"--title={title}",
            f"--body-file={body}",
        )
        return created.splitlines()[-1]

    def _gh(self, repo: Path, *args: str) -> str:
        try:
            result = subprocess.run(
                ["gh", *args],
                cwd=repo,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=120,
            )
        except FileNotFoundError:
            raise PullRequestError("gh is not on the PATH") from None
        except subprocess.TimeoutExpired:
            raise PullRequestError("gh took too long to answer") from None
        if result.returncode:
            raise PullRequestError(result.stderr.strip() or "gh failed")
        return result.stdout.strip()
