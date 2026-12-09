import pytest

from oms_hub.db import Database
from oms_hub.llm.repository import LLMSettingsRepository
from oms_hub.models import LLMProviderSettingModel


def _repository(tmp_path, model="gpt-5.2"):
    database = Database(f"sqlite:///{tmp_path / 'hub.db'}")
    database.migrate()
    return database, LLMSettingsRepository(database, default_model=model)


def test_repository_seeds_openai_once_and_keeps_a_saved_model(tmp_path):
    database, repository = _repository(tmp_path)
    repository.set_model("gpt-4.1")

    LLMSettingsRepository(database, default_model="gpt-5.2")

    assert repository.get().model == "gpt-4.1"
    with database.session() as session:
        assert [row.provider for row in session.query(LLMProviderSettingModel)] == ["openai"]


def test_rows_left_by_older_releases_for_other_providers_are_ignored(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'hub.db'}")
    database.migrate()
    with database.session() as session:
        session.add(LLMProviderSettingModel(provider="gemini", model="gemini-3", active=True))

    repository = LLMSettingsRepository(database, default_model="gpt-5.2")

    assert repository.get().model == "gpt-5.2"


def test_test_results_are_recorded_and_cleared_by_a_model_change(tmp_path):
    _, repository = _repository(tmp_path)
    repository.record_test(
        state="failed",
        tested_at="2026-12-07T10:00:00+00:00",
        diagnostic_source="provider_model",
        diagnostic_message="OpenAI rejected the selected model",
        http_status=404,
    )
    assert repository.get().last_test_state == "failed"

    changed = repository.set_model("gpt-5.2-mini")

    assert changed.last_test_state is None and changed.diagnostic_message is None


@pytest.mark.parametrize("model", ["", "   ", "x" * 201])
def test_blank_or_overlong_models_are_rejected(tmp_path, model):
    _, repository = _repository(tmp_path)

    with pytest.raises(ValueError):
        repository.set_model(model)
