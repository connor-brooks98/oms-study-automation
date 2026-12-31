import json
import logging
from pathlib import Path

import pymupdf

from oms_hub.artifact_writes import (
    ArtifactWriteClaim,
    ArtifactWriteClaimLost,
    ArtifactWriteContended,
    ArtifactWriteCoordinator,
)
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.document_processing.lecture_intake import parse_lecture_source
from oms_hub.domain import LectureKey, StepStatus, V2StepName
from oms_hub.files.atomic import (
    sha256_file,
    verified_atomic_copy,
    verified_atomic_write,
)
from oms_hub.ingestion.domain import (
    StudyRevision,
    UploadKind,
    UploadState,
)
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.ingestion.staging import UploadRejected, decode_utf8_transcript
from oms_hub.llm.domain import CleanResult
from oms_hub.processes import ProcessHeld, checkpoint
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import (
    build_transcript_destination,
    expanded_path,
)
from oms_hub.transcripts.cleaner import TranscriptCleaner
from oms_hub.transcripts.prompt import ApprovedPrompt, PromptSource

logger = logging.getLogger(__name__)


class TranscriptValidationError(RuntimeError):
    pass


def validate_transcript_bytes(payload: bytes, max_bytes: int) -> str:
    if not payload or len(payload) > max_bytes:
        raise TranscriptValidationError("transcript size is invalid")
    prefix = payload[:512].lstrip().lower()
    if prefix.startswith((b"<!doctype html", b"<html")):
        raise TranscriptValidationError("transcript is an HTML response")
    try:
        text = decode_utf8_transcript(payload)
    except UploadRejected as error:
        raise TranscriptValidationError(str(error)) from error
    if not text.strip():
        raise TranscriptValidationError("transcript is empty")
    if _is_data_envelope(text):
        raise TranscriptValidationError("transcript is not plain text")
    return text


class TranscriptPipeline:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        prompt: PromptSource,
        cleaner: TranscriptCleaner,
        artifact_writes: ArtifactWriteCoordinator | None = None,
    ):
        self.settings = settings
        self.prompt = prompt
        self.cleaner = cleaner
        self.repository = IngestionRepository(database)
        self.catalog = CatalogRepository(database)
        # See SlidePipeline: this seam is only for deterministic interleaving
        # tests; production still creates the standard coordinator.
        self.writes = artifact_writes or ArtifactWriteCoordinator(database, settings)

    def process(self, item_id: str) -> StudyRevision:
        item = self.repository.require_item(item_id)
        if item.kind is not UploadKind.TRANSCRIPTS:
            raise ValueError("upload item is not a transcript")
        if item.lecture_id is None:
            raise ValueError("upload item has not been matched to a lecture")
        lecture = self.catalog.get_lecture(item.lecture_id)
        if lecture is None:
            raise ValueError("matched catalog lecture does not exist")

        revision = self.repository.begin_revision(
            item_id,
            expanded_path(self.settings.data_dir) / "artifacts" / "v2" / "transcripts",
        )
        cleaned_path = revision.immutable_derived_path
        if cleaned_path is None:
            raise ValueError("transcript revision has no cleaned destination")
        try:
            self._set_steps(
                revision.lecture_id,
                StepStatus.RUNNING,
                "Validating and cleaning the uploaded transcript",
            )
            payload = item.staged_path.read_bytes()
            if not payload or len(payload) > self.settings.max_upload_file_bytes:
                raise TranscriptValidationError("transcript size is invalid")
            if sha256_file(item.staged_path) != revision.source_sha256:
                raise TranscriptValidationError("staged transcript checksum mismatch")
            source_sha256 = verified_atomic_write(
                payload,
                revision.immutable_source_path,
            )
            if source_sha256 != revision.source_sha256:
                raise TranscriptValidationError("preserved transcript checksum mismatch")
            if revision.immutable_source_path.suffix.casefold() in {".txt", ".md"}:
                extracted = payload
            else:
                document = parse_lecture_source(
                    revision.immutable_source_path,
                    revision.immutable_source_path.parent / "document-assets",
                )
                extracted = "\n\n".join(
                    segment.text for segment in document.segments if segment.text.strip()
                ).encode("utf-8")
            raw_text = validate_transcript_bytes(extracted, self.settings.max_upload_file_bytes)
            verified_atomic_write(
                raw_text.encode("utf-8"), revision.immutable_source_path.parent / "extracted.txt"
            )
            self.catalog.set_step_status(
                revision.lecture_id,
                V2StepName.TRANSCRIPT_VALIDATED,
                StepStatus.COMPLETE,
                "Raw transcript preserved and validated",
            )

            approved_prompt = self.prompt.current()
            checkpoint()
            cleaned_sha256, model_result = self._ensure_cleaned(
                raw_text,
                cleaned_path,
                revision,
                approved_prompt,
            )
            self.catalog.set_step_status(
                revision.lecture_id,
                V2StepName.TRANSCRIPT_CLEANED,
                StepStatus.COMPLETE,
                "Cleaned transcript preserved and validated",
            )
            destination = build_transcript_destination(
                self.settings,
                LectureKey(
                    lecture.subject,
                    lecture.exam_number,
                    lecture.lecture_number,
                    lecture.topic,
                ),
                self.catalog.group_keys(lecture.id),
            )
            revision = self.repository.update_transcript_revision(
                revision.id,
                derived_sha256=cleaned_sha256,
                prompt_sha256=approved_prompt.sha256,
                canonical_derived_path=destination,
            )
            if model_result is not None:
                self.repository.record_study_usage(
                    revision.id,
                    provider=str(model_result.provider),
                    model=model_result.model,
                    request_id=model_result.request_id,
                    input_tokens=model_result.input_tokens,
                    output_tokens=model_result.output_tokens,
                    cost_microusd=model_result.cost_microusd,
                )
            checkpoint()
            with self.writes.claim(revision.lecture_id, "transcript-filing") as claim:
                claim.assert_owned()
                if self.repository.has_other_current_revision(
                    revision.lecture_id,
                    UploadKind.TRANSCRIPTS,
                    revision.id,
                ):
                    self.catalog.set_step_status(
                        revision.lecture_id,
                        V2StepName.TRANSCRIPT_FILED,
                        StepStatus.NEEDS_REVIEW,
                        "A cleaned transcript replacement is ready for approval",
                    )
                    return self.repository.finish_revision(
                        item_id,
                        revision.id,
                        UploadState.NEEDS_REVIEW,
                        current=False,
                        error="transcript replacement awaits approval",
                    )
                backup = None
                if destination.exists():
                    backup = destination.with_name(f".{destination.name}.oms-backup-{revision.id}")
                    if backup.exists():
                        raise TranscriptValidationError(
                            "prior transcript filing recovery backup requires operator review"
                        )
                    claim.assert_owned()
                    verified_atomic_copy(destination, backup)
                copied = False
                try:
                    copied_sha256 = verified_atomic_copy(
                        cleaned_path,
                        destination,
                    )
                    copied = True
                    if copied_sha256 != cleaned_sha256:
                        raise TranscriptValidationError("filed transcript checksum mismatch")
                    claim.assert_owned()
                    if self.repository.has_other_current_revision(
                        revision.lecture_id,
                        UploadKind.TRANSCRIPTS,
                        revision.id,
                    ):
                        backup = self._restore_filed_destination(
                            claim, backup, destination
                        )
                        copied = False
                        self.catalog.set_step_status(
                            revision.lecture_id,
                            V2StepName.TRANSCRIPT_FILED,
                            StepStatus.NEEDS_REVIEW,
                            "A cleaned transcript replacement is ready for approval",
                        )
                        return self.repository.finish_revision(
                            item_id,
                            revision.id,
                            UploadState.NEEDS_REVIEW,
                            current=False,
                            error="transcript replacement awaits approval",
                        )
                    self.catalog.set_step_status(
                        revision.lecture_id,
                        V2StepName.TRANSCRIPT_FILED,
                        StepStatus.COMPLETE,
                        "Cleaned transcript filed in the OMS-II lecture folder",
                    )
                    claim.assert_owned()
                    return self.repository.finish_revision(
                        item_id,
                        revision.id,
                        UploadState.COMPLETE,
                        current=True,
                    )
                except Exception:
                    if copied:
                        backup = self._restore_filed_destination(
                            claim, backup, destination
                        )
                    raise
                finally:
                    try:
                        claim.assert_owned()
                    except ArtifactWriteClaimLost:
                        pass
                    else:
                        if backup is not None:
                            backup.unlink(missing_ok=True)
        except Exception as error:
            if isinstance(error, (ArtifactWriteContended, ArtifactWriteClaimLost, ProcessHeld)):
                raise
            self._set_steps(
                revision.lecture_id,
                StepStatus.NEEDS_REVIEW,
                str(error),
            )
            self.repository.finish_revision(
                item_id,
                revision.id,
                UploadState.NEEDS_REVIEW,
                current=False,
                error=str(error),
                revision_state="failed",
            )
            raise

    @staticmethod
    def _restore_filed_destination(
        claim: ArtifactWriteClaim, backup: Path | None, destination: Path
    ) -> None:
        """Restore only while this writer still owns the canonical destination."""
        claim.assert_owned()
        if backup is not None:
            verified_atomic_copy(backup, destination)
            backup.unlink(missing_ok=True)
        else:
            destination.unlink(missing_ok=True)
        return None

    def _ensure_cleaned(
        self,
        raw_text: str,
        cleaned_path: Path,
        revision: StudyRevision,
        approved_prompt: ApprovedPrompt,
    ) -> tuple[str, CleanResult | None]:
        if (
            cleaned_path.is_file()
            and revision.derived_sha256
            and revision.prompt_sha256 == approved_prompt.sha256
            and sha256_file(cleaned_path) == revision.derived_sha256
        ):
            cleaned_text = cleaned_path.read_text(encoding="utf-8")
            self._validate_cleaned(raw_text, cleaned_text, revision.lecture_id)
            return revision.derived_sha256, None
        if cleaned_path.exists():
            raise TranscriptValidationError(
                "immutable cleaned transcript does not match this prompt"
            )
        result: CleanResult
        revision_cleaner = getattr(self.cleaner, "clean_revision", None)
        if revision_cleaner is not None:
            result = revision_cleaner(raw_text, approved_prompt, revision)
        else:
            result = self.cleaner.clean(
                raw_text, approved_prompt, self._slide_text(revision.lecture_id)
            )
        self._validate_cleaned(raw_text, result.text, revision.lecture_id)
        try:
            cleaned_payload = result.text.encode("utf-8")
        except UnicodeEncodeError as error:
            raise TranscriptValidationError("cleaned transcript is not valid UTF-8") from error
        cleaned_sha256 = verified_atomic_write(
            cleaned_payload,
            cleaned_path,
        )
        return cleaned_sha256, result

    def _slide_text(self, lecture_id: int) -> str:
        """The filed slides' text, which settles misheard terms. Cleaning goes on without it."""
        first_hour = self.catalog.lecture_group(lecture_id)[0].id
        slides = next(
            (
                revision
                for revision in self.repository.list_current_revisions(first_hour)
                if revision.kind is UploadKind.SLIDES
            ),
            None,
        )
        if slides is None or slides.immutable_derived_path is None:
            return ""
        try:
            with pymupdf.open(slides.immutable_derived_path) as document:  # type: ignore[no-untyped-call]
                pages = [page.get_text().strip() for page in document]
        except (OSError, RuntimeError, ValueError):
            logger.warning("The slides of lecture %s could not be read", lecture_id, exc_info=True)
            return ""
        return "\n\n".join(page for page in pages if page)

    def _validate_cleaned(self, raw_text: str, cleaned: str, lecture_id: int) -> None:
        check_cleaned(raw_text, cleaned, self.settings.transcript_max_clean_ratio)
        ratio = len(cleaned) / len(raw_text)
        # A good cleaning of a wordy lecture can be this short, so it is filed as usual.
        if ratio < self.settings.transcript_min_clean_ratio:
            logger.warning(
                "The cleaned transcript of lecture %s is %d%% of the original length",
                lecture_id,
                int(ratio * 100),
            )

    def _set_steps(
        self,
        lecture_id: int,
        status: StepStatus,
        detail: str,
    ) -> None:
        for step in (
            V2StepName.TRANSCRIPT_VALIDATED,
            V2StepName.TRANSCRIPT_CLEANED,
            V2StepName.TRANSCRIPT_FILED,
        ):
            self.catalog.set_step_status(
                lecture_id,
                step,
                status,
                detail,
            )


def check_cleaned(raw_text: str, cleaned: str, max_ratio: float) -> None:
    """Refuse output that cannot be a cleaned transcript, whichever model wrote it."""
    if not cleaned.strip():
        raise TranscriptValidationError("cleaned transcript is empty")
    if cleaned.lstrip().lower().startswith(("<html", "<!doctype")):
        raise TranscriptValidationError("cleaned transcript contains an HTML response")
    if _is_data_envelope(cleaned):
        raise TranscriptValidationError("cleaned transcript contains a data or error envelope")
    try:
        cleaned.encode("utf-8")
    except UnicodeEncodeError as error:
        raise TranscriptValidationError("cleaned transcript is not valid UTF-8") from error
    ratio = len(cleaned) / len(raw_text)
    if ratio > max_ratio:
        raise TranscriptValidationError(
            f"cleaned length ratio {ratio:.2f} is over {max_ratio:.2f}"
        )


def short_transcript_percent(revision: StudyRevision | None, minimum_ratio: float) -> int | None:
    """How much of the original's length the cleaned text kept, when that is under the minimum.

    Worked out from the two saved texts, so nothing about it needs storing.
    """
    if revision is None or revision.immutable_derived_path is None:
        return None
    try:
        raw = (revision.immutable_source_path.parent / "extracted.txt").read_bytes().decode()
        cleaned = revision.immutable_derived_path.read_bytes().decode()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw or len(cleaned) / len(raw) >= minimum_ratio:
        return None
    return int(len(cleaned) / len(raw) * 100)


def _is_data_envelope(text: str) -> bool:
    stripped = text.lstrip()
    if not stripped.startswith(("{", "[")):
        return False
    try:
        value = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    return isinstance(value, (dict, list))
