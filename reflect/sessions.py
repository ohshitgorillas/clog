"""Choose the transcripts a run may read and cut the excerpts out of them.

Note [Eligibility before excerpts]
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
A session can move between folders, so every record is judged by its own.  Its
message is looked at only after that folder has proved to be in a public GitHub
repository of a configured owner.  Every doubt (no folder, no remote, a failed
lookup) means "not public".
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterator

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
    lines: int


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


def _count_lines(path: Path) -> int:
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            total += chunk.count(b"\n")
    return total


def _records(path: Path, start: int, stop: int) -> Iterator[dict[str, Any]]:
    """Yield the user and assistant records on lines start..stop-1."""
    with path.open("rb") as handle:
        for number, line in enumerate(handle):
            if number >= stop:
                return
            if number < start:
                continue
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict) and record.get("type") in ("user", "assistant"):
                yield record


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


class _Repositories:
    """Answers whether a folder is in an eligible repository.

    Each folder is looked up once per run, and each repository's visibility too.
    """

    def __init__(self, config: Config, runner: Runner, include_clog: bool) -> None:
        self._config = config
        self._runner = runner
        self._include_clog = include_clog
        self._public: dict[str, bool] = {}
        self._folders: dict[str, str | None] = {}

    def _output(self, args: list[str]) -> str | None:
        try:
            result = self._runner(args)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout if result.returncode == 0 else None

    def _is_public(self, repo: str) -> bool:
        key = repo.lower()
        if key not in self._public:
            answer = self._output(["gh", "repo", "view", repo, "--json", "visibility"])
            if answer is None:
                print(f"reflect: visibility lookup failed for {repo}; skipped", file=sys.stderr)
            try:
                data = json.loads(answer or "")
            except ValueError:
                data = None
            self._public[key] = isinstance(data, dict) and data.get("visibility") == "PUBLIC"
        return self._public[key]

    def eligible(self, folder: Any) -> str | None:
        """Return "owner/name" when records made in the folder may be read, else None."""
        if not isinstance(folder, str):
            return None
        if folder not in self._folders:
            self._folders[folder] = self._look_up(folder)
        return self._folders[folder]

    def _look_up(self, folder: str) -> str | None:
        # A NUL would make the path unusable; is_absolute() rules out "" and "-x".
        if "\0" in folder or not Path(folder).is_absolute():
            return None
        try:
            if not Path(folder).is_dir():
                return None
        except (OSError, ValueError):
            return None
        url = self._output(["git", "-C", folder, "remote", "get-url", "origin"])
        parsed = parse_github_url(url) if url else None
        if parsed is None or parsed[0].lower() not in self._config.owners:
            return None
        repo = "/".join(parsed)
        if repo.lower() == self._config.clog_repo and not self._include_clog:
            return None
        return repo if self._is_public(repo) else None


def _excerpt(
    path: Path, start: int, stop: int, config: Config, repositories: _Repositories
) -> tuple[tuple[Item, ...], int, bool]:
    """Return the latest items that fit the session cap, their size, and
    whether any record was eligible at all."""
    kept: deque[tuple[Item, int]] = deque()
    total = 0
    seq = 0
    any_eligible = False
    for record in _records(path, start, stop):
        repo = repositories.eligible(record.get("cwd"))
        if repo is None:
            continue
        any_eligible = True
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
    return tuple(item for item, _ in kept), total, any_eligible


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
    transcripts: list[tuple[float, Path]] = []
    for path in config.transcripts_dir.glob("*/*.jsonl"):
        try:
            transcripts.append((path.stat().st_mtime, path))
        except FileNotFoundError:
            continue  # Deleted since the folder was listed.
    transcripts.sort()

    first_run = positions is None
    after = dict(positions or {})
    repositories = _Repositories(config, runner, include_clog)
    found: list[Session] = []
    for mtime, path in transcripts:
        if mtime > now - config.quiet_minutes * 60:
            continue
        key = str(path)
        # A last line without its newline is still being written, so it isn't counted.
        lines = _count_lines(path)
        if first_run and mtime < now - config.first_run_days * 86400:
            after[key] = lines
            continue
        start = after.get(key, 0)
        if lines <= start:
            continue
        items, size, any_eligible = _excerpt(path, start, lines, config, repositories)
        if items:
            found.append(Session(path, path.stem, items, size, lines))
        elif any_eligible:
            after[key] = lines

    taken: list[Session] = []
    total = 0
    for session in found:
        if total + session.size > config.max_run_bytes:
            break
        total += session.size
        taken.append(session)
        after[str(session.path)] = session.lines
    return Sweep(tuple(taken), tuple(found[len(taken) :]), after)
