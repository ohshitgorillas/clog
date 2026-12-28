"""Fail-closed privacy, secret, and infrastructure leak linter.

Note [Two-layer privacy linter] (generated)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
The linter combines two layers so the repository stays safe to publish publicly:

  1. Built-in generic rules catch universal leak classes: private keys, API
     tokens, real ``/home/<user>`` or ``/Users/<user>`` paths, RFC 1918
     private IPv4 addresses (prefer RFC 5737 documentation ranges such as
     ``192.0.2.0/24``, ``198.51.100.0/24``, ``203.0.113.0/24``, or loopback
     ``127.0.0.1``), ``.local``/``.lan``/``.home.arpa`` hostnames, and
     non-example email addresses.
  2. A gitignored local denylist (``.clonk-denylist.local``) guards against
     operator-specific hostnames, usernames, internal subdomains, and private
     project identifiers without ever committing those strings to Git.

Individual lines may suppress a single intentional match only by appending
``<!-- clonk-lint-ignore: <rule-id> -->`` so every exception remains explicit
and reviewable.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable

ALLOWED_PLACEHOLDER_USERS: frozenset[str] = frozenset(
    {
        "alice",
        "bob",
        "user",
        "dev",
        "agent",
        "operator",
        "example",
        "you",
        "runner",
        "ubuntu",
    }
)

ALLOWED_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {"example.com", "example.org", "example.net", "example.internal", "localhost"}
)

ALLOWED_EMAIL_SUFFIXES: tuple[str, ...] = (
    ".example.com",
    ".example.org",
    ".example.net",
    ".example.internal",
)

IGNORE_DIRECTIVE_RE = re.compile(r"<!--\s*clonk-lint-ignore:\s*([a-z0-9:_-]+)\s*-->")


@dataclass(frozen=True)
class LintFinding:
    path: Path
    line_no: int
    rule_id: str
    message: str
    excerpt: str

    def format(self) -> str:
        return f"{self.path}:{self.line_no}: [{self.rule_id}] {self.message} ({self.excerpt})"


@dataclass(frozen=True)
class _RegexRule:
    rule_id: str
    pattern: re.Pattern[str]
    message: str
    redact_excerpt: bool = False


BUILTIN_RULES: tuple[_RegexRule, ...] = (
    _RegexRule(
        rule_id="private-key",
        pattern=re.compile(
            r"(?:-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|AGE-SECRET-KEY-[A-Z0-9]{20,})"
        ),
        message="private key material detected",
        redact_excerpt=True,
    ),
    _RegexRule(
        rule_id="api-token",
        pattern=re.compile(
            r"(?:"
            r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|"
            r"\bgithub_pat_[A-Za-z0-9_]{20,}\b|"
            r"\bAKIA[0-9A-Z]{16}\b|"
            r"\bAIza[0-9A-Za-z_-]{35}\b|"
            r"\bsk-(?:[A-Za-z0-9_-]{20,})\b|"
            r"\bsk_(?:live|test)_[A-Za-z0-9]{20,}\b|"
            r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b|"
            r"\bBearer\s+[A-Za-z0-9._-]{24,}\b"
            r")"
        ),
        message="API key or bearer token pattern detected",
        redact_excerpt=True,
    ),
    _RegexRule(
        rule_id="private-ipv4",
        pattern=re.compile(
            r"(?<![0-9.])("
            r"10\.(?:\d{1,3}\.){2}\d{1,3}|"
            r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
            r"192\.168\.\d{1,3}\.\d{1,3}"
            r")(?![0-9]|\.[0-9])"
        ),
        message=(
            "RFC 1918 private IPv4 detected; use RFC 5737 documentation IPs "
            "(192.0.2.x, 198.51.100.x, 203.0.113.x) or 127.0.0.1"
        ),
    ),
    _RegexRule(
        rule_id="internal-tld",
        pattern=re.compile(
            # A host starts after a non-name character, or right after a URL
            # scheme ("http://<host>.lan"), which the first branch alone misses.
            r"(?:(?<![./\w-])|(?<=://))"
            r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:local|lan|home\.arpa)"
            # The TLD has to end the hostname.  Not a local host: a longer
            # label ("<x>.localhost"), a longer name continued through a hyphen
            # ("my.lan-party.example.com") or a dot ("www.local.ch",
            # "settings.local.json").  Still a local host: one followed by a
            # sentence's full stop, by a hyphenated word ("<host>.lan-hosted"),
            # or by a certificate, key or config extension ("<host>.lan.crt").
            r"(?!\w)"
            r"(?!-[\w-]*\.[a-z0-9])"
            r"(?!\.(?!(?:crt|cer|csr|key|pem|pub|conf)\b)[a-z0-9])",
            re.IGNORECASE,
        ),
        message="local network TLD detected; use example.internal instead",
    ),
)

HOME_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9._-])(?:/home|/Users)/([A-Za-z0-9._-]+)(?=$|[/:\s`'\"(),;>])"
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


@dataclass(frozen=True)
class DenylistEntry:
    rule_id: str
    pattern: re.Pattern[str]
    label: str


def load_denylist(
    path: Path | None, *, require_exists: bool = False
) -> list[DenylistEntry]:
    """Load local denylist rules from a gitignored plain-text file.

    When ``require_exists`` is True and ``path`` is configured but absent,
    raises ``FileNotFoundError`` so a missing local denylist fails closed
    instead of silently disabling that layer.
    """
    if path is None:
        return []
    if not path.exists():
        if require_exists:
            raise FileNotFoundError(
                f"configured denylist file not found: {path} "
                "(create it from .clonk-denylist.example or pass --allow-missing-denylist)"
            )
        return []
    entries: list[DenylistEntry] = []
    for idx, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("re:"):
            expr = line[3:].strip()
            pattern = re.compile(expr, re.IGNORECASE)
            entries.append(
                DenylistEntry(
                    rule_id=f"denylist:{idx}",
                    pattern=pattern,
                    label=f"local denylist regex on line {idx}",
                )
            )
        else:
            pattern = re.compile(re.escape(line), re.IGNORECASE)
            entries.append(
                DenylistEntry(
                    rule_id=f"denylist:{idx}",
                    pattern=pattern,
                    label=f"local denylist term on line {idx}",
                )
            )
    return entries


def lint_text(
    path: Path,
    text: str,
    denylist: Iterable[DenylistEntry] = (),
) -> list[LintFinding]:
    """Scan a single Markdown document for privacy and security leaks."""
    findings: list[LintFinding] = []
    denylist_items = list(denylist)

    for line_no, line in enumerate(text.splitlines(), start=1):
        ignored = set(IGNORE_DIRECTIVE_RE.findall(line))

        for rule in BUILTIN_RULES:
            if rule.rule_id in ignored:
                continue
            match = rule.pattern.search(line)
            if match:
                excerpt = "<redacted>" if rule.redact_excerpt else match.group(0)
                findings.append(
                    LintFinding(path, line_no, rule.rule_id, rule.message, excerpt)
                )

        if "real-home-path" not in ignored:
            for match in HOME_PATH_RE.finditer(line):
                user = match.group(1)
                if user.lower() not in ALLOWED_PLACEHOLDER_USERS:
                    findings.append(
                        LintFinding(
                            path,
                            line_no,
                            "real-home-path",
                            "non-placeholder home directory path detected; use /home/alice/ or ~/",
                            match.group(0),
                        )
                    )

        if "non-example-email" not in ignored:
            for match in EMAIL_RE.finditer(line):
                domain = match.group(1).lower()
                if domain not in ALLOWED_EMAIL_DOMAINS and not domain.endswith(
                    ALLOWED_EMAIL_SUFFIXES
                ):
                    findings.append(
                        LintFinding(
                            path,
                            line_no,
                            "non-example-email",
                            "non-example email address detected; use @example.com",
                            match.group(0),
                        )
                    )

        for entry in denylist_items:
            if entry.rule_id in ignored:
                continue
            if entry.pattern.search(line):
                # Do not echo the literal denylist pattern into public logs.
                findings.append(
                    LintFinding(
                        path,
                        line_no,
                        entry.rule_id,
                        f"matched {entry.label}",
                        "<redacted>",
                    )
                )

    return findings
