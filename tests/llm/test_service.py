from dataclasses import dataclass, field

import pytest

from oms_hub.db import Database
from oms_hub.llm.domain import (
    CleanResult,
    DiagnosticSource,
    LLMRequestError,
    ProviderConnection,
    ProviderName,
)
from oms_hub.llm.repository import LLMSettingsRepository
from oms_hub.llm.service import LLMService
from oms_hub.transcripts.prompt import ApprovedPrompt


class MemorySecrets:
    def __init__(self, values):
        self.values = values

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


class UnavailableSecrets(MemorySecrets):
    def get(self, key):
        raise RuntimeError("keychain is locked")


@dataclass
class StubProvider:
    name: ProviderName = ProviderName.OPENAI
    calls: list[tuple[str, str]] = field(default_factory=list)

    def clean(self, raw_text, prompt, *, slides="", api_key, model):
        self.calls.append((api_key, model))
        return CleanResult(f"clean:{raw_text}", self.name, model, "request", 10, 5, 0)

    def test_connection(self, api_key, model):
        return ProviderConnection(self.name, model, "test-request")

    def list_models(self, api_key):
        return ("gpt-5.2",)


def prepared_service(tmp_path, secrets=None):
    database = Database(f"sqlite:///{tmp_path / 'hub.db'}")
    database.migrate()
    settings = LLMSettingsRepository(database, default_model="gpt-5.2")
    provider = StubProvider()
    service = LLMService(
        settings, secrets or MemorySecrets({"openai-api-key": "openai-secret"}), provider
    )
    return settings, service, provider


def test_clean_reads_the_current_model_and_key_for_each_call(tmp_path):
    settings, service, provider = prepared_service(tmp_path)
    prompt = ApprovedPrompt("Prompt", "a" * 64)

    first = service.clean("raw", prompt)
    settings.set_model("gpt-5.2-mini")
    service.save_credential("rotated-secret")
    second = service.clean("raw", prompt)

    assert first.text == "clean:raw" and first.model == "gpt-5.2"
    assert provider.calls == [("openai-secret", "gpt-5.2"), ("rotated-secret", "gpt-5.2-mini")]
    assert second.provider is ProviderName.OPENAI


def test_missing_credential_is_an_authentication_diagnostic(tmp_path):
    _, service, provider = prepared_service(tmp_path, MemorySecrets({}))

    with pytest.raises(LLMRequestError) as raised:
        service.clean("raw", ApprovedPrompt("Prompt", "a" * 64))

    assert raised.value.source is DiagnosticSource.AUTHENTICATION
    assert str(raised.value) == "OpenAI credential is not configured"
    assert provider.calls == []


def test_configured_status_fails_closed_when_the_keychain_is_unavailable(tmp_path):
    _, service, _ = prepared_service(tmp_path, UnavailableSecrets({}))

    assert service.credential_configured() is False


def test_connection_test_uses_the_saved_model(tmp_path):
    settings, service, _ = prepared_service(tmp_path)
    settings.set_model("gpt-4.1")

    assert service.test_connection().model == "gpt-4.1"
