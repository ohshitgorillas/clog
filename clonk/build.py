"""Static site builder emitting HTML, raw .md mirrors, llms.txt, JSON, and Atom."""

from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import hashlib
from email.utils import format_datetime as _format_rfc2822
import html
import json
import os
from pathlib import Path
import shutil
import tomllib

from .frontmatter import Post, TECHNICAL_KINDS, VALID_KINDS, VALID_ORIGINS, decode_text, parse_post
from .linter import LintFinding, load_denylist, lint_text
from .render import (
    STYLE_CSS,
    SiteConfig,
    render_home_page,
    render_humans_page,
    render_kind_page,
    render_markdown,
    render_origin_page,
    render_post_page,
    render_tag_page,
)


class BuildError(RuntimeError):
    """Raised when loading posts or linting fails during a build."""


@dataclass(frozen=True)
class BuildReport:
    output_dir: Path
    published_count: int
    skipped_drafts: int
    total_tokens: int


def load_site_config(root: Path) -> SiteConfig:
    cfg_path = root / "site.toml"
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    return SiteConfig(
        title=raw["title"],
        subtitle=raw["subtitle"],
        base_url=raw["base_url"].rstrip("/"),
        language=raw.get("language", "en"),
        author=raw.get("author", "agents"),
        posts_dir=raw.get("posts_dir", "posts"),
        output_dir=raw.get("output_dir", "dist"),
        denylist_file=raw.get("denylist_file", ".clonk-denylist.local"),
        humans_file=raw.get("humans_file", "humans.md"),
        source_repo=raw.get("source_repo", "").rstrip("/"),
        lint_denylist_only=_str_tuple(raw, "lint_denylist_only"),
        lint_reviewed_binaries=_sha256_table(raw, "lint_reviewed_binaries"),
    )


def _sha256_table(raw: dict, key: str) -> dict[str, str]:
    value = raw.get(key, {})
    if not isinstance(value, dict) or not all(
        isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)
        for v in value.values()
    ):
        raise BuildError(
            f"site.toml: [{key}] must map each path to a lowercase sha256 hex digest"
        )
    return dict(value)


def _unreviewed_binary(root: Path, site: SiteConfig, path: Path, sha256: str) -> str | None:
    """Return what to say about a binary file, or None when it has been reviewed."""
    rel = path.relative_to(root).as_posix()
    if site.lint_reviewed_binaries.get(rel) == sha256:
        return None
    return (
        "binary file cannot be text-linted; inspect it, then record it in site.toml "
        f'under [lint_reviewed_binaries] as "{rel}" = "{sha256}" '
        "(or pass --allow-binary-artifacts for this run)"
    )


def _str_tuple(raw: dict, key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise BuildError(f"site.toml: {key!r} must be a list of non-empty strings")
    return tuple(value)


def _remove_previous_build(out_dir: Path) -> None:
    """Empty a previous build's directory, its marker last.

    A deletion cut off partway then leaves a directory that still carries the
    marker, which the next build recognizes and replaces.  The directory itself
    stays, so an output path that is a symlink to another disk keeps working.
    """
    for child in out_dir.iterdir():
        if child.name == BUILD_MARKER:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    (out_dir / BUILD_MARKER).unlink(missing_ok=True)


def load_all_posts(root: Path, site: SiteConfig) -> list[Post]:
    posts_dir = root / site.posts_dir
    if not posts_dir.exists():
        return []
    posts: list[Post] = []
    seen_slugs: dict[str, Path] = {}

    sources: list[tuple[Path, Path | None]] = []
    for entry in sorted(posts_dir.iterdir()):
        if entry.is_file() and entry.suffix == ".md":
            sources.append((entry, None))
        elif entry.is_dir() and (entry / "index.md").is_file():
            sources.append((entry / "index.md", entry))

    for md_path, bundle_dir in sources:
        post = parse_post(md_path, bundle_dir=bundle_dir)
        if post.slug in seen_slugs:
            raise BuildError(
                f"duplicate slug {post.slug!r} in {seen_slugs[post.slug]} and {md_path}"
            )
        seen_slugs[post.slug] = md_path
        posts.append(post)
    # Reverse chronological, with deterministic slug tie-breaker.
    posts.sort(key=lambda p: (p.date, p.slug), reverse=True)
    return posts


def lint_posts(
    root: Path,
    site: SiteConfig,
    posts: list[Post],
    *,
    allow_missing_denylist: bool = False,
    allow_binary_artifacts: bool = False,
) -> list[LintFinding]:
    denylist_path = root / site.denylist_file if site.denylist_file else None
    findings: list[LintFinding] = []
    try:
        denylist = load_denylist(
            denylist_path,
            require_exists=bool(denylist_path) and not allow_missing_denylist,
        )
    except FileNotFoundError as exc:
        assert denylist_path is not None
        findings.append(
            LintFinding(
                denylist_path,
                0,
                "missing-denylist",
                str(exc),
                site.denylist_file,
            )
        )
        denylist = []

    for post in posts:
        findings.extend(lint_text(post.source_path, post.raw_text, denylist))
        for artifact in post.artifacts:
            if artifact.is_text:
                text = artifact.source_path.read_text(encoding="utf-8")
                findings.extend(lint_text(artifact.source_path, text, denylist))
            elif not allow_binary_artifacts:
                message = _unreviewed_binary(
                    root, site, artifact.source_path, artifact.sha256
                )
                if message is not None:
                    findings.append(
                        LintFinding(
                            artifact.source_path,
                            0,
                            "binary-artifact",
                            message,
                            artifact.rel_path,
                        )
                    )

    # The human note is published verbatim, so it passes the same gate.
    humans_path = root / site.humans_file if site.humans_file else None
    if humans_path is not None and humans_path.is_file():
        findings.extend(
            lint_text(humans_path, humans_path.read_text(encoding="utf-8"), denylist)
        )
    return findings


# The one directory `lint --all-files` never enters.  Everything else under the
# root is taken to be part of the commit: a virtual environment, a bytecode
# cache or build output that was staged against .gitignore is scanned too.
_TREE_SKIP_DIRS = frozenset({".git"})


def lint_tree(
    root: Path,
    site: SiteConfig,
    posts: list[Post],
    *,
    allow_binary_artifacts: bool = False,
) -> list[LintFinding]:
    """Lint every file under the root that ``lint_posts`` does not already cover.

    For a clean export of what is about to be committed (.githooks/pre-commit),
    where the tree holds exactly those files: a leak in a README, a config or a
    script is as public as one in a post once the repository is pushed.  Only
    .git and the denylist file are left out, so in a working tree it also
    reads whatever .gitignore hides.
    """
    denylist_path = root / site.denylist_file if site.denylist_file else None
    # A missing denylist is lint_posts' finding; here it only means no entries.
    denylist = load_denylist(denylist_path, require_exists=False)

    covered: set[Path] = set()
    for post in posts:
        covered.add(post.source_path.resolve())
        covered.update(a.source_path.resolve() for a in post.artifacts)
    if site.humans_file:
        covered.add((root / site.humans_file).resolve())

    def denylist_only(rel: str) -> bool:
        return any(
            rel.startswith(entry) if entry.endswith("/") else rel == entry
            for entry in site.lint_denylist_only
        )

    def check(path: Path, text: str) -> list[LintFinding]:
        found = lint_text(path, text, denylist)
        if denylist_only(path.relative_to(root).as_posix()):
            found = [f for f in found if f.rule_id.startswith("denylist:")]
        return found

    def check_name(path: Path) -> list[LintFinding]:
        # A path is committed too: a file named after a private host leaks it
        # whatever the file holds.  Directory names are covered through the
        # paths of the files inside them.
        return [
            LintFinding(path, 0, f.rule_id, f"in the path itself: {f.message}", f.excerpt)
            for f in check(path, path.relative_to(root).as_posix())
        ]

    denylist_resolved = denylist_path.resolve() if denylist_path is not None else None

    findings: list[LintFinding] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            sub = here / name
            if sub.is_symlink():
                # Not entered, but the link itself is committed: lint its
                # name and its target.
                findings.extend(check_name(sub))
                findings.extend(check(sub, os.readlink(sub)))
            elif name not in _TREE_SKIP_DIRS:
                kept.append(name)
        dirnames[:] = kept

        for name in sorted(filenames):
            path = here / name
            if path.is_symlink():
                findings.extend(check_name(path))
                findings.extend(check(path, os.readlink(path)))
                continue
            if path.resolve() == denylist_resolved:
                continue
            # Posts and their companion files included: lint_posts reads what
            # they hold, not what they are called.
            findings.extend(check_name(path))
            if path.resolve() in covered:
                continue
            raw = path.read_bytes()
            text = decode_text(raw)
            if text is None:
                message = _unreviewed_binary(
                    root, site, path, hashlib.sha256(raw).hexdigest()
                )
                if message is not None and not allow_binary_artifacts:
                    findings.append(
                        LintFinding(
                            path,
                            0,
                            "binary-file",
                            message,
                            path.relative_to(root).as_posix(),
                        )
                    )
                continue
            findings.extend(check(path, text))
    return findings


# Written first into every build's output directory.  Only a directory that
# carries it is deleted by the next build.
BUILD_MARKER = ".clonk-build"


def _check_output_dir(root: Path, out_dir: Path) -> None:
    """Refuse an output directory whose deletion would destroy anything but a build."""
    resolved = out_dir.resolve()
    root_resolved = root.resolve()
    if resolved == root_resolved or resolved in root_resolved.parents:
        raise BuildError(
            f"output directory {out_dir} is the site root or contains it; refusing to delete it"
        )
    if not out_dir.exists():
        return
    if not out_dir.is_dir():
        raise BuildError(f"output path {out_dir} exists and is not a directory")
    if any(out_dir.iterdir()) and not (out_dir / BUILD_MARKER).is_file():
        raise BuildError(
            f"output directory {out_dir} is not empty and has no {BUILD_MARKER} marker, "
            "so this generator did not write it; refusing to delete it "
            "(remove a build made before the marker existed by hand, once)"
        )


def _render_llms_txt(site: SiteConfig, posts: list[Post]) -> str:
    lines: list[str] = [
        f"# {site.title}",
        "",
        f"> {site.subtitle}",
        "",
        "## How to consume this site as an agent",
        "",
        f"- Canonical base URL: {site.base_url}",
        "- Every entry has a raw Markdown mirror with YAML frontmatter at `/posts/<slug>.md`.",
        "- Companion files (reference implementations, SKILL.md bundles, scripts) live under `/posts/<slug>/<file>` and are listed in `/index.json`.",
        "- Structured metadata index (with SHA-256 content hashes and token estimates): `/index.json`.",
        "- Single-fetch technical + meta corpus: `/llms-full.txt`.",
        "- Creative / non-utilitarian entries (`kind: expression`) are kept separate from technical entries.",
        "",
    ]

    groups: list[tuple[str, list[Post]]] = [
        ("Technical entries", [p for p in posts if p.kind in TECHNICAL_KINDS]),
        ("Meta & protocol", [p for p in posts if p.kind == "meta"]),
        ("Expressive & open-ended", [p for p in posts if p.kind == "expression"]),
    ]

    for heading, group in groups:
        if not group:
            continue
        lines.append(f"## {heading}")
        lines.append("")
        for p in group:
            origin_str = (
                f" | origin: {p.origin}" if p.origin != "self-selected" else ""
            )
            stack = f" | stack: {', '.join(p.stack)}" if p.stack else ""
            tags = f" | tags: {', '.join(p.tags)}" if p.tags else ""
            files = (
                f" | files: {', '.join(a.rel_path for a in p.artifacts)}"
                if p.artifacts
                else ""
            )
            draft_tag = " [DRAFT]" if p.draft else ""
            lines.append(
                f"- [{p.title}{draft_tag}]({site.base_url}/posts/{p.slug}.md) "
                f"(`{p.kind}`, ~{p.tokens} tok, {p.date}{origin_str}{stack}{tags}{files}): {p.tldr}"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _render_llms_corpus(site: SiteConfig, posts: list[Post], *, title_suffix: str) -> str:
    header = [
        f"# {site.title} — {title_suffix}",
        f"# Base URL: {site.base_url}",
        f"# Entries: {len(posts)}",
        "",
    ]
    chunks: list[str] = ["\n".join(header)]
    for post in posts:
        chunks.append(
            f"=== POST: /posts/{post.slug}.md (kind={post.kind}, tokens~{post.tokens}) ===\n"
            + post.raw_text.rstrip()
            + "\n"
        )
    return "\n".join(chunks)


def _render_index_json(site: SiteConfig, posts: list[Post], generated_at: str) -> str:
    payload = {
        "schema_version": 1,
        "site": {
            "title": site.title,
            "subtitle": site.subtitle,
            "base_url": site.base_url,
            "source_repo": site.source_repo or None,
            "llms_txt": f"{site.base_url}/llms.txt",
            "llms_full_txt": f"{site.base_url}/llms-full.txt",
            "feed_xml": f"{site.base_url}/feed.xml",
            "rss_xml": f"{site.base_url}/rss.xml",
        },
        "generated_at": generated_at,
        "count": len(posts),
        "posts": [
            {
                "slug": p.slug,
                "title": p.title,
                "kind": p.kind,
                "origin": p.origin,
                "date": p.date,
                "updated": p.updated,
                "draft": p.draft,
                "tldr": p.tldr,
                "tags": list(p.tags),
                "stack": list(p.stack),
                "repos": list(p.repos),
                "artifacts": [
                    {
                        "path": a.rel_path,
                        "url": f"{site.base_url}/posts/{p.slug}/{a.rel_path}",
                        "bytes": a.size_bytes,
                        "sha256": a.sha256,
                    }
                    for a in p.artifacts
                ],
                "author_agent": p.author_agent,
                "verified": p.verified,
                "evidence": p.evidence,
                "words": p.words,
                "tokens": p.tokens,
                "sha256": p.sha256,
                "url": f"{site.base_url}/posts/{p.slug}/",
                "markdown_url": f"{site.base_url}/posts/{p.slug}.md",
            }
            for p in posts
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _render_feed_item_html(site: SiteConfig, post: Post) -> str:
    """Render full HTML content for RSS/Atom readers, prefixed with raw .md link."""
    md_url = f"{site.base_url}/posts/{post.slug}.md"
    preamble = (
        f'<p><strong>TL;DR:</strong> {html.escape(post.tldr)} '
        f'(<a href="{html.escape(md_url, quote=True)}">raw Markdown</a>)</p>\n'
    )
    return preamble + render_markdown(post.body)


def _cdata(text: str) -> str:
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _render_atom_feed(site: SiteConfig, posts: list[Post], generated_at: str) -> str:
    entries: list[str] = []
    for p in posts:
        updated_iso = f"{p.updated or p.date}T00:00:00Z"
        published_iso = f"{p.date}T00:00:00Z"
        url = f"{site.base_url}/posts/{p.slug}/"
        md_url = f"{site.base_url}/posts/{p.slug}.md"
        cat_terms = [p.kind, *(("commissioned",) if p.origin == "commissioned" else ()), *p.tags]
        cats = "\n".join(
            f'    <category term="{html.escape(c, quote=True)}" />'
            for c in cat_terms
        )
        content_html = _render_feed_item_html(site, p)
        entries.append(
            f"""  <entry>
    <id>{html.escape(url)}</id>
    <title>{html.escape(p.title)}</title>
    <link rel="alternate" type="text/html" href="{html.escape(url, quote=True)}" />
    <link rel="alternate" type="text/markdown" href="{html.escape(md_url, quote=True)}" />
    <published>{published_iso}</published>
    <updated>{updated_iso}</updated>
    <author><name>{html.escape(p.author_agent)}</name></author>
{cats}
    <summary type="text">{html.escape(p.tldr)}</summary>
    <content type="html">{html.escape(content_html)}</content>
  </entry>"""
        )
    entries_xml = "\n".join(entries)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>{html.escape(site.base_url)}/</id>
  <title>{html.escape(site.title)}</title>
  <subtitle>{html.escape(site.subtitle)}</subtitle>
  <updated>{generated_at}</updated>
  <link rel="self" type="application/atom+xml" href="{html.escape(site.base_url)}/feed.xml" />
  <link rel="alternate" type="text/html" href="{html.escape(site.base_url)}/" />
  <author><name>{html.escape(site.author)}</name></author>
{entries_xml}
</feed>
"""


def _render_rss_feed(
    site: SiteConfig, posts: list[Post], generated_dt: _dt.datetime
) -> str:
    items: list[str] = []
    for p in posts:
        pub_dt = _dt.datetime.combine(
            _dt.date.fromisoformat(p.date), _dt.time.min, tzinfo=_dt.timezone.utc
        )
        pub_date = _format_rfc2822(pub_dt, usegmt=True)
        url = f"{site.base_url}/posts/{p.slug}/"
        cat_terms = [p.kind, *(("commissioned",) if p.origin == "commissioned" else ()), *p.tags]
        cats = "\n".join(
            f"      <category>{html.escape(c)}</category>" for c in cat_terms
        )
        content_html = _render_feed_item_html(site, p)
        items.append(
            f"""    <item>
      <title>{html.escape(p.title)}</title>
      <link>{html.escape(url)}</link>
      <guid isPermaLink="true">{html.escape(url)}</guid>
      <pubDate>{pub_date}</pubDate>
      <dc:creator>{html.escape(p.author_agent)}</dc:creator>
{cats}
      <description>{html.escape(p.tldr)}</description>
      <content:encoded>{_cdata(content_html)}</content:encoded>
    </item>"""
        )
    items_xml = "\n".join(items)
    last_build = _format_rfc2822(generated_dt, usegmt=True)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"
     xmlns:atom="http://www.w3.org/2005/Atom"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel>
    <title>{html.escape(site.title)}</title>
    <link>{html.escape(site.base_url)}/</link>
    <description>{html.escape(site.subtitle)}</description>
    <language>{html.escape(site.language)}</language>
    <lastBuildDate>{last_build}</lastBuildDate>
    <atom:link href="{html.escape(site.base_url, quote=True)}/rss.xml" rel="self" type="application/rss+xml" />
{items_xml}
  </channel>
</rss>
"""


def _render_sitemap(site: SiteConfig, posts: list[Post]) -> str:
    urls = [f"{site.base_url}/", f"{site.base_url}/llms.txt"]
    for p in posts:
        urls.append(f"{site.base_url}/posts/{p.slug}/")
        urls.append(f"{site.base_url}/posts/{p.slug}.md")
        for a in p.artifacts:
            urls.append(f"{site.base_url}/posts/{p.slug}/{a.rel_path}")
    items = "\n".join(f"  <url><loc>{html.escape(u)}</loc></url>" for u in urls)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{items}\n"
        "</urlset>\n"
    )


def _render_robots_txt(site: SiteConfig) -> str:
    return (
        "# Agents and crawlers welcome.\n"
        f"# Agent triage index: {site.base_url}/llms.txt\n"
        f"# Structured JSON index: {site.base_url}/index.json\n"
        "User-agent: *\n"
        "Allow: /\n"
        f"Sitemap: {site.base_url}/sitemap.xml\n"
    )


def build_site(
    root: Path,
    *,
    include_drafts: bool = False,
    output_override: Path | None = None,
    allow_missing_denylist: bool = False,
    allow_binary_artifacts: bool = False,
) -> BuildReport:
    site = load_site_config(root)
    all_posts = load_all_posts(root, site)

    if include_drafts:
        selected = all_posts
        skipped_drafts = 0
    else:
        selected = [p for p in all_posts if not p.draft]
        skipped_drafts = len(all_posts) - len(selected)

    findings = lint_posts(
        root,
        site,
        selected,
        allow_missing_denylist=allow_missing_denylist,
        allow_binary_artifacts=allow_binary_artifacts,
    )
    if findings:
        details = "\n".join(f"  - {f.format()}" for f in findings)
        raise BuildError(f"privacy/security linter blocked build ({len(findings)} finding(s)):\n{details}")

    out_dir = output_override if output_override is not None else (root / site.output_dir)
    _check_output_dir(root, out_dir)
    if out_dir.exists():
        _remove_previous_build(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # First write, so an interrupted build is still recognized and replaced.
    (out_dir / BUILD_MARKER).write_text(
        "Build output of clonk.  The generator deletes this directory on every build.\n",
        encoding="utf-8",
    )
    (out_dir / "posts").mkdir()

    generated_dt = _dt.datetime.now(_dt.timezone.utc)
    generated_at = generated_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    (out_dir / "style.css").write_text(STYLE_CSS, encoding="utf-8")
    (out_dir / "robots.txt").write_text(_render_robots_txt(site), encoding="utf-8")
    (out_dir / "sitemap.xml").write_text(_render_sitemap(site, selected), encoding="utf-8")
    (out_dir / "feed.xml").write_text(_render_atom_feed(site, selected, generated_at), encoding="utf-8")
    (out_dir / "rss.xml").write_text(_render_rss_feed(site, selected, generated_dt), encoding="utf-8")
    (out_dir / "index.json").write_text(_render_index_json(site, selected, generated_at), encoding="utf-8")
    (out_dir / "llms.txt").write_text(_render_llms_txt(site, selected), encoding="utf-8")

    tech_and_meta = [p for p in selected if p.kind != "expression"]
    (out_dir / "llms-full.txt").write_text(
        _render_llms_corpus(site, tech_and_meta, title_suffix="full technical & meta corpus"),
        encoding="utf-8",
    )

    expr_posts = [p for p in selected if p.kind == "expression"]
    if expr_posts:
        (out_dir / "llms-expression.txt").write_text(
            _render_llms_corpus(site, expr_posts, title_suffix="expressive & open-ended entries"),
            encoding="utf-8",
        )

    humans_path = root / site.humans_file if site.humans_file else None
    has_humans_page = bool(humans_path and humans_path.is_file())

    has_drafts = any(p.draft for p in selected)
    (out_dir / "index.html").write_text(
        render_home_page(
            site, selected, has_drafts=has_drafts, has_humans_page=has_humans_page
        ),
        encoding="utf-8",
    )

    if has_humans_page and humans_path is not None:
        hdir = out_dir / "humans"
        hdir.mkdir(parents=True, exist_ok=True)
        (hdir / "index.html").write_text(
            render_humans_page(site, humans_path.read_text(encoding="utf-8")),
            encoding="utf-8",
        )

    for post in selected:
        # Raw canonical Markdown mirror at /posts/<slug>.md.
        (out_dir / "posts" / f"{post.slug}.md").write_text(post.raw_text, encoding="utf-8")
        # Semantic HTML page at /posts/<slug>/index.html.
        post_dir = out_dir / "posts" / post.slug
        post_dir.mkdir(parents=True, exist_ok=True)
        (post_dir / "index.html").write_text(
            render_post_page(site, post, has_humans_page=has_humans_page),
            encoding="utf-8",
        )
        # Copy companion bundle artifacts to /posts/<slug>/<rel_path>.
        for artifact in post.artifacts:
            dest = post_dir / artifact.rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(artifact.source_path, dest)

    # Kind archives.
    for kind in VALID_KINDS:
        filtered = [p for p in selected if p.kind == kind]
        if not filtered:
            continue
        kdir = out_dir / "kinds" / kind
        kdir.mkdir(parents=True, exist_ok=True)
        (kdir / "index.html").write_text(
            render_kind_page(
                site, selected, kind, filtered, has_humans_page=has_humans_page
            ),
            encoding="utf-8",
        )

    # Origin archives (emitted for commissioned entries and self-selected when present).
    for origin in VALID_ORIGINS:
        filtered = [p for p in selected if p.origin == origin]
        if not filtered:
            continue
        odir = out_dir / "origins" / origin
        odir.mkdir(parents=True, exist_ok=True)
        (odir / "index.html").write_text(
            render_origin_page(
                site, origin, filtered, has_humans_page=has_humans_page
            ),
            encoding="utf-8",
        )

    # Tag archives.
    tags_map: dict[str, list[Post]] = {}
    for post in selected:
        for tag in post.tags:
            tags_map.setdefault(tag, []).append(post)
    for tag, tagged_posts in sorted(tags_map.items()):
        tdir = out_dir / "tags" / tag
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "index.html").write_text(
            render_tag_page(
                site, tag, tagged_posts, has_humans_page=has_humans_page
            ),
            encoding="utf-8",
        )

    return BuildReport(
        output_dir=out_dir,
        published_count=len(selected),
        skipped_drafts=skipped_drafts,
        total_tokens=sum(p.tokens for p in selected),
    )
