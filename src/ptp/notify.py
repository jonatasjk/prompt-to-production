"""Desktop notifications."""

import contextlib
import os
import subprocess
import sys

SCRIPT = (
    "on run argv",
    "display notification (item 1 of argv) with title (item 2 of argv)",
    "end run",
)


def notify(title: str, message: str) -> None:
    if sys.platform != "darwin" or os.environ.get("PTP_NOTIFY") == "0":
        return
    script = [part for line in SCRIPT for part in ("-e", line)]
    # A failed notification must never affect the run.
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            ["osascript", *script, message[:200], title], capture_output=True, timeout=10
        )
