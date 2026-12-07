from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.study_generation.domain import PromptKind
from oms_hub.study_generation.repository import GenerationRepository


def prepared_client(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        )
    )
    return TestClient(app), app


def test_saved_transcript_prompt_path_overrides_configured_fallback(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'hub.db'}"
    database = Database(database_url)
    database.migrate()
    saved = tmp_path / "Moved Transcript Prompt.md"
    fallback = tmp_path / "Old Transcript Prompt.md"
    GenerationRepository(database).set_prompt_path(
        PromptKind.TRANSCRIPT,
        str(saved),
    )

    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            database_url=database_url,
            transcript_prompt_path=fallback,
        )
    )

    assert app.state.transcript_prompt.path == saved


def test_configured_transcript_prompt_path_remains_startup_fallback(tmp_path):
    fallback = tmp_path / "Configured Transcript Prompt.md"

    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            transcript_prompt_path=fallback,
        )
    )

    assert app.state.transcript_prompt.path == fallback


class FakePromptPathPicker:
    def __init__(self, selected):
        self.selected = selected

    def select(self):
        return self.selected


class FakePromptDirectoryPicker:
    def __init__(self, selected):
        self.selected = selected

    def select_directory(self):
        return self.selected


