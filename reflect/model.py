"""The one way to a model: a Claude Code session that has no tools.

Note [Tool-less or not at all]
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
The prompts hold web pages and command output, so they may hold instructions
meant for an agent.  A session without tools has nothing to follow them with.
The flags ask for that, and the session's own `init` event shows whether it
happened; when it did not, the answer is not looked at and the run fails.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any, Callable

from . import ReflectError, Runner
from .config import Config

TIMEOUT_SECONDS = 600

# (system prompt, user text, answer schema) -> (answer, model id)
Ask = Callable[[str, str, dict[str, Any]], tuple[dict[str, Any], str]]


def untrusted(tag: str, value: Any) -> str:
    """Wrap a value as JSON between delimiters that it cannot contain."""
    payload = json.dumps(value, ensure_ascii=False, indent=1)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e")
    return f"<{tag}>\n{payload}\n</{tag}>"


def answer_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _empty_folder(state_dir: Path) -> Path:
    folder = state_dir / "empty"
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise ReflectError(f"{folder} must be empty: the model session starts there")
    return folder


def _events(stdout: str) -> list[dict[str, Any]]:
    events = []
    # Not splitlines(): JSON strings may hold U+2028, which it splits on.
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            event = None
        if not isinstance(event, dict):
            raise ReflectError("model output holds a line that is not a JSON object")
        events.append(event)
    return events


def _model_of_toolless_session(events: list[dict[str, Any]]) -> str:
    """Return the model id, or raise unless every init event shows no tools."""
    inits = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
    if not inits:
        raise ReflectError("model session reported no init event")
    for init in inits:
        tools = init.get("tools")
        if not isinstance(tools, list) or any(tool != "StructuredOutput" for tool in tools):
            raise ReflectError("model session started with tools; answer refused")
        if init.get("mcp_servers") != []:
            raise ReflectError("model session started with MCP servers; answer refused")
    model = inits[-1].get("model")
    if not isinstance(model, str) or not model:
        raise ReflectError("model session did not name its model")
    return model


def ask_model(
    config: Config, runner: Runner, system: str, user: str, schema: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    """Ask one question; return the structured answer and the model id."""
    args = [
        config.claude_bin,
        "-p",
        "--tools",
        "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--setting-sources",
        "",
        "--model",
        config.model,
        "--output-format",
        "stream-json",
        "--verbose",
        "--system-prompt",
        system,
        "--json-schema",
        json.dumps(schema),
    ]
    folder = _empty_folder(config.state_dir)
    try:
        result = runner(args, stdin=user, cwd=folder, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        # Its own message would put the whole command, prompt included, in the log.
        raise ReflectError(f"model session timed out after {TIMEOUT_SECONDS} s") from exc
    except OSError as exc:
        raise ReflectError(f"cannot start {config.claude_bin}: {exc.strerror}") from exc
    if result.returncode != 0 and not result.stdout.strip():
        raise ReflectError(f"model session exited {result.returncode}: {result.stderr[:200]}")

    events = _events(result.stdout)
    model = _model_of_toolless_session(events)
    if result.returncode != 0:
        raise ReflectError(f"model session exited {result.returncode}: {result.stderr[:200]}")
    results = [event for event in events if event.get("type") == "result"]
    if not results:
        raise ReflectError("model session ended without a result")
    final = results[-1]
    if final.get("is_error") is not False:
        raise ReflectError(f"model session failed: {str(final.get('result'))[:200]}")
    answer = final.get("structured_output")
    if not isinstance(answer, dict):
        raise ReflectError("model session returned no structured answer")
    return answer, model
