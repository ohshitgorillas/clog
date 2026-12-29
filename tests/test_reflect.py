"""Tests for the daily reflection sweep.  No test starts a real process."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from reflect import ReflectError
from reflect.config import CONFIG_FILE, load_config, parse_github_url
from reflect.sessions import collect
from reflect.state import load_positions, run_lock, save_positions

NOW = time.time()
HOUR = 3600
DAY = 24 * HOUR
OWNER = "example-owner"


class FakeRunner:
    """Stands in for git and gh, and records every command."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.origins: dict[str, str] = {}
        self.visibility: dict[str, str] = {}

    def __call__(
        self, args: list[str], *, stdin: str = "", cwd: Path | None = None, timeout: int = 30
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(args)
        if args[0] == "git" and args[3:] == ["remote", "get-url", "origin"]:
            url = self.origins.get(args[2])
            return self._done(args, url + "\n" if url else None)
        if args[:3] == ["gh", "repo", "view"]:
            answer = self.visibility.get(args[3])
            return self._done(args, json.dumps({"visibility": answer}) if answer else None)
        raise AssertionError(f"unexpected command: {args}")

    @staticmethod
    def _done(args: list[str], stdout: str | None) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0 if stdout is not None else 1, stdout or "", "")


def user(content: object, **extra: object) -> dict:
    return {"type": "user", "message": {"role": "user", "content": content}, **extra}


def assistant(*blocks: dict, **extra: object) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}, **extra}


def text(value: str) -> dict:
    return {"type": "text", "text": value}


class ReflectCase(unittest.TestCase):
    """A clog, a transcripts folder and one public repository, all temporary."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "clog"
        self.transcripts = self.base / "transcripts"
        self.state_dir = self.base / "state"
        self.deliver_dir = self.base / "deliver"
        (self.root / "posts").mkdir(parents=True)
        self.transcripts.mkdir()
        (self.root / "site.toml").write_text(
            f'source_repo = "https://github.com/{OWNER}/clog"\n', encoding="utf-8"
        )
        self.configure()
        self.runner = FakeRunner()
        self.widget = self.add_repo("widget", "PUBLIC")

    def configure(self, **settings: object) -> None:
        values = {
            "transcripts_dir": str(self.transcripts),
            "state_dir": str(self.state_dir),
            "deliver_dir": str(self.deliver_dir),
            **settings,
        }
        (self.root / CONFIG_FILE).write_text(
            "".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items()),
            encoding="utf-8",
        )

    def add_repo(self, name: str, visibility: str | None, url: str | None = None) -> str:
        folder = self.base / "work" / name
        folder.mkdir(parents=True)
        self.runner.origins[str(folder)] = url or f"https://github.com/{OWNER}/{name}.git"
        if visibility:
            self.runner.visibility[f"{OWNER}/{name}"] = visibility
        return str(folder)

    def write(
        self, session: str, folder: str, records: list[dict], *, age: float = 2 * HOUR
    ) -> Path:
        path = self.transcripts / "project" / f"{session}.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            "".join(json.dumps({"cwd": folder, **record}) + "\n" for record in records),
            encoding="utf-8",
        )
        os.utime(path, (NOW - age, NOW - age))
        return path

    def collect(self, positions: dict[str, int] | None = None, **options: bool):
        return collect(load_config(self.root), positions, self.runner, now=NOW, **options)


class ConfigTests(ReflectCase):
    def test_defaults_come_from_site_toml(self) -> None:
        (self.root / CONFIG_FILE).unlink()
        config = load_config(self.root)
        self.assertEqual(config.owners, {OWNER})
        self.assertIsNone(config.deliver_dir)
        self.assertEqual(config.quiet_minutes, 60)

    def test_rejects_unknown_keys_and_wrong_types(self) -> None:
        for settings in (
            {"modle": "opus"},
            {"quiet_minutes": "60"},
            {"quiet_minutes": True},
            {"quiet_minutes": 0},
            {"owners": [1]},
            {"deliver_dir": "drafts"},
            {"max_session_bytes": 300000},
        ):
            with self.subTest(settings=settings):
                self.configure(**settings)
                with self.assertRaises(ReflectError):
                    load_config(self.root)

    def test_example_file_is_valid(self) -> None:
        example = Path(__file__).resolve().parent.parent / ".clog-reflect.example.toml"
        (self.root / CONFIG_FILE).write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(load_config(self.root).owners, {"example-owner"})

    def test_github_urls(self) -> None:
        ssh = "git" + "@github.com"
        for url in (
            "https://github.com/a/b",
            "https://github.com/a/b.git\n",
            f"{ssh}:a/b.git",
            f"ssh://{ssh}/a/b.git",
        ):
            self.assertEqual(parse_github_url(url), ("a", "b"), url)
        for url in (
            "https://gitlab.com/a/b",
            "https://github.com.example.com/a/b",
            "https://example.com/github.com/a/b",
            "https://github.com/-a/b",
            "https://github.com/a/b/c",
            "/srv/github.com/a/b",
        ):
            self.assertIsNone(parse_github_url(url), url)


class EligibilityTests(ReflectCase):
    def test_public_repository_is_read(self) -> None:
        self.write("s1", self.widget, [user("hello")])
        (session,) = self.collect().taken
        self.assertEqual(session.repo, f"{OWNER}/widget")
        self.assertEqual([item.text for item in session.items], ["hello"])

    def test_everything_else_yields_no_items(self) -> None:
        cases = {
            "private": self.add_repo("secret", "PRIVATE"),
            "lookup-failed": self.add_repo("unknown", None),
            "not-github": self.add_repo("elsewhere", "PUBLIC", f"https://gitlab.com/{OWNER}/elsewhere"),
            "other-owner": self.add_repo("theirs", "PUBLIC", "https://github.com/someone/theirs"),
            "missing-folder": str(self.base / "work" / "gone"),
            "relative-folder": "widget",
            "own-repository": self.add_repo("clog", "PUBLIC"),
        }
        for name, folder in cases.items():
            self.write(name, folder, [user("private words")])
        sweep = self.collect()
        self.assertEqual(sweep.taken + sweep.waiting, ())
        self.assertEqual(sweep.positions, {})

    def test_missing_gh_counts_as_not_public(self) -> None:
        self.write("s1", self.widget, [user("hello")])

        def no_gh(args: list[str], **options: object) -> subprocess.CompletedProcess[str]:
            if args[0] == "gh":
                raise FileNotFoundError("gh")
            return self.runner(args)

        sweep = collect(load_config(self.root), None, no_gh, now=NOW)
        self.assertEqual(sweep.taken, ())

    def test_own_repository_on_request(self) -> None:
        self.write("s1", self.add_repo("clog", "PUBLIC"), [user("hello")])
        self.assertEqual(len(self.collect(include_clog=True).taken), 1)

    def test_owner_matches_in_any_case(self) -> None:
        self.configure(owners=[OWNER.upper()])
        self.write("s1", self.widget, [user("hello")])
        self.assertEqual(len(self.collect().taken), 1)

    def test_most_common_folder_decides(self) -> None:
        private = self.add_repo("secret", "PRIVATE")
        self.write("s1", private, [user("a"), user("b"), user("c", cwd=self.widget)])
        self.assertEqual(self.collect().taken, ())

    def test_one_visibility_lookup_per_repository(self) -> None:
        for name in ("s1", "s2", "s3"):
            self.write(name, self.widget, [user("hello")])
        self.collect()
        self.assertEqual(sum(args[0] == "gh" for args in self.runner.commands), 1)

    def test_quiet_window(self) -> None:
        self.write("s1", self.widget, [user("hello")], age=10 * 60)
        self.assertEqual(self.collect().taken, ())

    def test_nested_transcripts_are_ignored(self) -> None:
        path = self.write("s1", self.widget, [user("hello")])
        nested = path.parent / "s1" / "subagents"
        nested.mkdir(parents=True)
        path.rename(nested / "agent.jsonl")
        self.assertEqual(self.collect().taken, ())


class ExcerptTests(ReflectCase):
    def items(self, records: list[dict]) -> list[tuple[str, str]]:
        self.write("s1", self.widget, records)
        return [(item.role, item.text) for s in self.collect().taken for item in s.items]

    def test_roles_and_exclusions(self) -> None:
        def result(value: object, **extra: object) -> dict:
            return user([{"type": "tool_result", "content": value, **extra}])

        found = self.items(
            [
                user("typed text"),
                user([text("typed block")]),
                assistant(
                    {"type": "thinking", "thinking": "HIDDEN thinking"},
                    text("an answer"),
                    {"type": "tool_use", "name": "Bash", "input": {"command": "HIDDEN call"}},
                ),
                result("HIDDEN success"),
                result("HIDDEN success", is_error=False),
                result("error text", is_error=True),
                result([text("error block")], is_error=True),
                user("HIDDEN sidechain", isSidechain=True),
                assistant(text("HIDDEN sidechain"), isSidechain=True),
                user("HIDDEN meta", isMeta=True),
                user("<command-name>HIDDEN</command-name>"),
                user("<local-command-stdout>HIDDEN</local-command-stdout>"),
                user([text("<system-reminder>HIDDEN</system-reminder>")]),
                user("<task-notification>HIDDEN</task-notification>"),
                {"type": "system", "message": {"role": "user", "content": "HIDDEN system"}},
                {"type": "attachment", "content": "HIDDEN attachment"},
            ]
        )
        self.assertEqual(
            found,
            [
                ("user", "typed text"),
                ("user", "typed block"),
                ("assistant", "an answer"),
                ("tool_error", "error text"),
                ("tool_error", "error block"),
            ],
        )

    def test_unusable_lines_are_skipped(self) -> None:
        path = self.write("s1", self.widget, [user("before"), user(None), user([None, 3])])
        with path.open("a", encoding="utf-8") as handle:
            handle.write("not json\n[]\n" + "[" * 100000 + "\n")
            handle.write(json.dumps(user("a lone \ud800 surrogate")) + "\n")
            handle.write(json.dumps(user("still being written")))
        os.utime(path, (NOW - 2 * HOUR, NOW - 2 * HOUR))
        sweep = self.collect()
        self.assertEqual(
            [item.text for item in sweep.taken[0].items], ["before", "a lone ? surrogate"]
        )
        self.assertEqual(sweep.positions[str(path)], 7)

    def test_consumed_lines_are_not_returned_again(self) -> None:
        first = [user("one"), user("two")]
        self.write("s1", self.widget, first)
        positions = self.collect().positions
        self.assertEqual(self.collect(positions).taken, ())
        self.write("s1", self.widget, [*first, user("three")])
        (session,) = self.collect(positions).taken
        self.assertEqual([(i.seq, i.text) for i in session.items], [(0, "three")])

    def test_first_run_marks_old_transcripts_consumed(self) -> None:
        old = self.write("old", self.widget, [user("old"), user("older")], age=8 * DAY)
        self.write("new", self.widget, [user("new")], age=6 * DAY)
        sweep = self.collect()
        self.assertEqual([s.session_id for s in sweep.taken], ["new"])
        self.assertEqual(sweep.positions[str(old)], 2)
        # Only the first run: later, an old transcript without a position is new.
        self.assertEqual(len(self.collect({}).taken), 2)

    def test_caps(self) -> None:
        self.configure(max_item_chars=100, max_session_bytes=1000, max_run_bytes=2200)
        records = [user(f"{number:03d} " + "x" * 500) for number in range(30)]
        for name, age in (("newest", 2), ("oldest", 4), ("middle", 3)):
            self.write(name, self.widget, records, age=age * HOUR)
        sweep = self.collect()
        self.assertEqual([s.session_id for s in sweep.taken], ["oldest", "middle"])
        self.assertEqual([s.session_id for s in sweep.waiting], ["newest"])
        self.assertNotIn(str(sweep.waiting[0].path), sweep.positions)
        for session in sweep.taken:
            self.assertLessEqual(session.size, 1000)
            self.assertTrue(all(len(item.text) == 100 for item in session.items))
            self.assertEqual(session.items[-1].seq, 29)
            self.assertGreater(session.items[0].seq, 0)
        (waiting,) = self.collect(sweep.positions).taken
        self.assertEqual(waiting.session_id, "newest")


class StateTests(ReflectCase):
    def test_round_trip_and_first_run(self) -> None:
        self.assertIsNone(load_positions(self.state_dir))
        self.state_dir.mkdir()
        save_positions(self.state_dir, {"a": 3})
        self.assertEqual(load_positions(self.state_dir), {"a": 3})
        self.assertEqual([p.name for p in self.state_dir.iterdir()], ["state.json"])

    def test_damaged_state_is_an_error(self) -> None:
        self.state_dir.mkdir()
        for content in ("{", "[]", '{"a": "3"}'):
            (self.state_dir / "state.json").write_text(content, encoding="utf-8")
            with self.assertRaises(ReflectError):
                load_positions(self.state_dir)

    def test_second_run_is_refused_while_one_is_going(self) -> None:
        with run_lock(self.state_dir):
            with self.assertRaisesRegex(ReflectError, "another reflection run"):
                with run_lock(self.state_dir):
                    self.fail("the lock was taken twice")
        with run_lock(self.state_dir):
            pass


if __name__ == "__main__":
    unittest.main()
