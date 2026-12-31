import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _normalize_hostname(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower().rstrip(".")
    if not normalized:
        return None
    if not re.fullmatch(
        r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
        r"[a-z]{2,63}",
        normalized,
    ):
        raise ValueError(f"{field_name} must be a hostname without a scheme or port")
    return normalized


def _default_data_dir() -> Path:
    # The Hub runs on the Mac mini; its private store, database and logs live here.
    return Path.home() / "Library" / "Application Support" / "OMSStudyHub"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OMS_HUB_", env_file=".env", extra="ignore")

    data_dir: Path = Field(default_factory=_default_data_dir)
    # Empty means <data_dir>/hub.db.
    database_url: str = ""
    timezone: str = "America/New_York"
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = Field(default=8787, ge=1024, le=65535)
    # Reported on /health for diagnostics only; these fields do not change bind,
    # auth, storage, or any other deployment behavior.
    deployment_root: Path | None = None
    build_revision: str | None = Field(default=None, max_length=128)
    build_tree: str | None = Field(default=None, max_length=128)
    public_hostname: str | None = None
    cloudflare_access_issuer: str | None = None
    cloudflare_access_audience: str | None = None
    cloudflare_access_allowed_email: str | None = None
    allow_local_access: bool = True
    # One folder per lecture lives under <Subject>/Exam N (see routing.lecture_folder).
    study_root: Path = Path("~/OMS-II")
    # Course folders whose name differs from the tracker's subject, as JSON:
    # {"EPC": "EPC IV"}.
    course_folders: dict[str, str] = {}
    office_timeout_seconds: int = Field(default=180, ge=30, le=600)
    converter_backend: Literal["soffice", "office2pdf"] = "soffice"
    soffice_path: Path | None = None
    office2pdf_path: Path | None = None
    document_parser_mode: Literal["legacy", "shadow", "anydoc"] = "shadow"
    max_upload_file_bytes: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
    )
    max_upload_batch_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1,
    )
    upload_session_hours: int = Field(default=24, ge=1, le=168)
    # Under the minimum only warns on the lecture's page; over the maximum is refused.
    transcript_min_clean_ratio: float = Field(default=0.60, ge=0.1, le=1.0)
    transcript_max_clean_ratio: float = Field(default=1.25, ge=1.0, le=2.0)
    # Who cleans transcripts. "sonnet" sends the transcript and slide text to Claude through
    # ``claude_path``, and the OpenAI model still cleans any transcript that Claude could not.
    transcript_cleaner: Literal["openai", "sonnet"] = "openai"
    openai_model: str = "gpt-5.2"
    openai_input_usd_per_million: float = Field(default=2.50, ge=0)
    openai_output_usd_per_million: float = Field(default=15.00, ge=0)

    # TrueLearn report matching (boards/local_models.py). The Hub starts a server
    # only when none answers at its URL and both the server and model paths are set.
    embedding_url: str = "http://127.0.0.1:18931"
    judge_url: str = "http://127.0.0.1:18932"
    llama_server_path: Path | None = None
    embedding_model_path: Path | None = None
    judge_model_path: Path | None = None
    # Who picks a report's cards. "sonnet" sends topic names and card text to Claude through
    # ``claude_path``, and Gemma still picks for any question that Claude could not answer.
    report_picker: Literal["gemma", "sonnet"] = "gemma"

    # Lecture decks, ``report_picker`` and ``transcript_cleaner`` ask Claude through this command
    # and its own sign-in (lecture_cards/claude_cli.py). No deck can be built while it is empty.
    claude_path: Path | None = None
    # Folder that holds one folder per course, such as "OMS II" in the owner's Obsidian vault.
    # The note IDs found for each lecture are kept there (lecture_cards/note_ids.py).
    note_id_folder: Path | None = None

    @field_validator("embedding_url", "judge_url")
    @classmethod
    def local_model_on_this_computer(cls, value: str) -> str:
        """Text for a local model must not leave the computer."""
        address = urlsplit(value)
        if (
            address.scheme != "http"
            or address.hostname not in {"127.0.0.1", "localhost", "::1"}
            or address.port is None
            or address.username is not None
        ):
            raise ValueError("a local model URL must be http://127.0.0.1:<port>")
        return value.rstrip("/")

    @field_validator(
        "llama_server_path",
        "embedding_model_path",
        "judge_model_path",
        "claude_path",
        "note_id_folder",
    )
    @classmethod
    def expand_model_path(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value else None

    @field_validator("data_dir")
    @classmethod
    def expand_data_dir(cls, value: Path) -> Path:
        return value.expanduser()

    @model_validator(mode="after")
    def default_database_beside_data(self) -> "Settings":
        if not self.database_url:
            self.database_url = f"sqlite:///{self.data_dir / 'hub.db'}"
        return self

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @field_validator("public_hostname")
    @classmethod
    def normalize_public_hostname(cls, value: str | None) -> str | None:
        return _normalize_hostname(value, "public_hostname")

    @field_validator("cloudflare_access_issuer")
    @classmethod
    def normalize_access_issuer(cls, value: str | None) -> str | None:
        if not value:
            return None
        normalized = value.strip().rstrip("/")
        if not re.fullmatch(
            r"https://[a-z0-9][a-z0-9-]*\.cloudflareaccess\.com",
            normalized,
            flags=re.IGNORECASE,
        ):
            raise ValueError("Cloudflare Access issuer must be the HTTPS team domain")
        return normalized


@lru_cache
def get_settings() -> Settings:
    return Settings()
