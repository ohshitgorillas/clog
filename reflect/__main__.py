"""Command-line interface for reflect."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import datetime as _dt
from pathlib import Path
import sys
import time
from typing import Any, Iterator

from . import ReflectError, Runner, run_command
from .config import Config, load_config
from .draft import (
    count_findings,
    deliver,
    excerpt_window,
    one_line,
    privacy_findings,
    request_draft,
    write_draft,
)
from .gate import Dropped, find_candidate, load_posts
from .model import ask_model
from .review import review_draft
from .sessions import Session, Sweep, collect
from .state import load_positions, run_lock, save_positions

ROOT = Path(__file__).resolve().parent.parent
STATUS_LINES = 10


@dataclass
class Tally:
    sessions: int = 0
    excerpt_bytes: int = 0
    model_calls: int = 0


def _size(sessions: tuple[Session, ...]) -> int:
    return sum(session.size for session in sessions)


@contextmanager
def _removed_on_error() -> Iterator[list[Path]]:
    """Take back the files of a run that fails: the next run proposes them again."""
    written: list[Path] = []
    try:
        yield written
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise


def _propose(
    config: Config, runner: Runner, sweep: Sweep, tally: Tally, written: list[Path]
) -> str:
    """Take the three model steps and return the outcome for the log."""

    def ask(system: str, user: str, schema: dict[str, Any]) -> tuple[dict[str, Any], str]:
        tally.model_calls += 1
        return ask_model(config, runner, system, user, schema)

    if not sweep.taken:
        return "no-material"
    posts = load_posts(config.posts_dir)
    try:
        candidate = find_candidate(ask, posts, sweep.taken)
    except Dropped as exc:
        return f"dropped: {exc}"
    if candidate is None:
        return "no-post"
    fields, model = request_draft(ask, config, candidate)
    today = _dt.date.today()
    post = write_draft(config, fields, model, posts, today, written)
    findings = privacy_findings(config, post)
    review = review_draft(ask, post, [candidate.event.item.repo], excerpt_window(candidate))
    deliver(config, candidate, post, findings, review, written)
    held_by = [f"privacy check: {count_findings(findings)}"] if findings else []
    if not review.passed:
        held_by.append(f"review failed: {' '.join(review.reasons)}")
    return ": ".join([f"draft: {post.slug}", *held_by])


def _run(config: Config, runner: Runner, *, include_clog: bool) -> int:
    tally = Tally()
    with run_lock(config.state_dir):
        try:
            sweep = collect(
                config,
                load_positions(config.state_dir),
                runner,
                now=time.time(),
                include_clog=include_clog,
            )
            tally.sessions = len(sweep.taken)
            tally.excerpt_bytes = _size(sweep.taken)
            with _removed_on_error() as written:
                outcome = _propose(config, runner, sweep, tally, written)
                save_positions(config.state_dir, sweep.positions)
            failed = False
        except Exception as exc:  # Nobody is watching: whatever it is, log it.
            outcome = f"error: {one_line(str(exc))[:300] or type(exc).__name__}"
            failed = True
        when = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        line = (
            f"{when} sessions={tally.sessions} excerpt_bytes={tally.excerpt_bytes} "
            f"model_calls={tally.model_calls} {outcome}"
        )
        with (config.state_dir / "runs.log").open("a", encoding="utf-8") as log:
            log.write(line + "\n")
    print(line, file=sys.stderr if failed else sys.stdout)
    return 1 if failed else 0


def _dry_run(config: Config, runner: Runner, *, include_clog: bool) -> int:
    sweep = collect(
        config,
        load_positions(config.state_dir),
        runner,
        now=time.time(),
        include_clog=include_clog,
    )
    eligible = sweep.taken + sweep.waiting
    print(f"{len(eligible)} eligible session(s) with new material, {_size(eligible)} excerpt bytes")
    print(f"a run now would take {len(sweep.taken)} of them, {_size(sweep.taken)} excerpt bytes")
    return 0


def _status(config: Config) -> int:
    try:
        lines = (config.state_dir / "runs.log").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = ["no runs yet"]
    print("\n".join(lines[-STATUS_LINES:]))
    return 0


def main(
    argv: list[str] | None = None, *, root: Path = ROOT, runner: Runner = run_command
) -> int:
    parser = argparse.ArgumentParser(
        prog="reflect", description="Propose clog entries from recent agent sessions."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="Read what is new and draft at most one entry.")
    p_run.add_argument(
        "--dry-run", action="store_true", help="Count the material; call no model, change nothing."
    )
    p_run.add_argument(
        "--include-clog", action="store_true", help="Also read sessions about this repository."
    )
    sub.add_parser("status", help="Show the last lines of the run log.")
    args = parser.parse_args(argv)
    try:
        config = load_config(root)
        if args.command == "status":
            return _status(config)
        run = _dry_run if args.dry_run else _run
        return run(config, runner, include_clog=args.include_clog)
    except ReflectError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
