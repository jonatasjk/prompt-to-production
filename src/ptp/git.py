"""Git operations. Only the orchestrator runs these."""

import os
import subprocess
from pathlib import Path


class GitError(Exception):
    pass


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        # Hooks are off because an agent could have written one.
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        stdin=subprocess.DEVNULL,
    )
    if check and result.returncode:
        raise GitError(f"git {' '.join(args)} failed:\n{(result.stderr or result.stdout).strip()}")
    return result


def output(cwd: Path, *args: str) -> str:
    return git(cwd, *args).stdout.strip()


class Worktree:
    def __init__(self, path: Path, excludes: Path) -> None:
        self.path = path
        self._excludes = excludes

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return git(self.path, "-c", f"core.excludesFile={self._excludes}", *args, check=check)

    @property
    def exists(self) -> bool:
        return (self.path / ".git").exists()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").stdout.strip()

    def is_clean(self) -> bool:
        return not self.git("status", "--porcelain").stdout

    def rebasing(self) -> bool:
        for name in ("rebase-merge", "rebase-apply"):
            location = self.git("rev-parse", "--git-path", name).stdout.strip()
            if (self.path / location).exists():
                return True
        return False

    def restore(self, branch: str, commit: str) -> None:
        """Drop everything after the last saved commit. Ignored files, like installs, stay."""
        if self.rebasing():
            self.git("rebase", "--abort", check=False)
        self.git("checkout", "--quiet", "--force", "-B", branch, commit)
        self.git("clean", "-fdq")

    def ignore_untracked(self) -> None:
        """Keep files the project's own commands created out of commits and cleanups."""
        entries = self.git("status", "--porcelain", "-z", "--untracked-files=normal").stdout
        paths = [entry[3:] for entry in entries.split("\0") if entry.startswith("?? ")]
        with self._excludes.open("a") as file:
            for path in paths:
                escaped = "".join(f"\\{c}" if c in "\\*?[ " else c for c in path)
                file.write(f"/{escaped}\n")

    def stage(self) -> list[str]:
        """Stage all changes and return their paths."""
        self.git("add", "-A")
        # Without rename detection, moving a file away also shows up as deleting it.
        names = self.git("diff", "--cached", "--name-only", "--no-renames", "-z").stdout
        return [name for name in names.split("\0") if name]

    def commit(self, message: str) -> str:
        if self.git("diff", "--cached", "--quiet", check=False).returncode:
            self.git("commit", "--quiet", "--no-verify", "-m", message)
        return self.head()

    def changed_since(self, base: str) -> list[str]:
        names = self.git("diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD").stdout
        return [name for name in names.split("\0") if name]

    def diff_since(self, base: str) -> str:
        return self.git("diff", "--no-ext-diff", f"{base}...HEAD").stdout

    def blob(self, path: str) -> str:
        """The file's content id, or 'deleted'."""
        result = self.git("rev-parse", "--verify", "--quiet", f"HEAD:{path}", check=False)
        return result.stdout.strip() or "deleted"


def create_excludes(repo: Path, path: Path) -> None:
    """Start from the user's global ignore file, because ours replaces it."""
    configured = git(repo, "config", "--type=path", "--get", "core.excludesFile", check=False)
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    source = Path(configured.stdout.strip() or Path(config_home) / "git" / "ignore")
    text = source.read_text() if source.is_file() else ""
    path.write_text(f"{text.rstrip()}\n.DS_Store\n".lstrip())
