"""Settings keeps one OpenAI key and model; other providers and task routing are gone."""

import logging
from dataclasses import dataclass

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.llm.domain import (
    DiagnosticSource,
    LLMRequestError,
    ProviderConnection,
    ProviderName,
)
from oms_hub.llm.openai import OpenAIProvider
from oms_hub.web import settings_routes


class MemorySecrets:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


@dataclass
class ConnectionProvider:
    error: LLMRequestError | None = None
    name: ProviderName = ProviderName.OPENAI

    def clean(self, raw_text, prompt, *, slides="", api_key, model):
        raise NotImplementedError

    def test_connection(self, api_key, model):
        if self.error is not None:
            raise self.error
        return ProviderConnection(self.name, model, "provider-request")

    def list_models(self, api_key):
        raise NotImplementedError


@pytest.fixture(autouse=True)
def _clear_model_cache():
    settings_routes._model_cache.clear()
    yield
    settings_routes._model_cache.clear()


def prepared_client(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        allow_local_access=True,
    )
    app = create_app(settings)
    secrets = MemorySecrets()
    app.state.secrets = secrets
    app.state.llm_service.secrets = secrets
    app.state.llm_service.provider = ConnectionProvider()
    return TestClient(app), app, secrets


def test_settings_page_has_exactly_openai_prompt_and_tracker_sections(tmp_path):
    client, _, _ = prepared_client(tmp_path)

    page = client.get("/settings").text

    for heading in ("OpenAI", "Transcript cleaning prompt", "Lecture exam tracker"):
        assert heading in page
    for retired in (
        "Gemini",
        "Anthropic",
        "OpenRouter",
        "Task Assignments",
        "ChatGPT",
        "Codex",
        "Voyage",
        "Clinical Notebook",
        "ExtendLM",
        "Remote Access",
    ):
        assert retired not in page
    assert page.count("data-credential-input") == 1
    assert '<script src="/static/settings.js' in page


def test_credential_is_saved_and_blank_retains_existing(tmp_path):
    client, _, secrets = prepared_client(tmp_path)

    saved = client.post("/settings/openai/credential", json={"credential": "openai-secret"})
    retained = client.post("/settings/openai/credential", json={"credential": "   "})

    assert saved.json() == {"configured": True}
    assert retained.json() == {"configured": True}
    assert secrets.values == {"openai-api-key": "openai-secret"}
    assert saved.headers["cache-control"] == "no-store"


def test_model_change_applies_without_restart_and_clears_old_diagnostics(tmp_path):
    client, app, secrets = prepared_client(tmp_path)
    secrets.set("openai-api-key", "openai-secret")
    app.state.llm_service.provider = ConnectionProvider(
        LLMRequestError(
            "OpenAI rejected the selected model",
            source=DiagnosticSource.MODEL,
            http_status=404,
        )
    )
    failed = client.post("/settings/openai/test")

    saved = client.post("/settings/openai/model", json={"model": " gpt-5.2-mini "})
    blank = client.post("/settings/openai/model", json={"model": "  "})

    assert failed.json()["state"] == "failed"
    assert saved.json() == {"model": "gpt-5.2-mini"}
    assert blank.status_code == 422
    preference = app.state.llm_settings.get()
    assert preference.model == "gpt-5.2-mini"
    assert preference.last_test_state is None and preference.diagnostic_message is None


def test_connection_test_reports_connected_with_safe_metadata(tmp_path):
    client, _, secrets = prepared_client(tmp_path)
    secrets.set("openai-api-key", "openai-secret")

    response = client.post("/settings/openai/test")

    payload = response.json()
    assert payload["state"] == "connected"
    assert payload["provider_request_id"] == "provider-request"
    assert payload["diagnostic"] is None
    assert "openai-secret" not in response.text


def test_connection_test_without_a_key_names_the_fix(tmp_path):
    client, _, _ = prepared_client(tmp_path)

    payload = client.post("/settings/openai/test").json()

    assert payload["state"] == "failed"
    assert payload["diagnostic"]["source"] == "provider_authentication"
    assert payload["diagnostic"]["message"] == "OpenAI credential is not configured"


def test_credential_never_returns_in_html_json_or_logs(tmp_path, caplog):
    client, app, _ = prepared_client(tmp_path)
    sentinel = "sentinel-private-credential"
    saved = client.post("/settings/openai/credential", json={"credential": sentinel})
    app.state.llm_service.provider = ConnectionProvider(
        LLMRequestError(
            "OpenAI rejected the credential",
            source=DiagnosticSource.AUTHENTICATION,
            http_status=401,
        )
    )

    with caplog.at_level(logging.INFO):
        tested = client.post("/settings/openai/test")
    page = client.get("/settings")

    for text in (saved.text, tested.text, page.text, caplog.text):
        assert sentinel not in text


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("post", "/settings/ai/gemini/credential"),
        ("post", "/settings/ai/openai/credential"),
        ("put", "/api/settings/task-assignments/transcripts"),
        ("get", "/api/settings/providers/anthropic/models"),
    ],
)
def test_retired_provider_and_assignment_routes_are_gone(tmp_path, method, url):
    client, _, _ = prepared_client(tmp_path)

    response = client.get(url) if method == "get" else getattr(client, method)(url, json={})

    assert response.status_code in {404, 405}


def test_models_endpoint_returns_fallback_when_key_missing(tmp_path):
    client, _, _ = prepared_client(tmp_path)

    response = client.get("/api/settings/openai/models")

    assert response.json()["source"] == "fallback"
    assert response.json()["models"]
    assert response.headers["cache-control"] == "no-store"


@respx.mock
def test_models_endpoint_returns_live_models_and_caches_second_call(tmp_path):
    client, app, secrets = prepared_client(tmp_path)
    app.state.llm_service.provider = OpenAIProvider()
    secrets.set("openai-api-key", "sentinel-secret")
    route = respx.get("https://api.openai.com/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "gpt-4.1"}, {"id": "gpt-5.2"}]})
    )

    first = client.get("/api/settings/openai/models")
    second = client.get("/api/settings/openai/models")

    assert first.json() == {"models": ["gpt-4.1", "gpt-5.2"], "source": "live"}
    assert second.json() == first.json()
    assert route.calls.call_count == 1
    assert "sentinel-secret" not in first.text


@respx.mock
def test_models_endpoint_falls_back_when_the_request_fails(tmp_path):
    client, app, secrets = prepared_client(tmp_path)
    app.state.llm_service.provider = OpenAIProvider()
    secrets.set("openai-api-key", "sentinel-secret")
    respx.get("https://api.openai.com/v1/models").mock(
        return_value=httpx.Response(
            401, json={"error": {"message": "invalid api key: sentinel-secret"}}
        )
    )

    response = client.get("/api/settings/openai/models")

    assert response.json()["source"] == "fallback"
    assert "sentinel-secret" not in response.text
