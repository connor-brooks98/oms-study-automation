"""The transcript cleaning prompt is a versioned textarea, not a file path."""

import hashlib
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from test_transcript_cleaning_reservation import CountingCleaner, _add, _prepared

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.ingestion.worker import IngestionWorker
from oms_hub.models import IngestionJobModel
from oms_hub.transcripts.pipeline import TranscriptPipeline
from oms_hub.transcripts.prompt import (
    MAX_PROMPT_BYTES,
    PromptInvalid,
    PromptNotApproved,
    TranscriptPromptStore,
)


def test_cleaning_waits_until_a_prompt_is_saved(tmp_path):
    database, _, _ = _prepared(tmp_path)
    store = TranscriptPromptStore(database)

    assert store.latest() is None
    with pytest.raises(PromptNotApproved, match="Save a transcript cleaning prompt in Settings"):
        store.current()


def test_saving_creates_numbered_versions_and_skips_unchanged_text(tmp_path):
    database, _, _ = _prepared(tmp_path)
    store = TranscriptPromptStore(database)

    first = store.save("Remove filler.\r\nKeep every fact.\r\n")
    again = store.save("Remove filler.\nKeep every fact.\n")
    second = store.save("Remove filler only.")

    assert first.number == 1 and first.text == "Remove filler.\nKeep every fact.\n"
    assert first.sha256 == hashlib.sha256(first.text.encode()).hexdigest()
    assert again == first
    assert second.number == 2
    assert store.latest() == second
    assert store.current().text == "Remove filler only."
    assert store.current().sha256 == second.sha256


@pytest.mark.parametrize("text", ["", "  \n\t ", "x" * (MAX_PROMPT_BYTES + 1)])
def test_blank_or_oversized_prompts_are_rejected(tmp_path, text):
    database, _, _ = _prepared(tmp_path)
    store = TranscriptPromptStore(database)

    with pytest.raises(PromptInvalid):
        store.save(text)

    assert store.latest() is None


def test_transcript_without_a_saved_prompt_needs_review_without_a_paid_call(tmp_path):
    database, repository, lecture_id = _prepared(tmp_path)
    _add(repository, tmp_path, "lecture")
    repository.set_manual_assignment("lecture", lecture_id)
    cleaner = CountingCleaner()
    pipeline = TranscriptPipeline(
        database,
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            study_root=tmp_path / "study",
        ),
        TranscriptPromptStore(database),
        cleaner,
    )
    worker = IngestionWorker(repository, pipeline, pipeline, now=lambda: datetime.now(UTC))

    assert worker.run_once()

    assert cleaner.calls == 0
    with database.session() as session:
        job = session.query(IngestionJobModel).one()
        assert job.state == "needs_review"
        assert "Save a transcript cleaning prompt in Settings" in (job.error or "")
    database.close()


def _client(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        )
    )
    return TestClient(app), app


def test_settings_saves_the_prompt_textarea_as_a_new_version(tmp_path):
    client, app = _client(tmp_path)

    page = client.get("/settings").text
    saved = client.post("/settings/transcript-prompt", json={"text": "Keep every fact."})
    unchanged = client.post("/settings/transcript-prompt", json={"text": "Keep every fact."})
    page_after = client.get("/settings").text

    assert "No prompt saved yet" in page and "data-prompt-text" in page
    assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
    assert saved.json()["version"] == 1 and saved.json()["changed"] is True
    assert unchanged.json()["version"] == 1 and unchanged.json()["changed"] is False
    assert "Version 1" in page_after and "Keep every fact." in page_after
    assert TranscriptPromptStore(app.state.database).current().text == "Keep every fact."


def test_settings_rejects_a_blank_prompt(tmp_path):
    client, app = _client(tmp_path)

    response = client.post("/settings/transcript-prompt", json={"text": "   "})

    assert response.status_code == 422
    assert TranscriptPromptStore(app.state.database).latest() is None
