"""The transcript cleaning prompt, edited in Settings and kept as numbered versions.

Saving the prompt is the owner's approval of it: the newest saved version cleans
new transcripts, and each cleaned revision records that version's sha256.
Until a prompt has been saved, cleaning stops for review instead of calling the
model with an unreviewed prompt.
"""

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from sqlalchemy import select

from oms_hub.models import TranscriptPromptVersionModel

if TYPE_CHECKING:
    from oms_hub.db import Database

MAX_PROMPT_BYTES = 64 * 1024
STARTER_PROMPT = """# Transcript Cleaning

Remove verbal filler and false starts. Correct obvious transcription errors,
especially medical terminology, only when the intended wording is clear from
context. Add readable paragraphs and headings while preserving every
substantive fact, qualification, example, caution, and question.
"""


class PromptError(RuntimeError):
    pass


class PromptInvalid(PromptError):
    pass


class PromptNotApproved(PromptError):
    pass


@dataclass(frozen=True, slots=True)
class ApprovedPrompt:
    text: str
    sha256: str


@dataclass(frozen=True, slots=True)
class PromptVersion:
    number: int
    text: str
    sha256: str
    created_at: str


class PromptSource(Protocol):
    def current(self) -> ApprovedPrompt: ...


def normalized_prompt(text: str) -> str:
    """Textareas submit CRLF; store one line-ending form so versions compare."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        raise PromptInvalid("Transcript cleaning prompt is empty")
    if len(normalized.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise PromptInvalid("Transcript cleaning prompt is larger than 64 KB")
    return normalized


class TranscriptPromptStore:
    def __init__(self, database: "Database") -> None:
        self.database = database

    def latest(self) -> PromptVersion | None:
        with self.database.session() as session:
            row = session.scalar(
                select(TranscriptPromptVersionModel)
                .order_by(TranscriptPromptVersionModel.id.desc())
                .limit(1)
            )
            return None if row is None else _version(row)

    def current(self) -> ApprovedPrompt:
        latest = self.latest()
        if latest is None:
            raise PromptNotApproved(
                "Save a transcript cleaning prompt in Settings, then restart this transcript"
            )
        return ApprovedPrompt(latest.text, latest.sha256)

    def save(self, text: str) -> PromptVersion:
        """Store ``text`` as the next version unless it matches the newest one."""
        normalized = normalized_prompt(text)
        sha256 = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        with self.database.session() as session:
            newest = session.scalar(
                select(TranscriptPromptVersionModel)
                .order_by(TranscriptPromptVersionModel.id.desc())
                .limit(1)
            )
            if newest is not None and newest.sha256 == sha256:
                return _version(newest)
            row = TranscriptPromptVersionModel(text=normalized, sha256=sha256)
            session.add(row)
            session.flush()
            return _version(row)


def _version(row: TranscriptPromptVersionModel) -> PromptVersion:
    return PromptVersion(row.id, row.text, row.sha256, row.created_at)
