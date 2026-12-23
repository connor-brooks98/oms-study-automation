import json
import subprocess
from pathlib import Path

import pytest
from pydantic import BaseModel

from oms_hub.lecture_cards.claude_cli import ClaudeCli, ClaudeError, answer_from


class Total(BaseModel):
    total: int


def _output(**result):
    return "\n".join(
        json.dumps(line) for line in ({"type": "system"}, {"type": "result", **result})
    )


@pytest.fixture
def command(tmp_path):
    path = tmp_path / "claude"
    path.touch()
    return path


def test_a_call_loads_no_settings_tools_or_hooks_and_hides_the_text(command):
    calls = []

    def run(args, **options):
        calls.append((args, options, list(Path(options["cwd"]).iterdir())))
        return subprocess.CompletedProcess(args, 0, _output(structured_output={"total": 5}), "")

    answer = ClaudeCli(command, run).ask("model", "Be brief.", "lecture words", Total, [b"png"])

    assert answer == Total(total=5)
    args, options, folder = calls[0]
    # Without the empty list, the owner's hooks send lecture text to another server.
    assert args[args.index("--setting-sources") + 1] == ""
    assert args[args.index("--tools") + 1] == ""
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(args)
    assert "lecture words" not in " ".join(args)
    assert folder == []
    content = json.loads(options["input"])["message"]["content"]
    assert [part["type"] for part in content] == ["image", "text"]
    assert content[1]["text"] == "lecture words"


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ("", "without an answer"),
        ("not json\n[1]", "without an answer"),
        (_output(is_error=True, result="Please run /login"), "Please run /login"),
        (_output(result="words"), "expected form"),
        (_output(structured_output={"total": "many"}), "expected form"),
    ],
)
def test_a_bad_reply_becomes_a_plain_error(output, message):
    with pytest.raises(ClaudeError, match=message):
        answer_from(output, Total)


def test_a_missing_or_slow_command_becomes_a_plain_error(command):
    def slow(args, **options):
        raise subprocess.TimeoutExpired(args, 1)

    with pytest.raises(ClaudeError, match="Settings does not name"):
        ClaudeCli(None).ask("model", "", "", Total)
    with pytest.raises(ClaudeError, match="not found"):
        ClaudeCli(command.with_name("gone")).ask("model", "", "", Total)
    with pytest.raises(ClaudeError, match="too long"):
        ClaudeCli(command, slow).ask("model", "", "", Total)
