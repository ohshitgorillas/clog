"""Command-line interface for reflect."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import datetime as _dt
from pathlib import Path
import sys
import time
from typing import Any, Iterator

from clonk.frontmatter import Post, parse_post

from . import ReflectError, Runner, run_command, write_atomic
from .config import Config, load_config
from .draft import (
    count_findings,
    deliver,
    excerpt_window,
    one_line,
    privacy_findings,
    request_draft,
    set_status,
    write_draft,
)
from .gate import Dropped, find_candidate, load_posts, taken_slugs
from .model import Ask, ask_model
from .publish import PublishClone, live_text, try_publish
from .review import review_draft
from .sessions import Session, Sweep, collect
from .state import (
    Waiting,
    load_positions,
    load_waiting,
    run_lock,
    save_positions,
    save_waiting,
)

ROOT = Path(__file__).resolve().parent.parent
STATUS_LINES = 10
MAX_PUBLISH_ATTEMPTS = 5


@dataclass
class Tally:
    """What a run did, for its line in the log."""

    sessions: int = 0
    excerpt_bytes: int = 0
    model_calls: int = 0
    outcomes: list[str] = field(default_factory=list)


def _log(config: Config, tally: Tally, prefix: str = "") -> str:
    when = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    line = (
        f"{when} sessions={tally.sessions} excerpt_bytes={tally.excerpt_bytes} "
        f"model_calls={tally.model_calls} {prefix}{'; '.join(tally.outcomes)}"
    )
    with (config.state_dir / "runs.log").open("a", encoding="utf-8") as log:
        log.write(line + "\n")
    return line


def _asker(config: Config, runner: Runner, tally: Tally) -> Ask:
    def ask(system: str, user: str, schema: dict[str, Any]) -> tuple[dict[str, Any], str]:
        tally.model_calls += 1
        return ask_model(config, runner, system, user, schema)

    return ask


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


def _set_waiting(config: Config, slug: str, entry: Waiting | None) -> None:
    """Record that an entry waits to be published, or with None that it no longer does."""
    waiting = load_waiting(config.state_dir)
    waiting.pop(slug, None)
    if entry is not None:
        waiting[slug] = entry
    save_waiting(config.state_dir, waiting)


def _positions(config: Config) -> dict[str, int] | None:
    """Return the stored positions, with those a killed run had no time to store.

    The material of an entry that passed review is settled, published or not:
    read again, it could become a second entry about the same event.
    """
    positions = load_positions(config.state_dir)
    for slug, entry in load_waiting(config.state_dir).items():
        if entry.settles and (config.drafts_dir / f"{slug}.md").is_file():
            positions = {**(positions or {}), **entry.settles}
    return positions


def _store_settled(config: Config, positions: dict[str, int]) -> None:
    """Store the positions, and then clear them from the records that carried them.

    In this order a kill at any point leaves them in one place at least.  A
    record must not keep them: later runs move on, and they would be set back.
    """
    save_positions(config.state_dir, positions)
    waiting = load_waiting(config.state_dir)
    if any(entry.settles for entry in waiting.values()):
        cleared = {slug: replace(entry, settles={}) for slug, entry in waiting.items()}
        save_waiting(config.state_dir, cleared)


def _recover_positions(config: Config) -> dict[str, int] | None:
    """Finish what a killed run left undone, and return the stored positions."""
    positions = _positions(config)
    if positions is not None and any(e.settles for e in load_waiting(config.state_dir).values()):
        _store_settled(config, positions)
    return positions


def _publish(config: Config, clone: PublishClone, tally: Tally, post: Post, entry: Waiting) -> None:
    """Publish an entry that is recorded as waiting, or leave it so for the next run.

    The record comes before the attempt and goes last, so that a run killed in
    between leaves the entry to the next one, which sees whether it went live.
    After the last attempt it stays a draft that nothing tries to publish.
    """
    credit = (
        f"Reviewed by the reflection sweep's reviewer ({entry.model})."
        if entry.submitted
        else f"Drafted and reviewed by the unattended reflection sweep ({entry.model})."
    )
    why = try_publish(clone, post.slug, post.raw_text, credit)
    entry = replace(entry, attempts=entry.attempts + 1)
    if why is None:
        tally.outcomes.append(f"published: {post.slug}")
        status = f"published https://{config.site_host}/posts/{post.slug}/"
    elif entry.attempts >= MAX_PUBLISH_ATTEMPTS:
        tally.outcomes.append(f"gave up: {post.slug}: {why}")
        status = f"gave up publishing: {why}"
    else:
        tally.outcomes.append(f"waiting: {post.slug}: {why}")
        status = f"waiting to publish: {why}"
        _set_waiting(config, post.slug, entry)
    try:
        set_status(config, post.slug, post.date, status)
    except (OSError, ValueError) as exc:
        # The entry is where it is; a stale status line must not fail the run.
        print(f"reflect: cannot update the delivered copy: {exc}", file=sys.stderr)
    if why is None:
        (config.drafts_dir / f"{post.slug}.md").unlink(missing_ok=True)
    if why is None or entry.attempts >= MAX_PUBLISH_ATTEMPTS:
        _set_waiting(config, post.slug, None)


def _retry_waiting(config: Config, clone: PublishClone, tally: Tally) -> None:
    """Try again to publish what passed review earlier and has not changed since."""
    waiting = load_waiting(config.state_dir)
    if waiting:
        clone.prepare()  # Outside _publish: an unusable clone ends the run.
    for slug, entry in waiting.items():
        path = config.drafts_dir / f"{slug}.md"
        try:
            post = parse_post(path)  # One reading: the hash is of the text to publish.
        except (OSError, ValueError):
            post = None
        if post is None or post.slug != slug or post.sha256 != entry.sha256:
            _set_waiting(config, slug, None)
            tally.outcomes.append(f"no longer waiting: {slug}: its draft is gone or has changed")
            continue
        _publish(config, clone, tally, post, entry)


def _propose(
    config: Config,
    runner: Runner,
    clone: PublishClone,
    before: dict[str, int] | None,
    sweep: Sweep,
    tally: Tally,
    written: list[Path],
) -> None:
    """Take the three model steps, and publish an entry that comes through them."""
    ask = _asker(config, runner, tally)
    if not sweep.taken:
        tally.outcomes.append("no-material")
        return
    # The clone knows what other machines have published; the checkout may not.
    posts = load_posts(clone.prepare() if config.publish else config.posts_dir)
    try:
        candidate = find_candidate(ask, posts, sweep.taken)
    except Dropped as exc:
        tally.outcomes.append(f"dropped: {exc}")
        return
    if candidate is None:
        tally.outcomes.append("no-post")
        return
    fields, model = request_draft(ask, config, candidate)
    post = write_draft(config, fields, model, posts, _dt.date.today(), written)
    findings = privacy_findings(config, post)
    review = review_draft(ask, post, [candidate.event.item.repo], excerpt_window(candidate))
    deliver(config, candidate, post, findings, review, written)
    if config.publish and review.passed and not findings:
        entry = Waiting(post.sha256, review.model, False)
        known = before or {}
        settles = {key: end for key, end in sweep.positions.items() if known.get(key) != end}
        _set_waiting(config, post.slug, replace(entry, settles=settles))
        written.clear()  # The record needs the draft, so a later error must not take it.
        _store_settled(config, sweep.positions)
        _publish(config, clone, tally, post, entry)
        return
    held_by = [f"privacy check: {count_findings(findings)}"] if findings else []
    if not review.passed:
        held_by.append(f"review failed: {' '.join(review.reasons)}")
    tally.outcomes.append(": ".join([f"draft: {post.slug}", *held_by]))


def _run(config: Config, runner: Runner, *, include_clog: bool) -> int:
    tally = Tally()
    clone = PublishClone(config, runner)
    failed = False
    with run_lock(config.state_dir):
        try:
            before = _recover_positions(config)
            if config.publish:
                _retry_waiting(config, clone, tally)
            sweep = collect(
                config,
                before,
                runner,
                now=time.time(),
                include_clog=include_clog,
            )
            tally.sessions = len(sweep.taken)
            tally.excerpt_bytes = _size(sweep.taken)
            with _removed_on_error() as written:
                _propose(config, runner, clone, before, sweep, tally, written)
                save_positions(config.state_dir, sweep.positions)
        except Exception as exc:  # Nobody is watching: whatever it is, log it.
            tally.outcomes.append(f"error: {one_line(str(exc))[:300] or type(exc).__name__}")
            failed = True
        line = _log(config, tally)
    print(line, file=sys.stderr if failed else sys.stdout)
    return 1 if failed else 0


def _submit(config: Config, runner: Runner, file: Path) -> int:
    """Put a draft written by hand through the linter, the reviewer and publishing."""
    try:
        post = parse_post(file)
    except (OSError, ValueError) as exc:
        raise ReflectError(f"cannot use {file}: {exc}") from exc
    if not post.draft:
        raise ReflectError(f"{file} is not a draft: it needs `draft: true`")
    live_text(post.slug, post.raw_text)  # Refuse now what could only wait for ever.
    tally = Tally()
    clone = PublishClone(config, runner)
    kept = config.drafts_dir / f"{post.slug}.md"
    with run_lock(config.state_dir):
        _recover_positions(config)  # Before a new record can replace an old one.
        if kept.exists() and not kept.samefile(file):
            raise ReflectError(f"another draft has this slug: {kept}")
        if config.publish and post.slug in taken_slugs(load_posts(clone.prepare())):
            raise ReflectError(f"an entry with the slug {post.slug} is already published")
        findings = privacy_findings(config, post)
        review = review_draft(_asker(config, runner, tally), post, list(post.repos), None)
        if findings or not review.passed:
            tally.outcomes.append(f"draft: {post.slug}")
        elif not config.publish:
            tally.outcomes.append(f"draft: {post.slug}: publishing is off")
        else:
            entry = Waiting(post.sha256, review.model, True)
            with _removed_on_error() as written:
                # The retry reads this copy; the submitted file may be gone by then.
                config.drafts_dir.mkdir(parents=True, exist_ok=True)
                if not kept.exists():
                    written.append(kept)
                write_atomic(kept, post.raw_text)
                _set_waiting(config, post.slug, entry)
                written.clear()
            _publish(config, clone, tally, post, entry)
        _log(config, tally, "submit ")
    print(f"privacy check: {count_findings(findings)}")
    for finding in findings:
        print(f"  - {finding}")
    print(f"review: {'PASS' if review.passed else 'FAIL'}")
    for reason in review.reasons:
        print(f"  - {reason}")
    print("; ".join(tally.outcomes))
    return 0 if f"published: {post.slug}" in tally.outcomes else 1


def _dry_run(config: Config, runner: Runner, *, include_clog: bool) -> int:
    sweep = collect(
        config,
        _positions(config),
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
        prog="reflect", description="Propose, review and publish clog entries from recent agent sessions."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="Read what is new and draft at most one entry.")
    p_run.add_argument(
        "--dry-run", action="store_true", help="Count the material; call no model, change nothing."
    )
    p_run.add_argument(
        "--include-clog", action="store_true", help="Also read sessions about this repository."
    )
    p_submit = sub.add_parser(
        "submit", help="Review a draft written by hand and publish it when it passes."
    )
    p_submit.add_argument("file", type=Path, help="An entry with `draft: true`.")
    sub.add_parser("status", help="Show the last lines of the run log.")
    args = parser.parse_args(argv)
    try:
        config = load_config(root)
        if args.command == "status":
            return _status(config)
        if args.command == "submit":
            return _submit(config, runner, args.file)
        run = _dry_run if args.dry_run else _run
        return run(config, runner, include_clog=args.include_clog)
    except ReflectError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
