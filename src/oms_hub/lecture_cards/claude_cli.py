"""Ask Claude one question at a time through the ``claude`` command on this computer.

The command uses whichever sign-in it already has, so the Hub never sees a key or
token. Each call is a plain question: no tools, no MCP servers, no saved session, and
none of the owner's settings. That last part matters: the owner's Claude Code hooks
save every conversation to another server, and lecture and card text must not go there.
"""

import base64
import json
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

TIMEOUT_SECONDS = 1800
Answer = TypeVar("Answer", bound=BaseModel)


class ClaudeError(RuntimeError):
    """Claude could not be asked, or its answer was unusable. Safe to show the owner."""


@dataclass(frozen=True, slots=True)
class ClaudeText:
    text: str
    request_id: str
    input_tokens: int
    output_tokens: int


class Claude(Protocol):
    def ask(
        self,
        model: str,
        system: str,
        prompt: str,
        answer: type[Answer],
        pictures: Sequence[bytes] = (),
    ) -> Answer:
        """Claude's answer to ``prompt``, with ``pictures`` (PNG) shown before it."""
        ...


class ClaudeCli:
    def __init__(
        self,
        path: Path | None,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        timeout: int = TIMEOUT_SECONDS,
    ) -> None:
        self._path = path
        self._timeout = timeout
        self._run = run

    def ask(
        self,
        model: str,
        system: str,
        prompt: str,
        answer: type[Answer],
        pictures: Sequence[bytes] = (),
    ) -> Answer:
        extra = ("--json-schema", json.dumps(answer.model_json_schema()))
        return answer_from(self._call(model, system, _message(prompt, pictures), extra), answer)

    def write(self, model: str, system: str, prompt: str) -> ClaudeText:
        """Claude's plain-text answer, only when it is complete."""
        return text_from(self._call(model, system, _message(prompt, ())))

    def _call(self, model: str, system: str, message: str, extra: Sequence[str] = ()) -> str:
        if self._path is None:
            raise ClaudeError(
                "Settings does not name the claude command, so Claude cannot be asked."
            )
        if not self._path.is_file():
            raise ClaudeError("The claude command was not found on this computer.")
        with tempfile.TemporaryDirectory(prefix="oms-claude-") as folder:
            try:
                done = self._run(
                    self._command(model, system, extra),
                    input=message,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=self._timeout,
                    cwd=folder,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise ClaudeError("Claude took too long to answer.") from error
            except OSError as error:
                raise ClaudeError("The claude command could not be started.") from error
        return done.stdout

    def _command(self, model: str, system: str, extra: Sequence[str]) -> Sequence[str]:
        return [
            str(self._path),
            "-p",
            "--safe-mode",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--tools",
            "",
            "--model",
            model,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            *extra,
            "--system-prompt",
            system,
        ]


def _message(prompt: str, pictures: Sequence[bytes]) -> str:
    content: list[dict[str, object]] = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.b64encode(picture).decode("ascii"),
            },
        }
        for picture in pictures
    ]
    content.append({"type": "text", "text": prompt})
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"


def _reply_from(output: str) -> dict[str, Any]:
    """The last ``result`` line; the lines before it only report progress."""
    reply: dict[str, Any] | None = None
    for line in output.split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            reply = event
    if reply is None:
        raise ClaudeError("The claude command stopped without an answer.")
    if reply.get("is_error"):
        # Claude Code's own words, such as a sign-in or usage-limit message.
        raise ClaudeError(
            f"Claude could not answer: {str(reply.get('result') or 'no reason')[:200]}"
        )
    return reply


def text_from(output: str) -> ClaudeText:
    """The whole answer as text.

    At its output limit the command asks Claude to go on, then reports success with only the
    last part of the text. More than one turn is therefore an incomplete answer.
    """
    reply = _reply_from(output)
    text = reply.get("result")
    if reply.get("num_turns") != 1 or reply.get("stop_reason") != "end_turn":
        raise ClaudeError("Claude's answer was cut off.")
    if not isinstance(text, str):
        raise ClaudeError("Claude's answer did not have the expected form.")
    usage = reply.get("usage")
    counts = usage if isinstance(usage, dict) else {}

    def tokens(*names: str) -> int:
        return sum(count for name in names if isinstance(count := counts.get(name), int))

    return ClaudeText(
        text=text.strip(),
        request_id=str(reply.get("session_id") or "")[:200],
        input_tokens=tokens(
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"
        ),
        output_tokens=tokens("output_tokens"),
    )


def answer_from[Answer: BaseModel](output: str, answer: type[Answer]) -> Answer:
    reply = _reply_from(output)
    if "structured_output" not in reply:
        raise ClaudeError("Claude's answer did not have the expected form.")
    try:
        return answer.model_validate(reply["structured_output"])
    except ValidationError as error:
        raise ClaudeError("Claude's answer did not have the expected form.") from error
