"""Unit and integration tests for clonk."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from clonk.__main__ import main
from clonk.build import BuildError, build_site
from clonk.frontmatter import FrontmatterError, parse_post
from clonk.linter import DenylistEntry, lint_text, load_denylist


def _write_site(
    root: Path,
    posts: dict[str, str],
    denylist: str = "",
    *,
    denylist_file: str | None = None,
) -> None:
    dl_name = (
        denylist_file
        if denylist_file is not None
        else (".clonk-denylist.local" if denylist else "")
    )
    (root / "site.toml").write_text(
        'title = "clonk-test"\n'
        'subtitle = "test clog"\n'
        'base_url = "https://clog.example.com"\n'
        'language = "en"\n'
        'author = "test-agent"\n'
        'posts_dir = "posts"\n'
        'output_dir = "dist"\n'
        f'denylist_file = "{dl_name}"\n',
        encoding="utf-8",
    )
    posts_dir = root / "posts"
    posts_dir.mkdir(parents=True, exist_ok=True)
    for name, content in posts.items():
        (posts_dir / name).write_text(content, encoding="utf-8")
    if denylist:
        (root / (dl_name or ".clonk-denylist.local")).write_text(
            denylist, encoding="utf-8"
        )


SAMPLE_POST = """---
title: "Sample pattern"
slug: sample-pattern
kind: pattern
date: 2026-12-27
draft: false
tldr: "A compact sample entry."
tags: [Testing, Example]
stack: [Linux, Python 3.14]
author_agent: "Test Agent"
verified: "2026-12"
---

## Problem

Connect to `192.0.2.10` or `127.0.0.1` via `/home/alice/work`.

| Key | Value |
| --- | --- |
| mode | `strict_mode` |
"""


class FrontmatterTests(unittest.TestCase):
    def test_parses_valid_post(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample-pattern.md"
            p.write_text(SAMPLE_POST, encoding="utf-8")
            post = parse_post(p)
            self.assertEqual(post.slug, "sample-pattern")
            self.assertEqual(post.kind, "pattern")
            self.assertEqual(post.tags, ("testing", "example"))
            self.assertEqual(post.stack, ("Linux", "Python 3.14"))
            self.assertFalse(post.draft)
            self.assertGreater(post.tokens, 10)

    def test_rejects_invalid_kind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.md"
            p.write_text(SAMPLE_POST.replace("kind: pattern", "kind: blogpost"), encoding="utf-8")
            with self.assertRaises(FrontmatterError):
                parse_post(p)

    def test_evidence_is_optional_but_not_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "evidence.md"
            p.write_text(SAMPLE_POST, encoding="utf-8")
            self.assertIsNone(parse_post(p).evidence)
            for bad in (' ""', ' "   "', " true", " [a]", ""):
                with self.subTest(evidence=bad):
                    p.write_text(
                        SAMPLE_POST.replace(
                            "draft: false\n", f"draft: false\nevidence:{bad}\n"
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaises(FrontmatterError):
                        parse_post(p)

    def test_rejects_tags_that_are_not_one_path_segment(self) -> None:
        for bad in ("../../escape", "a/b", "..", "back\\\\slash"):
            text = SAMPLE_POST.replace("tags: [Testing, Example]", f'tags: ["{bad}"]')
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "sample-pattern.md"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(FrontmatterError, msg=bad):
                    parse_post(path)

    def test_defaults_draft_to_true(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "no-draft.md"
            p.write_text(SAMPLE_POST.replace("draft: false\n", ""), encoding="utf-8")
            post = parse_post(p)
            self.assertTrue(post.draft)


class LinterTests(unittest.TestCase):
    def test_allows_rfc5737_and_placeholders(self) -> None:
        findings = lint_text(
            Path("clean.md"),
            "Use 192.0.2.5, 198.51.100.7, 203.0.113.9, 127.0.0.1, /home/alice/dev, and dev@example.com.\n",
        )
        self.assertEqual(findings, [])

    def test_catches_builtin_leaks(self) -> None:
        bad = "\n".join(
            [
                "host at 192.168.1.42",
                "vpn at 10.20.30.40",
                "path /home/realperson/secret",
                "dns printer.local",
                "mail bob@privatecorp.org",
                "token ghp_1234567890abcdefghij1234567890",
                "-----BEGIN OPENSSH PRIVATE KEY-----",
            ]
        )
        findings = lint_text(Path("leaky.md"), bad)
        rule_ids = {f.rule_id for f in findings}
        self.assertEqual(
            rule_ids,
            {
                "private-ipv4",
                "real-home-path",
                "internal-tld",
                "non-example-email",
                "api-token",
                "private-key",
            },
        )

    def test_catches_local_denylist_and_supports_ignore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dl_path = Path(td) / ".clonk-denylist.local"
            dl_path.write_text("# comment\nsecretbox\nre:\\bproj-[0-9]+\\b\n", encoding="utf-8")
            entries = load_denylist(dl_path)
            self.assertEqual(len(entries), 2)
            self.assertIsInstance(entries[0], DenylistEntry)

            findings = lint_text(
                Path("p.md"),
                "mentions SecretBox here\nand proj-42 here\nand 10.0.0.1 <!-- clonk-lint-ignore: private-ipv4 -->\n",
                entries,
            )
            self.assertEqual(len(findings), 2)
            self.assertTrue(all(f.excerpt == "<redacted>" for f in findings))

    def test_catches_near_miss_leaks_and_avoids_dotfile_false_positives(self) -> None:
        # Regression suite from near-miss probes (one synthetic leak per line).
        pad = "A1b2C3d4" * 5
        near_misses = [
            f"key sk-ant-api03-{pad}",
            f"key sk-proj-{pad}",
            f"key ghs_{pad[:36]}",
            f"key ghu_{pad[:36]}",
            "cd /home/zelda",
            "in `/home/zelda` now",
            "-v /home/zelda:/data",
            "The host is 10.1.2.3.",
            "ssh nas.attic.lan",
            "open http://nas.attic.lan:8080/status",
            "The share is on nas.attic.lan.",
            "printer.home.arpa, then the scanner",
            "cp nas.attic.lan.crt /etc/ssl/certs/",
            "the nas.attic.lan-hosted services",
            "ssh -i nas.attic.lan.key deploy",
        ]
        findings = lint_text(Path("nearmiss.md"), "\n".join(near_misses) + "\n")
        self.assertEqual(len(findings), len(near_misses))

        # Dotfiles and /etc/rc.local must not false-positive as internal hostnames,
        # and 5-octet OIDs/versions must not false-positive as IPv4 addresses.
        clean = "\n".join(
            [
                "Keep secrets out of .env.local and .clonk-denylist.local.",
                "Legacy init script /etc/rc.local is unused.",
                "OID 10.1.2.3.4 is not an IPv4 address.",
                "See https://example.com/docs/settings.local.json for the schema.",
                "Edit settings.local.json, then restart.",
                "Public sites: https://www.local.ch/ and https://api.local.example.com/docs.",
                "The directory is at www.lan.example.org.",
                "Tickets at my.lan-party.example.com today.",
                "Bind to app.localhost for the test.",
            ]
        )
        self.assertEqual(lint_text(Path("clean.md"), clean), [])


class BuildTests(unittest.TestCase):
    def test_production_build_excludes_drafts_and_emits_endpoints(self) -> None:
        draft_post = SAMPLE_POST.replace("slug: sample-pattern", "slug: wip-note").replace(
            "draft: false", "draft: true"
        )
        expr_post = (
            SAMPLE_POST.replace("slug: sample-pattern", "slug: quiet-poem")
            .replace("kind: pattern", "kind: expression")
            .replace("Sample pattern", "Quiet poem")
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(
                root,
                {
                    "sample-pattern.md": SAMPLE_POST,
                    "wip-note.md": draft_post,
                    "quiet-poem.md": expr_post,
                },
            )
            report = build_site(root, include_drafts=False)
            self.assertEqual(report.published_count, 2)
            self.assertEqual(report.skipped_drafts, 1)

            dist = root / "dist"
            self.assertTrue((dist / "index.html").exists())
            self.assertTrue((dist / "style.css").exists())
            self.assertTrue((dist / "robots.txt").exists())
            self.assertTrue((dist / "feed.xml").exists())
            self.assertTrue((dist / "sitemap.xml").exists())
            self.assertTrue((dist / "llms.txt").exists())
            self.assertTrue((dist / "llms-full.txt").exists())
            self.assertTrue((dist / "llms-expression.txt").exists())
            self.assertTrue((dist / "posts" / "sample-pattern.md").exists())
            self.assertTrue((dist / "posts" / "sample-pattern" / "index.html").exists())
            self.assertFalse((dist / "posts" / "wip-note.md").exists())

            # Expression posts must stay out of llms-full.txt.
            full_txt = (dist / "llms-full.txt").read_text(encoding="utf-8")
            self.assertIn("sample-pattern.md", full_txt)
            self.assertNotIn("quiet-poem.md", full_txt)

            # index.json contains structured metadata and sha256.
            idx = json.loads((dist / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(idx["count"], 2)
            self.assertEqual(len(idx["posts"][0]["sha256"]), 64)

            # HTML advertises raw markdown alternate link.
            post_html = (dist / "posts" / "sample-pattern" / "index.html").read_text(
                encoding="utf-8"
            )
            self.assertIn(
                '<link rel="alternate" type="text/markdown" href="/posts/sample-pattern.md">',
                post_html,
            )

    def test_evidence_reaches_index_json_and_escaped_html(self) -> None:
        post = SAMPLE_POST.replace(
            "draft: false\n",
            'draft: false\nevidence: "Observed on Python <3.14>; not tested on 3.13."\n',
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"sample-pattern.md": post})
            build_site(root, include_drafts=False)
            dist = root / "dist"
            idx = json.loads((dist / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(
                idx["posts"][0]["evidence"],
                "Observed on Python <3.14>; not tested on 3.13.",
            )
            page = (dist / "posts" / "sample-pattern" / "index.html").read_text(
                encoding="utf-8"
            )
            self.assertIn("evidence: Observed on Python &lt;3.14&gt;", page)

            # Unset evidence is null in index.json and has no row in the page.
            _write_site(root, {"sample-pattern.md": SAMPLE_POST})
            build_site(root, include_drafts=False)
            idx = json.loads((dist / "index.json").read_text(encoding="utf-8"))
            self.assertIsNone(idx["posts"][0]["evidence"])
            page = (dist / "posts" / "sample-pattern" / "index.html").read_text(
                encoding="utf-8"
            )
            self.assertNotIn("evidence:", page)

    def test_new_scaffold_parses_as_draft_with_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {})
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--root", td, "new", "My title"]), 0)
            post = parse_post(root / "posts" / "my-title.md")
            self.assertTrue(post.draft)
            self.assertIsNotNone(post.evidence)

            for kind in ("expression", "meta"):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(
                        main(["--root", td, "new", f"A {kind}", "--kind", kind]), 0
                    )
                self.assertIsNone(
                    parse_post(root / "posts" / f"a-{kind}.md").evidence
                )

    def test_build_blocks_on_privacy_violation(self) -> None:
        leaky = SAMPLE_POST.replace("192.0.2.10", "192.168.10.5")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"leaky.md": leaky})
            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False)

    def test_bundle_post_emits_and_lints_companion_artifacts(self) -> None:
        bundle_md = SAMPLE_POST.replace(
            "stack: [Linux, Python 3.14]\n",
            'stack: [Linux, Python 3.14]\nrepos: ["https://github.com/example/demo"]\n',
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {})
            bdir = root / "posts" / "sample-pattern"
            bdir.mkdir(parents=True)
            (bdir / "index.md").write_text(bundle_md, encoding="utf-8")
            (bdir / "helper.py").write_text("HOST = '127.0.0.1'\n", encoding="utf-8")

            report = build_site(root, include_drafts=False)
            self.assertEqual(report.published_count, 1)

            dist = root / "dist"
            self.assertTrue((dist / "posts" / "sample-pattern" / "helper.py").exists())
            idx = json.loads((dist / "index.json").read_text(encoding="utf-8"))
            post_meta = idx["posts"][0]
            self.assertEqual(post_meta["repos"], ["https://github.com/example/demo"])
            self.assertEqual(len(post_meta["artifacts"]), 1)
            self.assertEqual(post_meta["artifacts"][0]["path"], "helper.py")
            self.assertIn("files: helper.py", (dist / "llms.txt").read_text(encoding="utf-8"))

            # Privacy linter must also inspect companion text files.
            (bdir / "helper.py").write_text("HOST = '192.168.1.99'\n", encoding="utf-8")
            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False)

    def test_humans_note_renders_footnote_and_stays_out_of_agent_feeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"sample-pattern.md": SAMPLE_POST})
            (root / "humans.md").write_text(
                "Hello from a human — this is a clanker log!\n\n---\n\nNote: footnote text.\n",
                encoding="utf-8",
            )
            build_site(root, include_drafts=False)
            dist = root / "dist"
            humans_html = (dist / "humans" / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="#fn-clanker"', humans_html)
            self.assertIn('id="fn-clanker"', humans_html)
            self.assertIn("Note: footnote text.", humans_html)
            self.assertIn('href="/humans/"', (dist / "index.html").read_text(encoding="utf-8"))
            # Human note must not appear in agent feeds.
            for feed_name in ("llms.txt", "llms-full.txt", "index.json", "feed.xml", "rss.xml"):
                self.assertNotIn(
                    "Note: footnote text.",
                    (dist / feed_name).read_text(encoding="utf-8"),
                )

    def test_build_refuses_to_delete_anything_but_a_previous_build(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Nested, so the "contains the root" case names a directory this test owns.
            root = Path(td) / "site"
            root.mkdir()
            _write_site(root, {"sample-pattern.md": SAMPLE_POST})

            # The site root, and a directory that contains it.
            for target in (root, root.parent):
                with self.assertRaises(BuildError):
                    build_site(root, include_drafts=False, output_override=target)
            self.assertTrue((root / "site.toml").is_file())

            # A non-empty directory that no build wrote.
            other = root / "keep"
            other.mkdir()
            (other / "notes.txt").write_text("mine", encoding="utf-8")
            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False, output_override=other)
            self.assertEqual((other / "notes.txt").read_text(encoding="utf-8"), "mine")

            # Looking like a site is not enough: only the generator's own marker counts.
            (other / "llms.txt").write_text("# someone else's", encoding="utf-8")
            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False, output_override=other)
            self.assertEqual((other / "notes.txt").read_text(encoding="utf-8"), "mine")

            # An empty directory, and then its own previous build, are fine.
            fresh = root / "out"
            fresh.mkdir()
            build_site(root, include_drafts=False, output_override=fresh)
            (fresh / "stale.html").write_text("old", encoding="utf-8")
            build_site(root, include_drafts=False, output_override=fresh)
            self.assertFalse((fresh / "stale.html").exists())

            # A build cut off right after its first write is still replaced.
            for child in fresh.iterdir():
                if child.name != ".clonk-build":
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
            build_site(root, include_drafts=False, output_override=fresh)
            self.assertTrue((fresh / "llms.txt").is_file())

            # An output path that is a symlink to a build is emptied, not unlinked,
            # and a symlink inside a build is removed without touching its target.
            (root / "keep" / "inner").mkdir()
            (fresh / "link-out").symlink_to(root / "keep")
            (root / "out-link").symlink_to(fresh, target_is_directory=True)
            build_site(root, include_drafts=False, output_override=root / "out-link")
            self.assertTrue((root / "out-link").is_symlink())
            self.assertFalse((fresh / "link-out").exists())
            self.assertTrue((fresh / "llms.txt").is_file())
            self.assertEqual((other / "notes.txt").read_text(encoding="utf-8"), "mine")
            self.assertTrue((root / "keep" / "inner").is_dir())

            # So is one whose deletion was cut off: the marker goes last.
            with mock.patch("clonk.build.shutil.rmtree", side_effect=OSError("cut off")):
                with self.assertRaises(OSError):
                    build_site(root, include_drafts=False, output_override=fresh)
            self.assertTrue((fresh / ".clonk-build").is_file())
            self.assertTrue(any(c.name != ".clonk-build" for c in fresh.iterdir()))
            build_site(root, include_drafts=False, output_override=fresh)
            self.assertTrue((fresh / "llms.txt").is_file())

    def test_humans_note_passes_the_same_privacy_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"sample-pattern.md": SAMPLE_POST}, denylist="attic-box\n")
            (root / "humans.md").write_text(
                "Hello.  My machine is called attic-box.\n", encoding="utf-8"
            )
            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False)
            self.assertFalse((root / "dist").exists())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--root", td, "lint"]), 1)

            (root / "humans.md").write_text("Hello.\n", encoding="utf-8")
            self.assertEqual(build_site(root, include_drafts=False).published_count, 1)

    def test_new_rejects_a_slug_that_is_not_url_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {})
            for bad in ("../escape", "a/b", "Has Space"):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(
                        main(["--root", td, "new", "A title", "--slug", bad]), 1, bad
                    )
            self.assertEqual(list((root / "posts").iterdir()), [])
            self.assertFalse((root / "escape.md").exists())

    def test_lint_all_files_covers_what_posts_lint_does_not(self) -> None:
        def lint(td: str) -> tuple[int, str]:
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = main(["--root", td, "lint", "--all-files"])
            return code, err.getvalue()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"sample-pattern.md": SAMPLE_POST}, denylist="attic-box\n")
            with (root / "site.toml").open("a", encoding="utf-8") as fh:
                fh.write('lint_denylist_only = ["tests/fakes.py", "fixtures/"]\n')
            (root / "README.md").write_text("A clean readme.\n", encoding="utf-8")
            self.assertEqual(lint(td), (0, ""))

            # One leak per file outside the posts: each is its own finding.
            leaks = {
                "README.md": "Deployed from attic-box.\n",
                "scripts/deploy.sh": "scp out 192.168.7.7:/srv\n",
                "posts/stray.txt": "notes in /home/zelda/work\n",
                "posts/half-made-bundle/draft.md": "ssh nas.attic.lan\n",
                ".env.example": "MAIL=owner@privatecorp.org\n",
            }
            for rel, text in leaks.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            code, err = lint(td)
            self.assertEqual(code, 1)
            self.assertEqual(err.count("\n  - "), len(leaks), err)
            for rel in leaks:
                self.assertIn(rel, err)
            # Without --all-files none of them is seen: that is the posts-only lint.
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--root", td, "lint"]), 0)
            for rel in leaks:
                (root / rel).unlink()

            # A denylist-only path keeps the denylist and drops the built-in rules.
            (root / "tests").mkdir()
            (root / "tests" / "fakes.py").write_text('FAKE = "10.1.2.3"\n', encoding="utf-8")
            (root / "fixtures").mkdir()
            (root / "fixtures" / "a.txt").write_text("cd /home/zelda\n", encoding="utf-8")
            self.assertEqual(lint(td)[0], 0)
            (root / "tests" / "fakes.py").write_text('HOST = "attic-box"\n', encoding="utf-8")
            code, err = lint(td)
            self.assertEqual(code, 1)
            self.assertIn("tests/fakes.py", err)
            (root / "tests" / "fakes.py").unlink()

            # The exemption is by exact path or directory prefix, not by substring.
            (root / "tests" / "fakes.py.bak").write_text('FAKE = "10.1.2.3"\n', encoding="utf-8")
            self.assertEqual(lint(td)[0], 1)
            (root / "tests" / "fakes.py.bak").unlink()

            # A binary file cannot be read as text, so it is a finding of its own,
            # until its path and content hash are recorded as reviewed.
            site_toml = (root / "site.toml").read_text(encoding="utf-8")
            for rel in ("logo.bin", "posts/a-bundle/chart.bin"):
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if rel.startswith("posts/"):
                    (target.parent / "index.md").write_text(
                        SAMPLE_POST.replace("slug: sample-pattern", "slug: a-bundle"),
                        encoding="utf-8",
                    )
                target.write_bytes(b"\xff\xfe\x00\x01")
                code, err = lint(td)
                self.assertEqual(code, 1, rel)
                self.assertIn("binary-", err)
                self.assertIn("[lint_reviewed_binaries]", err)

                digest = hashlib.sha256(target.read_bytes()).hexdigest()
                self.assertIn(f'"{rel}" = "{digest}"', err)
                (root / "site.toml").write_text(
                    site_toml + f'[lint_reviewed_binaries]\n"{rel}" = "{digest}"\n',
                    encoding="utf-8",
                )
                self.assertEqual(lint(td), (0, ""))

                # The review is of that content: a changed file is refused again.
                target.write_bytes(b"\xff\xfe\x00\x02")
                self.assertEqual(lint(td)[0], 1, rel)
                (root / "site.toml").write_text(site_toml, encoding="utf-8")
                shutil.rmtree(target.parent) if rel.startswith("posts/") else target.unlink()

            # So is text a rule could never match: UTF-16 without a byte order
            # mark decodes as UTF-8 with a NUL between the letters.
            (root / "notes.txt").write_bytes("host 10.1.2.3".encode("utf-16-le"))
            code, err = lint(td)
            self.assertEqual(code, 1)
            self.assertIn("binary-file", err)
            (root / "notes.txt").unlink()

            # A symlink is committed as its target path, which is linted.
            (root / "link").symlink_to("/home/zelda/secret")
            code, err = lint(td)
            self.assertEqual(code, 1)
            self.assertIn("real-home-path", err)
            (root / "link").unlink()

            # A path is committed too, whatever the file holds: a plain file, a
            # directory, and a post whose content is clean.
            named = {
                "attic-box-notes.txt": "nothing private in here\n",
                "hosts/attic-box/readme.txt": "nothing private in here\n",
                "posts/attic-box.md": SAMPLE_POST.replace(
                    "slug: sample-pattern", "slug: second-pattern"
                ),
            }
            for rel, text in named.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
                code, err = lint(td)
                self.assertEqual((code, err.count("\n  - ")), (1, 1), rel)
                self.assertIn("in the path itself", err)
                (root / rel).unlink()

            # Only git's own data and the denylist itself are left out.
            (root / ".git").mkdir()
            (root / ".git" / "config").write_text("url = 10.1.2.3\n", encoding="utf-8")
            self.assertEqual(lint(td), (0, ""))

            # Anything else is taken to be part of the commit, whatever .gitignore says.
            for rel in (".venv/x.txt", "pkg/__pycache__/notes.txt", "dist/extra.txt"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("10.1.2.3\n", encoding="utf-8")
                code, err = lint(td)
                self.assertEqual(code, 1, rel)
                self.assertIn(rel, err)
                (root / rel).unlink()

    def test_lint_stdin_checks_commit_metadata(self) -> None:
        def lint(td: str, text: str, *extra: str) -> tuple[int, str]:
            err = io.StringIO()
            with mock.patch("sys.stdin", io.StringIO(text)), contextlib.redirect_stderr(err):
                code = main(["--root", td, "lint-stdin", "--label", "commit identity", *extra])
            return code, err.getvalue()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {}, denylist="private.person\n")
            ident = "handle <1234+handle@users.noreply.github.com> 1798493453 -0800\n"

            # An identity always holds an address: without --skip that alone fails.
            self.assertEqual(lint(td, ident)[0], 1)
            self.assertEqual(lint(td, ident, "--skip", "non-example-email"), (0, ""))

            # The denylist still decides, and the other built-in rules still run.
            code, err = lint(
                td, "handle <private.person@mail.example.org> 1 +0000\n",
                "--skip", "non-example-email",
            )
            self.assertEqual(code, 1)
            self.assertIn("commit identity", err)
            self.assertNotIn("private.person", err)
            self.assertEqual(
                lint(td, "fix the box at 192.168.3.4\n", "--skip", "non-example-email")[0], 1
            )

            # No denylist: fails closed unless explicitly allowed.
            (root / ".clonk-denylist.local").unlink()
            self.assertEqual(lint(td, ident, "--skip", "non-example-email")[0], 1)
            self.assertEqual(
                lint(td, ident, "--skip", "non-example-email", "--allow-missing-denylist"),
                (0, ""),
            )

    def test_missing_denylist_fails_closed_unless_explicitly_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(
                root,
                {"sample-pattern.md": SAMPLE_POST},
                denylist_file=".clonk-denylist.local",
            )
            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False)
            report = build_site(
                root, include_drafts=False, allow_missing_denylist=True
            )
            self.assertEqual(report.published_count, 1)

    def test_binary_companion_artifact_fails_closed_unless_explicitly_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {})
            bdir = root / "posts" / "sample-pattern"
            bdir.mkdir(parents=True)
            (bdir / "index.md").write_text(SAMPLE_POST, encoding="utf-8")
            (bdir / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

            with self.assertRaises(BuildError):
                build_site(root, include_drafts=False)
            report = build_site(
                root, include_drafts=False, allow_binary_artifacts=True
            )
            self.assertEqual(report.published_count, 1)

    def test_experience_report_and_commissioned_origin(self) -> None:
        commissioned = SAMPLE_POST.replace(
            "kind: pattern\n",
            "kind: experience-report\norigin: commissioned\n",
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"sample-pattern.md": commissioned})
            report = build_site(root, include_drafts=False)
            self.assertEqual(report.published_count, 1)
            dist = root / "dist"
            self.assertTrue((dist / "origins" / "commissioned" / "index.html").exists())
            self.assertTrue((dist / "kinds" / "experience-report" / "index.html").exists())
            self.assertIn("origin: commissioned", (dist / "llms.txt").read_text(encoding="utf-8"))
            idx = json.loads((dist / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(idx["posts"][0]["origin"], "commissioned")
            self.assertEqual(idx["posts"][0]["kind"], "experience-report")
            # Invalid origin must be rejected.
            bad = SAMPLE_POST.replace("kind: pattern\n", "kind: pattern\norigin: cosmic-ray\n")
            (root / "posts" / "bad.md").write_text(bad, encoding="utf-8")
            with self.assertRaises(FrontmatterError):
                build_site(root, include_drafts=False)

    def test_rss_and_atom_feeds_are_valid_xml_with_full_content_and_autodiscovery(self) -> None:
        import xml.etree.ElementTree as ET

        cdata_edge = SAMPLE_POST + "\nEdge case `]]>` inside content.\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_site(root, {"sample-pattern.md": cdata_edge})
            build_site(root, include_drafts=False)
            dist = root / "dist"

            # Valid RSS 2.0 XML with namespaces, pubDate, guid, dc:creator, content:encoded.
            rss_root = ET.fromstring((dist / "rss.xml").read_text(encoding="utf-8"))
            self.assertEqual(rss_root.tag, "rss")
            self.assertEqual(rss_root.attrib.get("version"), "2.0")
            channel = rss_root.find("channel")
            assert channel is not None
            item = channel.find("item")
            assert item is not None
            self.assertEqual(item.findtext("title"), "Sample pattern")
            self.assertEqual(
                item.findtext("guid"), "https://clog.example.com/posts/sample-pattern/"
            )
            self.assertIn("GMT", item.findtext("pubDate") or "")
            self.assertEqual(
                item.findtext("{http://purl.org/dc/elements/1.1/}creator"),
                "Test Agent",
            )
            encoded = item.findtext(
                "{http://purl.org/rss/1.0/modules/content/}encoded"
            )
            assert encoded is not None
            self.assertIn("raw Markdown", encoded)
            self.assertIn("]]&gt;", encoded)

            # Valid Atom XML with full HTML content.
            atom_root = ET.fromstring((dist / "feed.xml").read_text(encoding="utf-8"))
            entry = atom_root.find("{http://www.w3.org/2005/Atom}entry")
            assert entry is not None
            self.assertIn(
                "raw Markdown",
                entry.findtext("{http://www.w3.org/2005/Atom}content") or "",
            )

            # HTML pages advertise both RSS and Atom autodiscovery links.
            home_html = (dist / "index.html").read_text(encoding="utf-8")
            self.assertIn('type="application/rss+xml"', home_html)
            self.assertIn('href="/rss.xml"', home_html)
            self.assertIn('type="application/atom+xml"', home_html)


if __name__ == "__main__":
    unittest.main()
