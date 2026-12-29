"""Choose the transcripts a run may read and cut the excerpts out of them.

Note [Eligibility before excerpts]
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
A session can move between folders, so every record is judged by its own.  Its
message is looked at only after that folder has proved to be in a public GitHub
repository of a configured owner.

A folder that proves to be anything else is settled: its records are consumed
unread.  When a lookup fails nothing is settled, so the whole transcript waits
for a later run and yields nothing in this one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterator, Literal

from . import ReflectError, Runner
from .config import Config, parse_github_url

# User text the harness wrote, not the person.
HARNESS_PREFIXES = ("<local-command-", "<command-", "<system-reminder", "<task-notification")

# Records of a subagent, and records the harness wrote in the person's name.
SKIPPED_FLAGS = ("isSidechain", "isMeta", "isCompactSummary")


@dataclass(frozen=True)
class Item:
    session_id: str
    seq: int
    repo: str
    role: str
    text: str
    timestamp: str


@dataclass(frozen=True)
class Session:
    path: Path
    session_id: str
    items: tuple[Item, ...]
    size: int
    end: int


@dataclass(frozen=True)
class Sweep:
    taken: tuple[Session, ...]
    waiting: tuple[Session, ...]
    # The stored position once this run has finished without error.
    positions: dict[str, int]


def clean_text(text: str) -> str:
    """Replace lone surrogates, which JSON can carry and UTF-8 cannot."""
    return text.encode("utf-8", "replace").decode("utf-8")


def item_size(item: Item) -> int:
    return len(json.dumps(asdict(item), ensure_ascii=False).encode("utf-8"))


def _records(path: Path, start: int, size: int) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield (end offset, record) for each complete line between two byte offsets.

    A line that is no user or assistant record comes as an empty one, so the
    caller still learns how far the file has been read.
    """
    end = start
    with path.open("rb") as handle:
        handle.seek(start)
        for line in handle:
            end += len(line)
            # Without its newline a line is still being written.
            if end > size or not line.endswith(b"\n"):
                return
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                record = None
            if isinstance(record, dict) and record.get("type") in ("user", "assistant"):
                yield end, record
            else:
                yield end, {}


def _result_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    return content if isinstance(content, str) else ""


def _texts(record: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Yield (role, text) for the parts of a record that an excerpt may hold."""
    message = record.get("message")
    if any(record.get(flag) for flag in SKIPPED_FLAGS) or not isinstance(message, dict):
        return
    role = record["type"]
    content = message.get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
    if not isinstance(blocks, list):
        return
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text = block["text"]
            if role != "user" or not text.lstrip().startswith(HARNESS_PREFIXES):
                yield role, text
        elif block.get("type") == "tool_result" and block.get("is_error") is True:
            yield "tool_error", _result_text(block.get("content"))


class _LookupFailed(Exception):
    """A folder could not be judged in this run, one way or the other."""


class _Repositories:
    """Answers whether a folder is in an eligible repository.

    Each folder is looked up once per run, and each repository's visibility too.
    """

    def __init__(self, config: Config, runner: Runner, include_clog: bool) -> None:
        self._config = config
        self._runner = runner
        self._include_clog = include_clog
        # None in the first and False in the second: the lookup failed.
        self._visibility: dict[str, str | None] = {}
        self._folders: dict[str, str | None | Literal[False]] = {}

    def _output(self, args: list[str]) -> str | None:
        try:
            result = self._runner(args)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout if result.returncode == 0 else None

    def require_gh(self) -> None:
        """Stop when lookups don't work: that would pass for a quiet day.

        This clog's own repository is public, so any other answer is a wrong one.
        """
        if self._visibility_of(self._config.clog_repo) != "PUBLIC":
            raise ReflectError("gh is not usable")

    def _visibility_of(self, repo: str) -> str | None:
        """Return what gh answers, such as "PUBLIC", or None when it gives no answer."""
        key = repo.lower()
        if key not in self._visibility:
            answer = self._output(["gh", "repo", "view", repo, "--json", "visibility"])
            try:
                data = json.loads(answer or "")
            except ValueError:
                data = None
            value = data.get("visibility") if isinstance(data, dict) else None
            self._visibility[key] = value if isinstance(value, str) and value else None
        return self._visibility[key]

    def eligible(self, folder: Any) -> str | None:
        """Return "owner/name" when records made in the folder may be read, else None.

        Raises _LookupFailed when that could not be found out.
        """
        if not isinstance(folder, str):
            return None
        if folder not in self._folders:
            try:
                self._folders[folder] = self._look_up(folder)
            except _LookupFailed as exc:
                print(f"reflect: {exc}; its transcripts wait for a later run", file=sys.stderr)
                self._folders[folder] = False
        repo = self._folders[folder]
        if repo is False:
            raise _LookupFailed
        return repo

    def _look_up(self, folder: str) -> str | None:
        # A NUL would make the path unusable; is_absolute() rules out "" and "-x".
        if "\0" in folder or not Path(folder).is_absolute():
            return None
        try:
            if not Path(folder).is_dir():
                return None
            result = self._runner(["git", "-C", folder, "remote", "get-url", "origin"])
        except (OSError, subprocess.SubprocessError) as exc:
            # Not git's answer but none at all: git or the folder can't be reached.
            raise _LookupFailed(f"cannot look into {folder}") from exc
        parsed = parse_github_url(result.stdout) if result.returncode == 0 else None
        if parsed is None or parsed[0].lower() not in self._config.owners:
            return None
        repo = "/".join(parsed)
        if repo.lower() == self._config.clog_repo and not self._include_clog:
            return None
        visibility = self._visibility_of(repo)
        if visibility is None:
            raise _LookupFailed(f"visibility lookup failed for {repo}")
        return repo if visibility == "PUBLIC" else None


def _read_session(
    path: Path, start: int, size: int, config: Config, repositories: _Repositories
) -> Session:
    """Read on from a byte offset; the session may turn out to hold no items.

    Raises _LookupFailed at the first record whose folder could not be judged.
    """
    kept: deque[tuple[Item, int]] = deque()
    total = 0
    seq = 0
    end = start
    for end, record in _records(path, start, size):
        repo = repositories.eligible(record.get("cwd"))
        if repo is None:
            continue
        timestamp = record.get("timestamp")
        for role, text in _texts(record):
            if not text.strip():
                continue
            item = Item(
                session_id=path.stem,
                seq=seq,
                repo=repo,
                role=role,
                text=clean_text(text[: config.max_item_chars]),
                timestamp=clean_text(timestamp) if isinstance(timestamp, str) else "",
            )
            seq += 1
            kept.append((item, item_size(item)))
            total += kept[-1][1]
            while total > config.max_session_bytes:
                total -= kept.popleft()[1]
    return Session(path, path.stem, tuple(item for item, _ in kept), total, end)


def collect(
    config: Config,
    positions: dict[str, int] | None,
    runner: Runner,
    *,
    now: float,
    include_clog: bool = False,
) -> Sweep:
    """Find the new material of every eligible session and what this run may take."""
    if not config.transcripts_dir.is_dir():
        raise ReflectError(f"no transcripts folder at {config.transcripts_dir}")
    transcripts: list[tuple[float, Path, int]] = []
    for path in config.transcripts_dir.glob("*/*.jsonl"):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue  # Deleted since the folder was listed.
        transcripts.append((stat.st_mtime, path, stat.st_size))
    transcripts.sort()

    first_run = positions is None
    after = dict(positions or {})
    repositories = _Repositories(config, runner, include_clog)
    repositories.require_gh()
    found: list[Session] = []
    for mtime, path, size in transcripts:
        key = str(path)
        if size < after.get(key, 0):
            # Truncated or replaced.  Recorded even if this run takes nothing from
            # it: once it had grown past the old offset, nobody could tell.
            after[key] = 0
        if mtime > now - config.quiet_minutes * 60:
            continue
        if first_run and mtime < now - config.first_run_days * 86400:
            after[key] = size
            continue
        start = after.get(key, 0)
        if size == start:
            continue
        try:
            session = _read_session(path, start, size, config, repositories)
        except _LookupFailed:
            continue
        if session.items:
            found.append(session)
        else:
            after[key] = session.end

    taken: list[Session] = []
    total = 0
    for session in found:
        if total + session.size > config.max_run_bytes:
            break
        total += session.size
        taken.append(session)
        after[str(session.path)] = session.end
    return Sweep(tuple(taken), tuple(found[len(taken) :]), after)
