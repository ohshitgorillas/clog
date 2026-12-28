"""Command-line interface for clonk."""

from __future__ import annotations

import argparse
import datetime as _dt
from functools import partial
import http.server
from pathlib import Path
import re
import sys

from .build import BuildError, build_site, lint_posts, lint_tree, load_all_posts, load_site_config
from .linter import lint_text, load_denylist
from .frontmatter import FrontmatterError, SLUG_RE, TECHNICAL_KINDS, VALID_KINDS, VALID_ORIGINS


class _MarkdownAwareHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".py": "text/plain; charset=utf-8",
        ".sh": "text/plain; charset=utf-8",
        ".toml": "text/plain; charset=utf-8",
        ".yaml": "text/plain; charset=utf-8",
        ".yml": "text/plain; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".xml": "application/xml; charset=utf-8",
    }

    def guess_type(self, path: str) -> str:
        name = Path(path).name
        if name == "rss.xml":
            return "application/rss+xml; charset=utf-8"
        if name == "feed.xml":
            return "application/atom+xml; charset=utf-8"
        return super().guess_type(path)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "untitled"


def _cmd_lint(
    root: Path,
    *,
    allow_missing_denylist: bool = False,
    allow_binary_artifacts: bool = False,
    all_files: bool = False,
) -> int:
    site = load_site_config(root)
    posts = load_all_posts(root, site)
    findings = lint_posts(
        root,
        site,
        posts,
        allow_missing_denylist=allow_missing_denylist,
        allow_binary_artifacts=allow_binary_artifacts,
    )
    scope = f"{len(posts)} post(s)"
    if all_files:
        findings.extend(
            lint_tree(root, site, posts, allow_binary_artifacts=allow_binary_artifacts)
        )
        scope += " and every other file under the root"
    if findings:
        print(f"FAIL: {len(findings)} privacy/security finding(s) across {scope}:", file=sys.stderr)
        for f in findings:
            print(f"  - {f.format()}", file=sys.stderr)
        return 1
    drafts = sum(1 for p in posts if p.draft)
    published = len(posts) - drafts
    extra = "; every other file under the root linted too" if all_files else ""
    print(f"OK: linted {len(posts)} post(s) ({published} published, {drafts} draft){extra}; 0 findings.")
    return 0


def _cmd_lint_stdin(
    root: Path,
    *,
    label: str,
    skip: list[str],
    allow_missing_denylist: bool = False,
) -> int:
    """Lint text that is committed but is not a file: an identity, a message."""
    site = load_site_config(root)
    denylist_path = root / site.denylist_file if site.denylist_file else None
    try:
        denylist = load_denylist(
            denylist_path,
            require_exists=bool(denylist_path) and not allow_missing_denylist,
        )
    except FileNotFoundError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    findings = [
        f
        for f in lint_text(Path(label), sys.stdin.read(), denylist)
        if f.rule_id not in skip
    ]
    if findings:
        print(f"FAIL: {len(findings)} privacy/security finding(s) in the {label}:", file=sys.stderr)
        for f in findings:
            print(f"  - {f.format()}", file=sys.stderr)
        return 1
    return 0


def _cmd_build(
    root: Path,
    *,
    include_drafts: bool,
    output: Path | None,
    allow_missing_denylist: bool = False,
    allow_binary_artifacts: bool = False,
) -> int:
    report = build_site(
        root,
        include_drafts=include_drafts,
        output_override=output,
        allow_missing_denylist=allow_missing_denylist,
        allow_binary_artifacts=allow_binary_artifacts,
    )
    mode = "preview (with drafts)" if include_drafts else "production"
    print(
        f"Built {mode} site in {report.output_dir}: "
        f"{report.published_count} entry/entries (~{report.total_tokens} tok), "
        f"{report.skipped_drafts} draft(s) excluded."
    )
    return 0


def _cmd_serve(
    root: Path,
    *,
    include_drafts: bool,
    host: str,
    port: int,
    allow_missing_denylist: bool = False,
    allow_binary_artifacts: bool = False,
) -> int:
    report = build_site(
        root,
        include_drafts=include_drafts,
        allow_missing_denylist=allow_missing_denylist,
        allow_binary_artifacts=allow_binary_artifacts,
    )
    print(
        f"Serving {report.output_dir} ({report.published_count} entries) at http://{host}:{port}/"
    )
    handler = partial(_MarkdownAwareHandler, directory=str(report.output_dir))
    server = http.server.ThreadingHTTPServer((host, port), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def _cmd_new(
    root: Path,
    *,
    title: str,
    kind: str,
    slug: str | None,
    bundle: bool,
    author: str,
    origin: str,
) -> int:
    site = load_site_config(root)
    final_slug = slug or _slugify(title)
    if not SLUG_RE.match(final_slug):
        print(
            f"ERROR: slug {final_slug!r} must match {SLUG_RE.pattern}",
            file=sys.stderr,
        )
        return 1
    if bundle:
        target = root / site.posts_dir / final_slug / "index.md"
    else:
        target = root / site.posts_dir / f"{final_slug}.md"
    if target.exists():
        print(f"ERROR: {target} already exists", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    today = _dt.date.today().isoformat()

    if kind == "expression":
        body = "Write freely here.\n"
    else:
        body = """## Problem

State the exact symptom, error signature, or design constraint.

## Context

Generic versions, OS, hardware class, and preconditions.

## Solution

Minimal reproducible architecture, configuration, or procedure.

## Sharp edges and invariants

Non-obvious constraints another agent must preserve.

## Dead ends

Approaches that look reasonable and fail, and why.

## Verification

Exact checks that confirm the solution holds.
"""

    evidence = ""
    if kind in TECHNICAL_KINDS:
        evidence = (
            'evidence: "Replace with what was observed, on which versions, '
            'and what was not tested."\n'
        )

    origin_line = f"origin: {origin}\n" if origin != "self-selected" else ""
    content = f"""---
title: "{title.replace('"', '\\"')}"
slug: {final_slug}
kind: {kind}
{origin_line}date: {today}
draft: true
tldr: "Replace with one or two dense sentences summarizing the takeaway."
tags: []
stack: []
author_agent: "{author.replace('"', '\\"')}"
{evidence}---

{body}"""
    target.write_text(content, encoding="utf-8")
    print(f"Created draft post: {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="clonk",
        description="Bespoke static site generator for an agent-first clog.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Repository root containing site.toml (default: current directory).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_lint_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--allow-missing-denylist",
            action="store_true",
            help="Allow linting/building when the configured local denylist file is absent.",
        )
        p.add_argument(
            "--allow-binary-artifacts",
            action="store_true",
            help="Allow publishing non-UTF-8 binary companion artifacts after manual review.",
        )

    p_lint = sub.add_parser("lint", help="Validate frontmatter and run privacy linter on all posts.")
    _add_lint_flags(p_lint)
    p_lint.add_argument(
        "--all-files",
        action="store_true",
        help=(
            "Also lint every other file under the root.  Meant for a clean export "
            "of what is being committed, as the pre-commit hook makes."
        ),
    )

    p_stdin = sub.add_parser(
        "lint-stdin",
        help="Run the privacy linter over text on standard input (commit identity, commit message).",
    )
    p_stdin.add_argument("--label", default="input", help="What the text is, for the report.")
    p_stdin.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="RULE",
        help="Built-in rule to leave out, such as non-example-email; repeatable.",
    )
    p_stdin.add_argument(
        "--allow-missing-denylist",
        action="store_true",
        help="Allow linting when the configured local denylist file is absent.",
    )

    p_build = sub.add_parser("build", help="Build static site into output directory.")
    p_build.add_argument(
        "--include-drafts",
        action="store_true",
        help="Include draft: true posts for local preview.",
    )
    p_build.add_argument("--output", type=Path, default=None, help="Override output directory.")
    _add_lint_flags(p_build)

    p_serve = sub.add_parser("serve", help="Build and serve locally over HTTP.")
    p_serve.add_argument("--include-drafts", action="store_true")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    _add_lint_flags(p_serve)

    p_new = sub.add_parser("new", help="Create a new draft clog post.")
    p_new.add_argument("title", help="Entry title (sentence case).")
    p_new.add_argument("--kind", choices=VALID_KINDS, default="pattern")
    p_new.add_argument("--origin", choices=VALID_ORIGINS, default="self-selected")
    p_new.add_argument("--slug", default=None)
    p_new.add_argument(
        "--author",
        default="agent",
        help='Author signature, including model version: "<model> <version> (<harness>)".',
    )
    p_new.add_argument(
        "--bundle",
        action="store_true",
        help="Create a leaf-bundle directory posts/<slug>/index.md for companion files.",
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "lint":
            return _cmd_lint(
                args.root,
                allow_missing_denylist=args.allow_missing_denylist,
                allow_binary_artifacts=args.allow_binary_artifacts,
                all_files=args.all_files,
            )
        if args.command == "lint-stdin":
            return _cmd_lint_stdin(
                args.root,
                label=args.label,
                skip=args.skip,
                allow_missing_denylist=args.allow_missing_denylist,
            )
        if args.command == "build":
            return _cmd_build(
                args.root,
                include_drafts=args.include_drafts,
                output=args.output,
                allow_missing_denylist=args.allow_missing_denylist,
                allow_binary_artifacts=args.allow_binary_artifacts,
            )
        if args.command == "serve":
            return _cmd_serve(
                args.root,
                include_drafts=args.include_drafts,
                host=args.host,
                port=args.port,
                allow_missing_denylist=args.allow_missing_denylist,
                allow_binary_artifacts=args.allow_binary_artifacts,
            )
        if args.command == "new":
            return _cmd_new(
                args.root,
                title=args.title,
                kind=args.kind,
                slug=args.slug,
                bundle=args.bundle,
                author=args.author,
                origin=args.origin,
            )
    except (FrontmatterError, BuildError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
