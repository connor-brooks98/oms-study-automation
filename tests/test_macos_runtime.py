"""The Study Hub runs on the Mac mini (owner, Dec 6 2026: hosting moved from the NUC)."""

import plistlib
import re
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend

from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.security.secret_store import KeyringSecretStore

ROOT = Path(__file__).resolve().parents[1]
LAUNCH_AGENT = ROOT / "deploy" / "macos" / "com.omsstudy.hub.plist"


def test_macos_defaults_live_under_application_support(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    support = tmp_path / "Library" / "Application Support" / "OMSStudyHub"

    settings = Settings(_env_file=None)

    assert settings.data_dir == support
    assert settings.database_url == f"sqlite:///{support / 'hub.db'}"
    assert settings.study_root == Path("~/OMS-II")


def test_the_default_database_opens_despite_the_space_in_its_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = Settings(_env_file=None)
    settings.data_dir.mkdir(parents=True)

    database = Database(settings.database_url)
    try:
        database.migrate()
    finally:
        database.close()

    assert (settings.data_dir / "hub.db").is_file()


def test_a_configured_data_dir_carries_the_database_with_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    settings = Settings(_env_file=None, data_dir="~/hub-data")

    assert settings.data_dir == tmp_path / "hub-data"
    assert settings.database_url == f"sqlite:///{tmp_path / 'hub-data' / 'hub.db'}"


def test_an_explicit_database_url_is_kept(tmp_path):
    url = f"sqlite:///{tmp_path / 'other.db'}"

    assert Settings(_env_file=None, database_url=url).database_url == url


class _MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.values:
            raise keyring.errors.PasswordDeleteError(username)
        del self.values[(service, username)]


@pytest.fixture
def memory_keyring():
    previous = keyring.get_keyring()
    backend = _MemoryKeyring()
    keyring.set_keyring(backend)
    try:
        yield backend
    finally:
        keyring.set_keyring(previous)


def test_keyring_secret_store_round_trips_with_fake_backend(memory_keyring):
    store = KeyringSecretStore()

    store.set("openai-api-key", "sk-test")
    assert memory_keyring.values == {("OMSStudyHub", "openai-api-key"): "sk-test"}
    assert store.get("openai-api-key") == "sk-test"

    store.delete("openai-api-key")
    store.delete("openai-api-key")
    assert store.get("openai-api-key") is None


def test_launch_agent_plist_is_valid():
    agent = plistlib.loads(LAUNCH_AGENT.read_bytes())

    assert agent["Label"] == "com.omsstudy.hub"
    assert agent["ProgramArguments"][-1] == "serve"
    assert agent["ProgramArguments"][0].endswith("/.venv/bin/oms-hub")
    assert agent["RunAtLoad"] is True
    assert agent["KeepAlive"] is True
    # The Hub reads .env from its working directory.
    assert agent["WorkingDirectory"] == "@HUB_ROOT@"
    assert agent["StandardErrorPath"].startswith("@HOME@/Library/Logs/OMSStudyHub/")
    assert "/opt/homebrew/bin" in agent["EnvironmentVariables"]["PATH"].split(":")


def test_cloudflared_example_routes_only_to_the_loopback_hub():
    example = (ROOT / "deploy" / "macos" / "cloudflared-config.example.yml").read_text()

    assert "service: http://127.0.0.1:8787" in example
    assert "service: http_status:404" in example


def test_env_example_names_only_real_settings():
    example = (ROOT / ".env.example").read_text()
    named = set(re.findall(r"^#?\s*(OMS_HUB_[A-Z0-9_]+)=", example, re.MULTILINE))
    known = {f"OMS_HUB_{name.upper()}" for name in Settings.model_fields}

    assert named <= known
    assert "OMS_HUB_STUDY_ROOT" in named
