"""Sonnet cleans transcripts first; the OpenAI model takes over once when Sonnet cannot."""

import hashlib
import json
import logging
import subprocess

import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.ingestion.domain import StagedUpload, UploadKind
from oms_hub.lecture_cards.claude_cli import ClaudeCli
from oms_hub.llm.domain import CleanResult, DiagnosticSource, LLMRequestError, ProviderName
from oms_hub.llm.provider import (
    FIXED_TRANSCRIPT_CONSTRAINTS,
    SLIDE_CONSTRAINTS,
    transcript_input,
)
from oms_hub.repositories import LectureInput
from oms_hub.transcripts.pipeline import TranscriptPipeline
from oms_hub.transcripts.prompt import ApprovedPrompt
from oms_hub.transcripts.sonnet import SONNET, SonnetCleaner

RAW = "word " * 200
PROMPT = ApprovedPrompt("Remove filler.", "a" * 64)
USAGE = {
    "input_tokens": 2,
    "cache_creation_input_tokens": 30,
    "cache_read_input_tokens": 8,
    "output_tokens": 5,
}


def _reply(text="clean " * 150, **changes):
    result = {
        "type": "result",
        "is_error": False,
        "num_turns": 1,
        "stop_reason": "end_turn",
        "session_id": "session",
        "result": text,
        "usage": USAGE,
    }
    return json.dumps({"type": "system"}) + "\n" + json.dumps(result | changes)


class Backup:
    def __init__(self, error=None):
        self.calls = 0
        self.error = error

    def clean(self, raw_text, prompt, slides=""):
        self.calls += 1
        if self.error:
            raise self.error
        return CleanResult("backup " * 100, ProviderName.OPENAI, "gpt-test", "r", 1, 1, 9)


@pytest.fixture
def sonnet(tmp_path):
    command = tmp_path / "claude"
    command.touch()

    def make(output, backup, path=command):
        calls = []

        def run(args, **options):
            calls.append((args, options))
            if isinstance(output, Exception):
                raise output
            return subprocess.CompletedProcess(args, 0, output, "")

        return SonnetCleaner(ClaudeCli(path, run), backup, 1.25), calls

    return make


def test_sonnet_gets_the_same_request_as_openai_and_no_tools_or_settings(sonnet):
    backup = Backup()
    cleaner, calls = sonnet(_reply(), backup)

    result = cleaner.clean(RAW, PROMPT, "Naegleria fowleri")

    assert result == CleanResult(
        ("clean " * 150).strip(), ProviderName.ANTHROPIC, SONNET, "session", 40, 5, 0
    )
    assert backup.calls == 0
    [(args, options)] = calls
    assert args[args.index("--model") + 1] == "claude-sonnet-5-6"
    assert args[args.index("--system-prompt") + 1] == (
        FIXED_TRANSCRIPT_CONSTRAINTS + SLIDE_CONSTRAINTS
    )
    assert args[args.index("--setting-sources") + 1] == ""
    assert args[args.index("--tools") + 1] == ""
    assert "--json-schema" not in args
    [part] = json.loads(options["input"])["message"]["content"]
    assert part["text"] == transcript_input(RAW, PROMPT, "Naegleria fowleri")


def test_without_slides_the_slide_rules_are_left_out(sonnet):
    cleaner, calls = sonnet(_reply(), Backup())
    cleaner.clean(RAW, PROMPT)
    args = calls[0][0]
    assert args[args.index("--system-prompt") + 1] == FIXED_TRANSCRIPT_CONSTRAINTS


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (_reply("Not logged in", is_error=True), "Not logged in"),
        (_reply("You've hit your limit", is_error=True), "hit your limit"),
        (subprocess.TimeoutExpired("claude", 1), "too long"),
        (OSError(), "could not be started"),
        ("", "without an answer"),
        # At the output limit the command continues, and reports only the last part.
        (_reply("the last part", num_turns=3), "cut off"),
        (_reply("half", stop_reason="max_tokens"), "cut off"),
        (_reply("I can't", stop_reason="refusal"), "cut off"),
        (_reply("  \n"), "empty"),
        (_reply('{"error": "busy"}'), "envelope"),
        (_reply("<html>busy</html>"), "HTML"),
        (_reply("x" * 1300), "over 1.25"),
        (_reply(None), "expected form"),
    ],
)
def test_openai_takes_over_once_and_the_log_says_why(sonnet, caplog, output, reason):
    backup = Backup()
    cleaner, calls = sonnet(output, backup)

    with caplog.at_level(logging.WARNING, logger="oms_hub.transcripts.sonnet"):
        result = cleaner.clean(RAW, PROMPT)

    assert (result.provider, result.model) == (ProviderName.OPENAI, "gpt-test")
    assert (len(calls), backup.calls) == (1, 1)
    assert reason in caplog.text
    assert "word word" not in caplog.text


def test_a_missing_command_goes_to_openai(sonnet, tmp_path):
    for path in (None, tmp_path / "gone"):
        backup = Backup()
        cleaner, calls = sonnet(_reply(), backup, path)
        assert cleaner.clean(RAW, PROMPT).model == "gpt-test"
        assert (len(calls), backup.calls) == (0, 1)


def test_a_short_result_is_kept_and_does_not_cost_a_second_cleaning(sonnet):
    backup = Backup()
    cleaner, _ = sonnet(_reply("x" * 500), backup)
    assert cleaner.clean(RAW, PROMPT).text == "x" * 500
    assert backup.calls == 0


def test_when_both_fail_the_openai_error_is_the_one_reported(sonnet):
    error = LLMRequestError("OpenAI is down", source=DiagnosticSource.SERVICE)
    backup = Backup(error)
    cleaner, calls = sonnet("", backup)
    with pytest.raises(LLMRequestError) as raised:
        cleaner.clean(RAW, PROMPT)
    assert raised.value is error
    assert (len(calls), backup.calls) == (1, 1)


def _app(tmp_path, **options):
    return create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            study_root=tmp_path / "study",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            **options,
        )
    )


def test_one_setting_picks_the_first_choice(tmp_path, monkeypatch):
    app = _app(tmp_path / "a")
    assert app.state.transcript_pipeline.cleaner is app.state.llm_service
    page = TestClient(app).get("/settings").text
    assert "The API key and model that clean lecture transcripts." in page

    monkeypatch.setenv("OMS_HUB_TRANSCRIPT_CLEANER", "sonnet")
    app = _app(tmp_path / "b")
    assert isinstance(app.state.transcript_pipeline.cleaner, SonnetCleaner)
    page = TestClient(app).get("/settings").text
    assert "Sonnet 5.6 cleans lecture transcripts" in page
    assert "Save key" in page


def test_the_page_names_the_model_and_a_switch_cleans_nothing_again(tmp_path, sonnet):
    app = _app(tmp_path)
    lecture_id = app.state.catalog_repository.upsert_lecture(
        LectureInput("Cardio", 1, 1, "Cardiac Cycle", "", None)
    )
    staged = tmp_path / "raw.txt"
    staged.write_bytes(RAW.encode())
    repository = app.state.ingestion_repository
    batch = repository.create_batch(UploadKind.TRANSCRIPTS)
    digest = hashlib.sha256(staged.read_bytes()).hexdigest()
    repository.add_item(
        UploadKind.TRANSCRIPTS, StagedUpload(batch, "item", staged, digest, len(RAW), "raw.txt")
    )
    repository.set_manual_assignment("item", lecture_id)

    class Prompt:
        def current(self):
            return PROMPT

    def process(cleaner):
        TranscriptPipeline(
            app.state.database, app.state.settings, Prompt(), cleaner
        ).process("item")
        return TestClient(app).get(f"/lectures/{lecture_id}").text

    backup = Backup()
    assert "Cleaned by gpt-test" in process(backup)

    cleaner, calls = sonnet(_reply(), backup)
    assert "Cleaned by gpt-test" in process(cleaner)
    assert (len(calls), backup.calls) == (0, 1)
