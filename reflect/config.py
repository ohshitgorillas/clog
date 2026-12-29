"""Settings: `site.toml` for the clog itself, an untracked file for this machine."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
from typing import Any
from urllib.parse import urlsplit

from . import ReflectError

CONFIG_FILE = ".clog-reflect.local.toml"

DEFAULTS: dict[str, Any] = {
    "transcripts_dir": "~/.claude/projects",
    "state_dir": "~/.local/state/clog-reflect",
    "deliver_dir": "",
    "publish": False,
    "claude_bin": "claude",
    "model": "opus",
    "owners": [],
    "quiet_minutes": 60,
    "first_run_days": 7,
    "max_item_chars": 2000,
    "max_session_bytes": 60000,
    "max_run_bytes": 240000,
}

GITHUB_URL_RE = re.compile(
    r"(?:https://(?:[^/@\s]+@)?github\.com/|git@github\.com:|ssh://git@github\.com(?::22)?/)"
    r"(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<name>[A-Za-z0-9._-]+?)(?:\.git)?/?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Config:
    root: Path
    posts_dir: Path
    denylist_path: Path | None
    clog_repo: str
    site_host: str
    transcripts_dir: Path
    state_dir: Path
    deliver_dir: Path | None
    publish: bool
    claude_bin: str
    model: str
    owners: frozenset[str]
    quiet_minutes: int
    first_run_days: int
    max_item_chars: int
    max_session_bytes: int
    max_run_bytes: int

    @property
    def drafts_dir(self) -> Path:
        """Drafts stay out of the checkout, which other sessions are working in."""
        return self.state_dir / "drafts"


def parse_github_url(url: str) -> tuple[str, str] | None:
    """Return (owner, name) for a GitHub remote, or None for anything else."""
    match = GITHUB_URL_RE.fullmatch(url.strip())
    return (match["owner"], match["name"]) if match else None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReflectError(f"{path.name}: {exc}") from exc


def _absolute(key: str, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ReflectError(f"{CONFIG_FILE}: {key!r} must be an absolute path or start with ~")
    return path


def load_config(root: Path) -> Config:
    site = _read_toml(root / "site.toml")
    local = _read_toml(root / CONFIG_FILE) if (root / CONFIG_FILE).exists() else {}

    unknown = sorted(set(local) - set(DEFAULTS))
    if unknown:
        raise ReflectError(f"{CONFIG_FILE}: unknown keys: {', '.join(unknown)}")
    for key, value in local.items():
        # type() and not isinstance(): a TOML boolean is an int in Python.
        if type(value) is not type(DEFAULTS[key]):
            raise ReflectError(
                f"{CONFIG_FILE}: {key!r} must be of type {type(DEFAULTS[key]).__name__}"
            )
        if type(value) is int and value <= 0:
            raise ReflectError(f"{CONFIG_FILE}: {key!r} must be greater than 0")
        if isinstance(value, str) and not value and key != "deliver_dir":
            raise ReflectError(f"{CONFIG_FILE}: {key!r} must not be empty")
    raw = {**DEFAULTS, **local}

    if not all(isinstance(owner, str) and owner for owner in raw["owners"]):
        raise ReflectError(f"{CONFIG_FILE}: 'owners' must be a list of non-empty strings")
    clog = parse_github_url(site.get("source_repo", ""))
    if clog is None:
        raise ReflectError("site.toml: 'source_repo' must be a GitHub URL")
    host = urlsplit(site.get("base_url", "")).hostname
    if not host:
        raise ReflectError("site.toml: 'base_url' must be a URL")
    if raw["max_session_bytes"] > raw["max_run_bytes"]:
        # Such a session would fit no run and hold up every one behind it.
        raise ReflectError(f"{CONFIG_FILE}: 'max_session_bytes' must not exceed 'max_run_bytes'")

    denylist = site.get("denylist_file", ".clonk-denylist.local")
    return Config(
        root=root,
        posts_dir=root / site.get("posts_dir", "posts"),
        denylist_path=root / denylist if denylist else None,
        clog_repo="/".join(clog).lower(),
        site_host=host,
        transcripts_dir=_absolute("transcripts_dir", raw["transcripts_dir"]),
        state_dir=_absolute("state_dir", raw["state_dir"]),
        deliver_dir=_absolute("deliver_dir", raw["deliver_dir"]) if raw["deliver_dir"] else None,
        publish=raw["publish"],
        claude_bin=str(Path(raw["claude_bin"]).expanduser()),
        model=raw["model"],
        owners=frozenset(owner.lower() for owner in raw["owners"] or [clog[0]]),
        quiet_minutes=raw["quiet_minutes"],
        first_run_days=raw["first_run_days"],
        max_item_chars=raw["max_item_chars"],
        max_session_bytes=raw["max_session_bytes"],
        max_run_bytes=raw["max_run_bytes"],
    )
