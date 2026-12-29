"""Put a reviewed entry on the site: commit it in the sweep's own clone and push.

Note [A clone of its own]
~~~~~~~~~~~~~~~~~~~~~~~~~
The checkout the sweep runs from is shared with other sessions, which may have
it on any branch with work in progress.  So nothing is ever committed there.
The clone in the state folder is made to match origin/main before every use,
and nothing in it is worth keeping.  The repository's hooks stay on in it: they
lint and test each commit once more, and a refusal keeps the entry a draft.
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

from clonk.frontmatter import SLUG_RE, parse_post

from . import ReflectError, Runner
from .config import Config
from .draft import one_line
from .gate import load_posts, taken_slugs

MARKER = "clog-reflect-clone"
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0"}
NETWORK_SECONDS = 300
COMMIT_SECONDS = 300  # The hooks run the whole test suite.
MAX_REASON_CHARS = 300
PUSH_ATTEMPTS = 2


class PublishClone:
    def __init__(self, config: Config, runner: Runner) -> None:
        self._config = config
        self._runner = runner
        self.path = config.state_dir / "publish-clone"
        self._posts = config.posts_dir.relative_to(config.root)

    def _run(self, args: list[str], timeout: int) -> str:
        """Run a git command that must succeed, and return its output."""
        step = args[3] if args[1] == "-C" else args[1]
        try:
            result = self._runner(args, timeout=timeout, env=GIT_ENV)
        except subprocess.TimeoutExpired as exc:
            raise ReflectError(f"git {step} timed out after {timeout} s") from exc
        except OSError as exc:
            raise ReflectError(f"cannot start git: {exc.strerror}") from exc
        if result.returncode != 0:
            said = one_line(result.stderr or result.stdout)[:MAX_REASON_CHARS]
            raise ReflectError(f"git {step} failed: {said}")
        return result.stdout

    def _git(self, *args: str, timeout: int = 60) -> str:
        return self._run(["git", "-C", str(self.path), *args], timeout)

    def _create(self, url: str) -> None:
        try:
            self._run(["git", "clone", url, str(self.path)], NETWORK_SECONDS)
            (self.path / ".git" / MARKER).write_text("made by reflect\n", encoding="utf-8")
        except BaseException:
            # Nothing was at this path a moment ago, so what is there now is ours.
            shutil.rmtree(self.path, ignore_errors=True)
            raise

    def _configure(self, url: str) -> None:
        settings = {
            "remote.origin.url": url,
            "credential.https://github.com.helper": "!gh auth git-credential",
            "core.hooksPath": ".githooks",
        }
        for key in ("user.name", "user.email"):
            # The identity of the checkout, which its owner chose for this repository.
            value = self._run(["git", "-C", str(self._config.root), "config", key], 60).strip()
            if not value:
                raise ReflectError(f"git {key} is not set in the checkout")
            settings[key] = value
        for key, value in settings.items():
            self._git("config", key, value)

    def prepare(self) -> Path:
        """Make the clone hold exactly origin/main; return its posts folder."""
        url = f"https://github.com/{self._config.clog_repo}.git"
        if not self.path.exists() and not self.path.is_symlink():
            self._create(url)
        if not (self.path / ".git" / MARKER).is_file():
            raise ReflectError(f"{self.path} is not a clone the sweep made; move it away")
        # The run lock is held, so a lock file is left from a git that was killed.
        for lock in ("index.lock", "HEAD.lock", "refs/heads/main.lock"):
            (self.path / ".git" / lock).unlink(missing_ok=True)
        self._configure(url)
        self._git("fetch", "origin", timeout=NETWORK_SECONDS)
        # The reset comes first: a commit the hooks refused leaves its entry in the
        # index, where checkout and clean would let it be, and the next commit take it.
        self._git("reset", "--hard", "origin/main")
        self._git("checkout", "-B", "main", "origin/main")
        self._git("clean", "-fd")
        return self.path / self._posts

    def _equip_hooks(self) -> None:
        """Give the hooks what a clone lacks: the local denylist and the checkout's Python."""
        denylist = self._config.denylist_path
        if denylist is not None:
            shutil.copyfile(denylist, self.path / denylist.relative_to(self._config.root))
        venv, link = self._config.root / ".venv", self.path / ".venv"
        if link.is_symlink():
            link.unlink()
        if venv.exists() and not link.exists():
            link.symlink_to(venv)

    def publish(self, slug: str, reviewed: str, credit: str) -> None:
        """Commit and push the reviewed text as an entry that is no longer a draft."""
        entry = live_text(slug, reviewed)
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            path = self.prepare() / f"{slug}.md"
            if path.is_file() and path.read_text(encoding="utf-8") == entry:
                return  # An earlier push got through although it seemed to fail.
            if slug in taken_slugs(load_posts(path.parent)):
                raise ReflectError("another entry with this slug is already published")
            self._equip_hooks()
            path.write_text(entry, encoding="utf-8")
            if parse_post(path).draft:
                raise ReflectError("the entry is still a draft")
            name = (self._posts / path.name).as_posix()
            self._git("add", "--", name)
            self._git("commit", "-m", f"post: publish {slug}", "-m", credit, timeout=COMMIT_SECONDS)
            try:
                self._git("push", "origin", "main", timeout=NETWORK_SECONDS)
                return
            except ReflectError as exc:
                # Most likely another machine pushed first: build on its commit, once.
                if attempt == PUSH_ATTEMPTS or isinstance(exc.__cause__, subprocess.TimeoutExpired):
                    raise


def live_text(slug: str, draft: str) -> str:
    """Return a draft's text as it goes live; raise when it never could."""
    # fullmatch(): `$` in the pattern lets a final newline through.
    if not SLUG_RE.fullmatch(slug):
        raise ReflectError("the entry's slug cannot be a file name")
    frontmatter, end, body = draft.partition("\n---")
    frontmatter, changed = re.subn(
        r"^draft:[ \t]*true[ \t]*$", "draft: false", frontmatter, flags=re.M | re.I
    )
    if changed != 1:
        raise ReflectError("the entry has no `draft: true` line to change")
    return frontmatter + end + body


def try_publish(clone: PublishClone, slug: str, reviewed: str, credit: str) -> str | None:
    """Publish an entry that passed; return why not when it could not be done."""
    try:
        clone.publish(slug, reviewed, credit)
    except (ReflectError, OSError, ValueError) as exc:
        return one_line(str(exc))[:MAX_REASON_CHARS] or type(exc).__name__
    return None
