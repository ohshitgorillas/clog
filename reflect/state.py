"""What a run remembers: bytes consumed per transcript, reviewed entries that wait
to be published, and that one run goes at a time."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import fcntl
import json
from pathlib import Path
from typing import Any, Iterator

from clonk.frontmatter import SLUG_RE

from . import ReflectError, write_atomic


def _are_offsets(data: Any) -> bool:
    return isinstance(data, dict) and all(type(n) is int and n >= 0 for n in data.values())


def load_positions(state_dir: Path) -> dict[str, int] | None:
    """Return the byte offset consumed per transcript path, or None before the first run."""
    path = state_dir / "state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        # Not the same as no file: starting over would propose old events again.
        raise ReflectError(f"{path}: not valid JSON") from exc
    if not _are_offsets(data):
        raise ReflectError(f"{path}: expected byte offsets by transcript path")
    return data


def save_positions(state_dir: Path, positions: dict[str, int]) -> None:
    write_atomic(state_dir / "state.json", json.dumps(positions, indent=0, sort_keys=True) + "\n")


@dataclass(frozen=True)
class Waiting:
    """An entry that passed review and is not published yet, by its slug."""

    sha256: str  # Of the reviewed text; any other text has not been reviewed.
    model: str
    submitted: bool
    attempts: int = 0  # Failed so far.
    # The positions its run was about to save; empty once they are in state.json.
    settles: dict[str, int] = field(default_factory=dict)


def load_waiting(state_dir: Path) -> dict[str, Waiting]:
    path = state_dir / "waiting.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = {slug: Waiting(**record) for slug, record in data.items()}
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError, AttributeError) as exc:
        raise ReflectError(f"{path}: expected records of waiting entries") from exc
    if not all(
        SLUG_RE.fullmatch(slug) and type(entry.attempts) is int and _are_offsets(entry.settles)
        for slug, entry in entries.items()
    ):
        raise ReflectError(f"{path}: a waiting entry's record is not valid")
    return entries


def save_waiting(state_dir: Path, entries: dict[str, Waiting]) -> None:
    data = {slug: asdict(entry) for slug, entry in entries.items()}
    write_atomic(state_dir / "waiting.json", json.dumps(data, indent=1, sort_keys=True) + "\n")


@contextmanager
def run_lock(state_dir: Path) -> Iterator[None]:
    """Hold the state folder for one run; the lock goes when the process does."""
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(state_dir / "lock", "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReflectError("another reflection run holds the lock; not starting") from exc
        yield
