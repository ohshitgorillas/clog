"""What a run remembers: bytes consumed per transcript, reviewed entries that wait
to be published, and that one run goes at a time."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import fcntl
import json
from pathlib import Path
from typing import Iterator

from clonk.frontmatter import SLUG_RE

from . import ReflectError, write_atomic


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
    if not isinstance(data, dict) or not all(type(n) is int and n >= 0 for n in data.values()):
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


def load_waiting(state_dir: Path) -> dict[str, Waiting]:
    # Not part of state.json: that is saved by a clean run only, this at once.
    path = state_dir / "waiting.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = {slug: Waiting(**record) for slug, record in data.items()}
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError, AttributeError) as exc:
        raise ReflectError(f"{path}: expected records of waiting entries") from exc
    if not all(SLUG_RE.fullmatch(s) and type(e.attempts) is int for s, e in entries.items()):
        raise ReflectError(f"{path}: a slug or a count of attempts is not valid")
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
