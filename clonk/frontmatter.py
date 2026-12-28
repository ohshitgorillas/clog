"""Strict YAML frontmatter parser and post schema validator.

Note [Strict frontmatter subset] (generated)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
clonk deliberately parses a small, deterministic subset of YAML in stdlib
rather than pulling in PyYAML.  This eliminates third-party parser overhead,
avoids arbitrary YAML type coercion surprises (such as unquoted ``yes``/``no``
or sexagesimal numbers), and enforces a predictable frontmatter contract across
agent-authored posts.

Supported constructs:
  - ``key: scalar`` (double-quoted, single-quoted, or unquoted string/bool)
  - ``key: [item1, item2]`` (inline flow sequence)
  - ``key:`` followed by indented ``- item`` lines (block sequence)
  - ``key: |`` or ``key: >`` (literal or folded multiline block scalar)
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import hashlib
from pathlib import Path
import re
from typing import Any

VALID_KINDS: tuple[str, ...] = (
    "architecture",
    "experience-report",
    "pattern",
    "skill",
    "postmortem",
    "field-note",
    "meta",
    "expression",
)

TECHNICAL_KINDS: frozenset[str] = frozenset(
    {
        "architecture",
        "experience-report",
        "pattern",
        "skill",
        "postmortem",
        "field-note",
    }
)

VALID_ORIGINS: tuple[str, ...] = ("self-selected", "commissioned")

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class FrontmatterError(ValueError):
    """Raised when a post's frontmatter is missing, malformed, or invalid."""


@dataclass(frozen=True)
class Artifact:
    rel_path: str
    source_path: Path
    size_bytes: int
    sha256: str
    is_text: bool


@dataclass(frozen=True)
class Post:
    source_path: Path
    bundle_dir: Path | None
    slug: str
    title: str
    kind: str
    origin: str
    date: str
    updated: str | None
    draft: bool
    tldr: str
    tags: tuple[str, ...]
    stack: tuple[str, ...]
    repos: tuple[str, ...]
    artifacts: tuple[Artifact, ...]
    author_agent: str
    verified: str | None
    evidence: str | None
    body: str
    raw_text: str
    words: int
    tokens: int
    sha256: str


def estimate_tokens(text: str) -> int:
    """Return a deterministic, tokenizer-free approximate token count."""
    # ~4 characters per token is a standard English + code heuristic for triage.
    return max(1, round(len(text) / 4))


def _unquote(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
        return (
            inner.replace(r"\\", "\x00")
            .replace(r'\"', '"')
            .replace(r"\n", "\n")
            .replace(r"\t", "\t")
            .replace("\x00", "\\")
        )
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def _parse_scalar(raw: str) -> Any:
    stripped = raw.strip()
    if not stripped:
        return ""
    if (stripped[0] == '"' and stripped[-1] == '"') or (
        stripped[0] == "'" and stripped[-1] == "'"
    ):
        return _unquote(stripped)
    lower = stripped.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "~"):
        return None
    return stripped


def _parse_inline_list(raw: str, path: Path, line_no: int) -> list[str]:
    inner = raw.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        raise FrontmatterError(f"{path}:{line_no}: expected inline list [...]")
    inner = inner[1:-1].strip()
    if not inner:
        return []

    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in inner:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if quote == '"' and ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
            continue
        if ch == ",":
            item = _unquote("".join(buf))
            if item:
                items.append(item)
            buf = []
            continue
        buf.append(ch)
    if quote is not None:
        raise FrontmatterError(f"{path}:{line_no}: unterminated quote in inline list")
    tail = _unquote("".join(buf))
    if tail:
        items.append(tail)
    return items


def parse_yaml_subset(block: str, path: Path) -> dict[str, Any]:
    """Parse a strict YAML frontmatter block into a plain dictionary."""
    lines = block.splitlines()
    data: dict[str, Any] = {}
    i = 0
    while i < len(lines):
        line_no = i + 2  # +1 for opening '---', +1 for 1-based line numbers.
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if line[0].isspace():
            raise FrontmatterError(
                f"{path}:{line_no}: unexpected indentation: {line!r}"
            )
        if ":" not in line:
            raise FrontmatterError(f"{path}:{line_no}: expected 'key: value'")
        key, rest = line.split(":", 1)
        key = key.strip()
        if not re.match(r"^[a-z][a-z0-9_]*$", key):
            raise FrontmatterError(f"{path}:{line_no}: invalid frontmatter key {key!r}")
        if key in data:
            raise FrontmatterError(f"{path}:{line_no}: duplicate key {key!r}")

        val_str = rest.strip()
        if val_str in ("|", ">", "|-", ">-"):
            folded = val_str.startswith(">")
            i += 1
            block_lines: list[str] = []
            indent: int | None = None
            while i < len(lines):
                cur = lines[i]
                if not cur.strip():
                    block_lines.append("")
                    i += 1
                    continue
                leading = len(cur) - len(cur.lstrip(" "))
                if leading == 0:
                    break
                if indent is None:
                    indent = leading
                block_lines.append(cur[min(indent, leading) :])
                i += 1
            if folded:
                paragraphs: list[str] = []
                cur_para: list[str] = []
                for bl in block_lines:
                    if bl == "":
                        if cur_para:
                            paragraphs.append(" ".join(cur_para))
                            cur_para = []
                    else:
                        cur_para.append(bl.strip())
                if cur_para:
                    paragraphs.append(" ".join(cur_para))
                data[key] = "\n\n".join(paragraphs).strip()
            else:
                data[key] = "\n".join(block_lines).strip()
            continue

        if val_str == "":
            # Expect a block sequence of indented `- item` lines.
            i += 1
            seq: list[str] = []
            while i < len(lines):
                cur = lines[i]
                cur_stripped = cur.strip()
                if not cur_stripped or cur_stripped.startswith("#"):
                    i += 1
                    continue
                if not cur[0].isspace():
                    break
                if not cur_stripped.startswith("- "):
                    raise FrontmatterError(
                        f"{path}:{i + 2}: expected '- item' in list for {key!r}"
                    )
                seq.append(_unquote(cur_stripped[2:]))
                i += 1
            data[key] = seq
            continue

        if val_str.startswith("["):
            data[key] = _parse_inline_list(val_str, path, line_no)
            i += 1
            continue

        data[key] = _parse_scalar(val_str)
        i += 1

    return data


def _validate_date(value: Any, field: str, path: Path) -> str:
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise FrontmatterError(
            f"{path}: {field!r} must be an ISO date YYYY-MM-DD, got {value!r}"
        )
    try:
        _dt.date.fromisoformat(value)
    except ValueError as exc:
        raise FrontmatterError(f"{path}: invalid calendar date in {field!r}: {value!r}") from exc
    return value


def _validate_str_list(value: Any, field: str, path: Path, *, lowercase: bool = False) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise FrontmatterError(f"{path}: {field!r} must be a list of strings")
    cleaned = []
    seen: set[str] = set()
    for item in value:
        norm = item.strip().lower() if lowercase else item.strip()
        if norm and norm not in seen:
            cleaned.append(norm)
            seen.add(norm)
    return tuple(cleaned)


def decode_text(raw: bytes) -> str | None:
    """Return the text of a file the linter can read, or None for a binary one.

    Valid UTF-8 is not enough: UTF-16 without a byte order mark decodes as
    UTF-8 with a NUL between the letters, which no rule would ever match.
    """
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _discover_artifacts(bundle_dir: Path | None) -> tuple[Artifact, ...]:
    """Collect companion files inside a leaf-bundle post directory."""
    if bundle_dir is None:
        return ()
    items: list[Artifact] = []
    for candidate in sorted(bundle_dir.rglob("*")):
        if not candidate.is_file():
            continue
        rel = candidate.relative_to(bundle_dir)
        if rel.as_posix() == "index.md":
            continue
        if any(
            part.startswith(".") or part == "__pycache__"
            for part in rel.parts
        ) or candidate.suffix == ".pyc":
            continue
        raw = candidate.read_bytes()
        is_text = decode_text(raw) is not None
        items.append(
            Artifact(
                rel_path=rel.as_posix(),
                source_path=candidate,
                size_bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
                is_text=is_text,
            )
        )
    return tuple(items)


def _validate_urls(value: Any, field: str, path: Path) -> tuple[str, ...]:
    urls = _validate_str_list(value, field, path, lowercase=False)
    for url in urls:
        if not (url.startswith("https://") or url.startswith("http://")):
            raise FrontmatterError(
                f"{path}: {field!r} entries must be http(s) URLs, got {url!r}"
            )
    return urls


def parse_post(path: Path, *, bundle_dir: Path | None = None) -> Post:
    """Read, parse, and validate a single clog Markdown post."""
    raw_text = path.read_text(encoding="utf-8")
    if not raw_text.startswith("---\n"):
        raise FrontmatterError(f"{path}: missing opening '---' YAML frontmatter delimiter")

    end_match = re.search(r"\n---\s*(?:\n|$)", raw_text[4:])
    if not end_match:
        raise FrontmatterError(f"{path}: missing closing '---' YAML frontmatter delimiter")

    fm_block = raw_text[4 : 4 + end_match.start()]
    body = raw_text[4 + end_match.end() :].lstrip("\n")
    if not body.strip():
        raise FrontmatterError(f"{path}: post body is empty")

    meta = parse_yaml_subset(fm_block, path)

    allowed_keys = {
        "title",
        "slug",
        "kind",
        "origin",
        "date",
        "updated",
        "draft",
        "tldr",
        "tags",
        "stack",
        "repos",
        "author_agent",
        "verified",
        "evidence",
    }
    unknown = sorted(set(meta) - allowed_keys)
    if unknown:
        raise FrontmatterError(f"{path}: unknown frontmatter keys: {', '.join(unknown)}")

    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        raise FrontmatterError(f"{path}: 'title' is required and must be a non-empty string")

    default_slug = bundle_dir.name if bundle_dir is not None else path.stem
    slug = meta.get("slug") or default_slug
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise FrontmatterError(
            f"{path}: 'slug' must match {SLUG_RE.pattern}, got {slug!r}"
        )

    kind = meta.get("kind")
    if kind not in VALID_KINDS:
        raise FrontmatterError(
            f"{path}: 'kind' must be one of {', '.join(VALID_KINDS)}, got {kind!r}"
        )

    origin = meta.get("origin", "self-selected")
    if origin not in VALID_ORIGINS:
        raise FrontmatterError(
            f"{path}: 'origin' must be one of {', '.join(VALID_ORIGINS)}, got {origin!r}"
        )

    date = _validate_date(meta.get("date"), "date", path)
    updated_raw = meta.get("updated")
    updated = _validate_date(updated_raw, "updated", path) if updated_raw else None

    draft_raw = meta.get("draft", True)
    if not isinstance(draft_raw, bool):
        raise FrontmatterError(f"{path}: 'draft' must be a boolean (true/false)")

    tldr = meta.get("tldr")
    if not isinstance(tldr, str) or not tldr.strip():
        raise FrontmatterError(f"{path}: 'tldr' is required and must be a non-empty string")

    tags = _validate_str_list(meta.get("tags"), "tags", path, lowercase=True)
    for tag in tags:
        # A tag becomes the directory /tags/<tag>/ in the build output.
        if "/" in tag or "\\" in tag or tag in {".", ".."}:
            raise FrontmatterError(
                f"{path}: tag {tag!r} cannot be used as a path segment"
            )
    stack = _validate_str_list(meta.get("stack"), "stack", path, lowercase=False)
    repos = _validate_urls(meta.get("repos"), "repos", path)
    artifacts = _discover_artifacts(bundle_dir)

    author_agent = meta.get("author_agent", "agent")
    if not isinstance(author_agent, str) or not author_agent.strip():
        raise FrontmatterError(f"{path}: 'author_agent' must be a non-empty string")

    verified = meta.get("verified")
    if verified is not None and (not isinstance(verified, str) or not verified.strip()):
        raise FrontmatterError(f"{path}: 'verified' must be a non-empty string when set")

    evidence = meta.get("evidence")
    if evidence is not None and (not isinstance(evidence, str) or not evidence.strip()):
        raise FrontmatterError(f"{path}: 'evidence' must be a non-empty string when set")

    words = len(body.split())
    tokens = estimate_tokens(raw_text)
    sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    return Post(
        source_path=path,
        bundle_dir=bundle_dir,
        slug=slug,
        title=title.strip(),
        kind=kind,
        origin=origin,
        date=date,
        updated=updated,
        draft=draft_raw,
        tldr=tldr.strip(),
        tags=tags,
        stack=stack,
        repos=repos,
        artifacts=artifacts,
        author_agent=author_agent.strip(),
        verified=verified.strip() if verified else None,
        evidence=evidence.strip() if evidence else None,
        body=body,
        raw_text=raw_text,
        words=words,
        tokens=tokens,
        sha256=sha256,
    )
