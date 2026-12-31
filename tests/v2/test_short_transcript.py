"""A short cleaned transcript is filed with a warning; other bad output is still refused."""

import hashlib
import logging

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.ingestion.domain import StagedUpload, UploadKind
from oms_hub.llm.domain import CleanResult, LLMRequestError, ProviderName
from oms_hub.llm.openai import OpenAIProvider
from oms_hub.repositories import LectureInput
from oms_hub.transcripts.pipeline import TranscriptPipeline, TranscriptValidationError
from oms_hub.transcripts.prompt import ApprovedPrompt

RAW = "word " * 200


class Prompt:
    def current(self):
        return ApprovedPrompt("Remove filler.", "a" * 64)


class Cleaner:
    def __init__(self, text):
        self.text = text

    def clean(self, raw_text, prompt, slides=""):
        return CleanResult(self.text, ProviderName.OPENAI, "model", "request", 1, 1, 0)


@pytest.fixture
def clean(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        study_root=tmp_path / "study",
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
    )
    app = create_app(settings)
    lecture_id = app.state.catalog_repository.upsert_lecture(
        LectureInput("Cardio", 1, 1, "Cardiac Cycle", "", None)
    )
    staged = tmp_path / "raw.txt"
    staged.write_bytes(RAW.encode())
    repository = app.state.ingestion_repository
    batch = repository.create_batch(UploadKind.TRANSCRIPTS)
    digest = hashlib.sha256(staged.read_bytes()).hexdigest()
    repository.add_item(
        UploadKind.TRANSCRIPTS,
        StagedUpload(batch, "item", staged, digest, len(RAW), staged.name),
    )
    repository.set_manual_assignment("item", lecture_id)

    def run(text):
        pipeline = TranscriptPipeline(app.state.database, settings, Prompt(), Cleaner(text))
        revision = pipeline.process("item")
        return revision, TestClient(app).get(f"/lectures/{lecture_id}").text

    return run


def test_a_transcript_under_60_percent_is_filed_with_a_warning(clean, caplog):
    with caplog.at_level(logging.WARNING, logger="oms_hub.transcripts.pipeline"):
        revision, page = clean("x" * 590)

    assert revision.current
    assert revision.canonical_derived_path.read_text() == "x" * 590
    assert page.count("This cleaned transcript is 59% of the original length.") == 1
    assert "is 59% of the original length" in caplog.text


@pytest.mark.parametrize("length", [600, 610, 1250])
def test_a_transcript_of_normal_length_has_no_warning(clean, caplog, length):
    revision, page = clean("x" * length)

    assert revision.current
    assert "data-short-transcript" not in page
    assert "of the original length" not in caplog.text


@pytest.mark.parametrize(
    ("text", "reason"),
    [("x" * 1260, "over 1.25"), ("  \n", "empty"), ('{"error": "busy"}', "envelope")],
)
def test_long_empty_or_non_text_output_is_still_refused(clean, text, reason):
    with pytest.raises(TranscriptValidationError, match=reason):
        clean(text)


@respx.mock
def test_output_openai_reports_as_cut_off_is_refused():
    respx.post("https://api.openai.com/v1/responses").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "resp-1",
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [
                    {
                        "type": "message",
                        "status": "incomplete",
                        "content": [{"type": "output_text", "text": "Half of the lect"}],
                    }
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )
    )
    with pytest.raises(LLMRequestError):
        OpenAIProvider().clean(
            RAW, ApprovedPrompt("Remove filler.", "a" * 64), api_key="secret", model="model"
        )
