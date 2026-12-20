"""Optional source revision for reproducible versions and evaluation runs."""

import shutil
import subprocess
from pathlib import Path


def git_commit() -> str | None:
    git = shutil.which("git")
    if not git:
        return None
    try:
        return subprocess.check_output(  # noqa: S603 - fixed arguments, no shell
            [git, "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=Path(__file__).parent,
            timeout=3,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
