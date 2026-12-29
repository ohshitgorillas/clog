"""reflect: an unattended daily sweep that proposes, reviews and publishes clog entries.

It reads recent Claude Code transcripts of the owner's public repositories,
asks a model without tools whether an event in them deserves an entry, drafts
at most one per run and has it reviewed by a session that did not write it.

With `publish = true` an entry that passes the privacy linter and the review is
committed and pushed from a clone the sweep owns; otherwise nothing is.  The
checkout it runs from is only read, never committed to.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
from typing import Protocol


class ReflectError(RuntimeError):
    """Raised when a run cannot go on; the stored position stays as it was."""


class Runner(Protocol):
    def __call__(
        self,
        args: list[str],
        *,
        stdin: str = "",
        cwd: Path | None = None,
        timeout: int = 30,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]: ...


# Set inside a git hook, these would point git at another repository than -C names.
_GIT_LOCATION = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")


def run_command(
    args: list[str],
    *,
    stdin: str = "",
    cwd: Path | None = None,
    timeout: int = 30,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git, gh or claude: the only place in this package that starts a process.

    `env` is added to this process's own environment.
    """
    inherited = {key: value for key, value in os.environ.items() if key not in _GIT_LOCATION}
    return subprocess.run(
        args,
        input=stdin,
        cwd=cwd,
        timeout=timeout,
        env={**inherited, **(env or {})},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def write_atomic(path: Path, text: str) -> None:
    """Replace a file in one step, so a reader never sees half of it."""
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
