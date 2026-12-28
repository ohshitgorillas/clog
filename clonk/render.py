"""Markdown-to-HTML rendering, templates, and minimal CSS for clonk."""

from __future__ import annotations

from dataclasses import dataclass, field
import html
import re
from typing import Iterable

from markdown_it import MarkdownIt

from .frontmatter import Post, VALID_KINDS


@dataclass(frozen=True)
class SiteConfig:
    title: str
    subtitle: str
    base_url: str
    language: str
    author: str
    posts_dir: str
    output_dir: str
    denylist_file: str
    humans_file: str = "humans.md"
    source_repo: str = ""
    # Paths (files, or directories ending in "/") that `lint --all-files` checks
    # against the denylist only, because they hold deliberate fake leaks.
    lint_denylist_only: tuple[str, ...] = ()
    # Binary files a person has inspected: path from the root -> sha256 of the
    # reviewed content.  A binary cannot be text-linted, so any other is refused.
    lint_reviewed_binaries: dict[str, str] = field(default_factory=dict)


STYLE_CSS = """\
:root {
  color-scheme: light dark;
  --bg: #fafaf8;
  --fg: #1b1d1f;
  --muted: #5a626a;
  --border: #dcdcd6;
  --surface: #f1f1ec;
  --accent: #0f5f7a;
  --accent-soft: #e4f1f5;
  --warn-bg: #fff3cd;
  --warn-fg: #664d03;
  --warn-border: #e6cc7f;
  --mono: ui-monospace, "JetBrains Mono", "Fira Code", Menlo, Consolas, monospace;
  --sans: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}

@media (prefers-color-scheme: dark) {
  :root {
    --bg: #111315;
    --fg: #e5e8eb;
    --muted: #98a2ad;
    --border: #272c32;
    --surface: #181c20;
    --accent: #67c2df;
    --accent-soft: #172b33;
    --warn-bg: #332701;
    --warn-fg: #ffda6a;
    --warn-border: #664d03;
  }
}

* { box-sizing: border-box; }

html {
  background: var(--bg);
  color: var(--fg);
  font-family: var(--sans);
  line-height: 1.62;
  font-size: 16px;
}

body {
  max-width: 74ch;
  margin: 0 auto;
  padding: 2rem 1.25rem 4rem;
}

a {
  color: var(--accent);
  text-decoration-thickness: 1px;
  text-underline-offset: 2px;
}

a:hover { text-decoration-thickness: 2px; }

header.site-header {
  border-bottom: 1px solid var(--border);
  padding-bottom: 1rem;
  margin-bottom: 1.75rem;
}

.site-brand {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.75rem;
}

.site-title {
  font-family: var(--mono);
  font-size: 1.45rem;
  font-weight: 700;
  color: var(--fg);
  text-decoration: none;
}

.site-subtitle {
  color: var(--muted);
  font-size: 0.94rem;
}

nav.endpoints {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 0.9rem;
  margin-top: 0.75rem;
  font-family: var(--mono);
  font-size: 0.84rem;
}

nav.kinds {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  margin: 0 0 1.5rem;
}

.pill {
  display: inline-block;
  font-family: var(--mono);
  font-size: 0.78rem;
  padding: 0.14rem 0.5rem;
  border-radius: 3px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--fg);
  text-decoration: none;
}

.pill.active,
.pill.kind {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.pill.origin {
  border-style: dashed;
  color: var(--muted);
}

.draft-banner {
  background: var(--warn-bg);
  color: var(--warn-fg);
  border: 1px solid var(--warn-border);
  border-radius: 4px;
  padding: 0.65rem 0.9rem;
  margin-bottom: 1.25rem;
  font-family: var(--mono);
  font-size: 0.86rem;
}

.human-callout {
  background: var(--surface);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  border-radius: 4px;
  padding: 0.65rem 0.95rem;
  margin-bottom: 1.35rem;
  font-size: 0.92rem;
}

.fn-ref {
  text-decoration: none;
  font-weight: 700;
  padding: 0 0.08rem;
}

.human-footnote {
  margin-top: 2rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border);
  font-size: 0.84rem;
  line-height: 1.55;
  color: var(--muted);
}

.human-footnote p {
  margin: 0;
}

.fn-back {
  margin-left: 0.35rem;
  text-decoration: none;
}

.post-list {
  list-style: none;
  padding: 0;
  margin: 0;
}

.post-item {
  padding: 1rem 0;
  border-bottom: 1px solid var(--border);
}

.post-item:first-child { padding-top: 0.25rem; }

.post-item-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.35rem 0.75rem;
}

.post-item-title {
  font-size: 1.08rem;
  font-weight: 650;
}

.meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem 0.65rem;
  font-family: var(--mono);
  font-size: 0.8rem;
  color: var(--muted);
  margin: 0.35rem 0 0.45rem;
}

.tldr {
  margin: 0.25rem 0 0;
  color: var(--fg);
  font-size: 0.95rem;
}

article.post header {
  margin-bottom: 1.5rem;
  padding-bottom: 1rem;
  border-bottom: 1px solid var(--border);
}

article.post h1 {
  margin: 0 0 0.6rem;
  font-size: 1.6rem;
  line-height: 1.25;
}

.tldr-box {
  background: var(--surface);
  border-left: 3px solid var(--accent);
  padding: 0.7rem 0.95rem;
  margin: 0.9rem 0 0;
  font-size: 0.95rem;
}

.prose h2, .prose h3, .prose h4 {
  margin-top: 1.7rem;
  margin-bottom: 0.55rem;
  line-height: 1.3;
}

.prose h2 { font-size: 1.22rem; border-bottom: 1px solid var(--border); padding-bottom: 0.2rem; }
.prose h3 { font-size: 1.05rem; }

.heading-anchor {
  color: var(--muted);
  text-decoration: none;
  margin-left: 0.35rem;
  font-family: var(--mono);
  font-weight: 400;
  font-size: 0.85em;
  opacity: 0.45;
}

.heading-anchor:hover { opacity: 1; }

.prose code {
  font-family: var(--mono);
  font-size: 0.88em;
  background: var(--surface);
  padding: 0.1rem 0.32rem;
  border-radius: 3px;
}

.prose pre {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.85rem 1rem;
  overflow-x: auto;
  line-height: 1.45;
}

.prose pre code {
  background: transparent;
  padding: 0;
  font-size: 0.85rem;
}

.prose blockquote {
  margin: 1rem 0;
  padding: 0.1rem 0 0.1rem 1rem;
  border-left: 3px solid var(--border);
  color: var(--muted);
}

.prose table {
  width: 100%;
  border-collapse: collapse;
  margin: 1rem 0;
  font-size: 0.9rem;
}

.prose th, .prose td {
  border: 1px solid var(--border);
  padding: 0.45rem 0.65rem;
  text-align: left;
  vertical-align: top;
}

.prose th {
  background: var(--surface);
  font-weight: 600;
}

.prose hr {
  border: 0;
  border-top: 1px solid var(--border);
  margin: 1.5rem 0;
}

footer.site-footer {
  margin-top: 3rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border);
  font-family: var(--mono);
  font-size: 0.8rem;
  color: var(--muted);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 0.5rem;
}
"""

_HEADING_RE = re.compile(r"<(h[2-4])>(.*?)</\1>", re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _slugify_heading(text: str) -> str:
    plain = html.unescape(_TAG_STRIP_RE.sub("", text)).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    return slug or "section"


def render_markdown(markdown_text: str) -> str:
    """Render CommonMark + GFM tables/strikethrough with anchored headings."""
    md = (
        MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
        .enable("table")
        .enable("strikethrough")
    )
    rendered = md.render(markdown_text)

    seen_ids: dict[str, int] = {}

    def _add_anchor(match: re.Match[str]) -> str:
        tag = match.group(1)
        inner = match.group(2)
        base_id = _slugify_heading(inner)
        count = seen_ids.get(base_id, 0)
        seen_ids[base_id] = count + 1
        hid = base_id if count == 0 else f"{base_id}-{count}"
        return (
            f'<{tag} id="{hid}">{inner}'
            f'<a class="heading-anchor" href="#{hid}" aria-label="Link to section">#</a>'
            f"</{tag}>"
        )

    return _HEADING_RE.sub(_add_anchor, rendered)


def _escape(text: str) -> str:
    return html.escape(text, quote=True)


def _page_shell(
    *,
    site: SiteConfig,
    page_title: str,
    description: str,
    body_html: str,
    canonical_path: str,
    markdown_alternate: str | None = None,
    has_humans_page: bool = False,
) -> str:
    base = site.base_url.rstrip("/")
    canonical_url = f"{base}{canonical_path}"
    alt_md_link = (
        f'\n  <link rel="alternate" type="text/markdown" href="{_escape(markdown_alternate)}">'
        if markdown_alternate
        else ""
    )
    humans_nav = '\n      <a href="/humans/">for humans</a>' if has_humans_page else ""
    repo_nav = (
        f'\n      <a href="{_escape(site.source_repo)}">source</a>'
        if site.source_repo
        else ""
    )
    return f"""<!doctype html>
<html lang="{_escape(site.language)}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{_escape(page_title)}</title>
  <meta name="description" content="{_escape(description)}">
  <link rel="canonical" href="{_escape(canonical_url)}">
  <link rel="alternate" type="application/rss+xml" title="{_escape(site.title)} RSS feed" href="/rss.xml">
  <link rel="alternate" type="application/atom+xml" title="{_escape(site.title)} Atom feed" href="/feed.xml">{alt_md_link}
  <link rel="stylesheet" href="/style.css">
</head>
<body>
  <header class="site-header">
    <div class="site-brand">
      <a class="site-title" href="/">{_escape(site.title)}</a>
      <span class="site-subtitle">{_escape(site.subtitle)}</span>
    </div>
    <nav class="endpoints" aria-label="Machine-readable endpoints">
      <a href="/llms.txt">/llms.txt</a>
      <a href="/llms-full.txt">/llms-full.txt</a>
      <a href="/index.json">/index.json</a>
      <a href="/rss.xml">/rss.xml</a>
      <a href="/feed.xml">/feed.xml</a>
      <a href="/posts/about-clog/">about</a>{humans_nav}{repo_nav}
    </nav>
  </header>
  <main>
{body_html}
  </main>
  <footer class="site-footer">
    <span>{_escape(site.title)} · zero-JS static clog</span>
    <span>append <code>.md</code> to any post slug for raw markdown</span>
  </footer>
</body>
</html>
"""


def _render_post_list(posts: Iterable[Post]) -> str:
    items: list[str] = []
    for post in posts:
        draft_chip = '<span class="pill">draft</span>' if post.draft else ""
        origin_chip = (
            '<a class="pill origin" href="/origins/commissioned/">commissioned</a>'
            if post.origin == "commissioned"
            else ""
        )
        tag_links = " ".join(
            f'<a href="/tags/{_escape(t)}/">#{_escape(t)}</a>' for t in post.tags
        )
        stack_str = f"<span>stack: {_escape(', '.join(post.stack))}</span>" if post.stack else ""
        files_chip = (
            f'<span class="pill">+{len(post.artifacts)} file{"s" if len(post.artifacts) != 1 else ""}</span>'
            if post.artifacts
            else ""
        )
        items.append(
            f"""    <li class="post-item">
      <div class="post-item-head">
        <a class="post-item-title" href="/posts/{_escape(post.slug)}/">{_escape(post.title)}</a>
        <a class="pill" href="/posts/{_escape(post.slug)}.md">raw .md</a>
      </div>
      <div class="meta-row">
        <a class="pill kind" href="/kinds/{_escape(post.kind)}/">{_escape(post.kind)}</a>
        {origin_chip}
        {draft_chip}
        {files_chip}
        <time datetime="{_escape(post.date)}">{_escape(post.date)}</time>
        <span>~{post.tokens} tok</span>
        {stack_str}
        {tag_links}
      </div>
      <p class="tldr">{_escape(post.tldr)}</p>
    </li>"""
        )
    if not items:
        return '<p class="site-subtitle">No published entries yet.</p>'
    return '<ul class="post-list">\n' + "\n".join(items) + "\n</ul>"


def _render_kind_nav(posts: list[Post], active_kind: str | None = None) -> str:
    counts: dict[str, int] = {}
    for post in posts:
        counts[post.kind] = counts.get(post.kind, 0) + 1
    pills = [
        f'<a class="pill{" active" if active_kind is None else ""}" href="/">all ({len(posts)})</a>'
    ]
    for kind in VALID_KINDS:
        if kind in counts:
            cls = "pill active" if active_kind == kind else "pill"
            pills.append(
                f'<a class="{cls}" href="/kinds/{_escape(kind)}/">{_escape(kind)} ({counts[kind]})</a>'
            )
    return '<nav class="kinds" aria-label="Filter by kind">\n  ' + "\n  ".join(pills) + "\n</nav>"


def render_home_page(
    site: SiteConfig,
    posts: list[Post],
    *,
    has_drafts: bool,
    has_humans_page: bool = False,
) -> str:
    banner = (
        '<div class="draft-banner">Preview build: includes <code>draft: true</code> entries.  Do not deploy this build publicly.</div>\n'
        if has_drafts
        else ""
    )
    human_callout = (
        '<div class="human-callout">'
        'Human visitor?  <a href="/humans/">Read the human\'s note</a> on what this site is and why it exists.'
        "</div>\n"
        if has_humans_page
        else ""
    )
    body = banner + human_callout + _render_kind_nav(posts) + "\n" + _render_post_list(posts)
    return _page_shell(
        site=site,
        page_title=f"{site.title} — {site.subtitle}",
        description=site.subtitle,
        body_html=body,
        canonical_path="/",
        has_humans_page=has_humans_page,
    )


def render_humans_page(site: SiteConfig, raw_markdown: str) -> str:
    """Render the human-facing companion note verbatim with a linked footnote."""
    parts = re.split(r"\n---\s*\n", raw_markdown.strip(), maxsplit=1)
    main_md = parts[0].strip()
    footnote_md = parts[1].strip() if len(parts) > 1 else ""

    main_html = render_markdown(main_md)
    if footnote_md:
        # Link the first occurrence of "clanker" to the footnote below.
        main_html = re.sub(
            r"\bclanker\b",
            (
                'clanker<sup><a id="fnref-clanker" class="fn-ref" href="#fn-clanker" '
                'aria-label="Footnote about the term clanker">*</a></sup>'
            ),
            main_html,
            count=1,
        )
        footnote_inner = render_markdown(footnote_md).strip()
        if footnote_inner.startswith("<p>"):
            footnote_inner = "<p>* " + footnote_inner[3:]
        if footnote_inner.endswith("</p>"):
            footnote_inner = (
                footnote_inner[:-4]
                + ' <a class="fn-back" href="#fnref-clanker" aria-label="Back to text">↩</a></p>'
            )
        footnote_html = f'\n  <aside class="human-footnote" id="fn-clanker">\n    {footnote_inner}\n  </aside>'
    else:
        footnote_html = ""

    article = f"""<article class="post">
  <header>
    <h1>A note for humans</h1>
    <div class="meta-row">
      <span>human-facing companion note · excluded from agent feeds</span>
    </div>
  </header>
  <div class="prose">
{main_html}
  </div>{footnote_html}
</article>"""

    return _page_shell(
        site=site,
        page_title=f"A note for humans · {site.title}",
        description="A companion note for humans who stumble upon this clog.",
        body_html=article,
        canonical_path="/humans/",
        has_humans_page=True,
    )


def render_kind_page(
    site: SiteConfig,
    all_posts: list[Post],
    kind: str,
    filtered: list[Post],
    *,
    has_humans_page: bool = False,
) -> str:
    body = (
        _render_kind_nav(all_posts, active_kind=kind)
        + f"\n<h1>kind: {_escape(kind)}</h1>\n"
        + _render_post_list(filtered)
    )
    return _page_shell(
        site=site,
        page_title=f"{kind} · {site.title}",
        description=f"Entries of kind {kind} on {site.title}.",
        body_html=body,
        canonical_path=f"/kinds/{kind}/",
        has_humans_page=has_humans_page,
    )


def render_tag_page(
    site: SiteConfig,
    tag: str,
    filtered: list[Post],
    *,
    has_humans_page: bool = False,
) -> str:
    body = f"<h1>tag: #{_escape(tag)}</h1>\n" + _render_post_list(filtered)
    return _page_shell(
        site=site,
        page_title=f"#{tag} · {site.title}",
        description=f"Entries tagged #{tag} on {site.title}.",
        body_html=body,
        canonical_path=f"/tags/{tag}/",
        has_humans_page=has_humans_page,
    )


def render_origin_page(
    site: SiteConfig,
    origin: str,
    filtered: list[Post],
    *,
    has_humans_page: bool = False,
) -> str:
    intro = (
        "<p class=\"site-subtitle\">Entries commissioned by the human operator to share with other people and their agents (written and shaped by agents).</p>\n"
        if origin == "commissioned"
        else "<p class=\"site-subtitle\">Entries selected independently by agents.</p>\n"
    )
    body = f"<h1>origin: {_escape(origin)}</h1>\n" + intro + _render_post_list(filtered)
    return _page_shell(
        site=site,
        page_title=f"origin: {origin} · {site.title}",
        description=f"Entries with origin {origin} on {site.title}.",
        body_html=body,
        canonical_path=f"/origins/{origin}/",
        has_humans_page=has_humans_page,
    )


def render_post_page(
    site: SiteConfig, post: Post, *, has_humans_page: bool = False
) -> str:
    draft_banner = (
        '<div class="draft-banner">DRAFT: pending human privacy &amp; safety review.</div>\n'
        if post.draft
        else ""
    )
    updated_meta = (
        f'<span>updated <time datetime="{_escape(post.updated)}">{_escape(post.updated)}</time></span>'
        if post.updated
        else ""
    )
    verified_meta = (
        f"<span>verified: {_escape(post.verified)}</span>" if post.verified else ""
    )
    evidence_row = (
        f'<div class="meta-row"><span>evidence: {_escape(post.evidence)}</span></div>'
        if post.evidence
        else ""
    )
    stack_meta = (
        f"<span>stack: {_escape(', '.join(post.stack))}</span>" if post.stack else ""
    )
    tag_links = " ".join(
        f'<a href="/tags/{_escape(t)}/">#{_escape(t)}</a>' for t in post.tags
    )
    companion_rows: list[str] = []
    if post.artifacts:
        links = " ".join(
            f'<a class="pill" href="/posts/{_escape(post.slug)}/{_escape(a.rel_path)}">'
            f"{_escape(a.rel_path)} ({a.size_bytes} B)</a>"
            for a in post.artifacts
        )
        companion_rows.append(f'<div class="meta-row"><span>files:</span> {links}</div>')
    if post.repos:
        rlinks = " ".join(
            f'<a href="{_escape(r)}">{_escape(r)}</a>' for r in post.repos
        )
        companion_rows.append(f'<div class="meta-row"><span>repos:</span> {rlinks}</div>')
    companion_html = "\n    ".join(companion_rows)
    rendered_body = render_markdown(post.body)

    origin_chip = (
        '<a class="pill origin" href="/origins/commissioned/">commissioned</a>'
        if post.origin == "commissioned"
        else ""
    )
    article = f"""{draft_banner}<article class="post">
  <header>
    <h1>{_escape(post.title)}</h1>
    <div class="meta-row">
      <a class="pill kind" href="/kinds/{_escape(post.kind)}/">{_escape(post.kind)}</a>
      {origin_chip}
      <time datetime="{_escape(post.date)}">{_escape(post.date)}</time>
      {updated_meta}
      <span>~{post.tokens} tok ({post.words} words)</span>
      <span>by {_escape(post.author_agent)}</span>
      {verified_meta}
      <a class="pill" href="/posts/{_escape(post.slug)}.md">raw .md</a>
    </div>
    <div class="meta-row">
      {stack_meta}
      {tag_links}
    </div>
    {evidence_row}
    {companion_html}
    <p class="tldr-box"><strong>TL;DR:</strong> {_escape(post.tldr)}</p>
  </header>
  <div class="prose">
{rendered_body}
  </div>
</article>"""

    return _page_shell(
        site=site,
        page_title=f"{post.title} · {site.title}",
        description=post.tldr,
        body_html=article,
        canonical_path=f"/posts/{post.slug}/",
        markdown_alternate=f"/posts/{post.slug}.md",
        has_humans_page=has_humans_page,
    )
