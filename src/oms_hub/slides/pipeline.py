from pathlib import Path

from oms_hub.artifact_writes import (
    ArtifactWriteClaim,
    ArtifactWriteClaimLost,
    ArtifactWriteContended,
    ArtifactWriteCoordinator,
)
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.document_processing.domain import ParsedDocument, SourceSnapshot
from oms_hub.document_processing.lecture_intake import (
    CONVERTED_LECTURE_SUFFIXES,
    parse_lecture_source,
    render_reading_pdf,
)
from oms_hub.document_processing.router import ParserMode
from oms_hub.document_processing.shadow import DocumentShadowEvaluator
from oms_hub.domain import LectureKey, StepStatus, V2StepName
from oms_hub.files.atomic import sha256_file, verified_atomic_copy
from oms_hub.files.handle_relative import hardened_promote_with_rollback
from oms_hub.files.office import (
    OfficeConversionError,
    OfficeConverter,
    OfficeTimeoutError,
    OfficeUnavailableError,
)
from oms_hub.files.pdf import validate_pdf
from oms_hub.files.promotion import (
    PromotionCoordinator,
    PromotionRecoveryError,
    PromotionSourceError,
)
from oms_hub.ingestion.domain import (
    StudyRevision,
    UploadKind,
    UploadState,
)
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.processes import ProcessHeld, checkpoint
from oms_hub.progress import SLIDE_PIPELINE_STEPS
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import build_slide_destinations, expanded_path


class SlidePipeline:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        converter: OfficeConverter,
        document_evaluator: DocumentShadowEvaluator | None = None,
        artifact_writes: ArtifactWriteCoordinator | None = None,
    ):
        self.settings = settings
        self.database = database
        # The default remains the durable OS/database coordinator.  Injection
        # is deliberately limited to tests which need deterministic writer
        # interleavings with the real pipeline object.
        self.writes = artifact_writes or ArtifactWriteCoordinator(database, settings)
        self.converter = converter
        self.promotion = PromotionCoordinator()
        self.repository = IngestionRepository(
            database,
            artifact_v2_root=expanded_path(settings.data_dir) / "artifacts" / "v2",
            study_root=expanded_path(settings.study_root),
            icloud_root=(
                expanded_path(settings.icloud_staging_root)
                if settings.icloud_staging_root is not None
                else None
            ),
        )
        self.catalog = CatalogRepository(database)
        self.document_evaluator = document_evaluator
        self.last_document: ParsedDocument | None = None

    def process(self, item_id: str) -> StudyRevision:
        item = self.repository.require_item(item_id)
        if item.kind is not UploadKind.SLIDES:
            raise ValueError("upload item is not lecture material")
        if item.lecture_id is None:
            raise ValueError("upload item has not been matched to a lecture")
        lecture = self.catalog.get_lecture(item.lecture_id)
        if lecture is None:
            raise ValueError("matched catalog lecture does not exist")

        revision = self.repository.begin_revision(
            item_id,
            expanded_path(self.settings.data_dir) / "artifacts" / "v2" / "slides",
        )
        derived = revision.immutable_derived_path
        if derived is None:
            raise ValueError("slide revision has no PDF destination")
        recovering_promotion = revision.state == "promoting"
        try:
            if revision.current:
                with self.writes.claim(revision.lecture_id, "slide-repair") as claim:
                    revision = self._repair_current_revision(
                        item.staged_path, revision, derived, claim
                    )
                    claim.assert_owned()
                    self._mark_promoted(revision.lecture_id)
                    claim.assert_owned()
                    return self.repository.complete_promoted_revision(revision.id, item_id)
            if recovering_promotion:
                with self.writes.claim(revision.lecture_id, "slide-recovery") as claim:
                    revision = self._promote_revision(
                        revision, self._persisted_promotion_pairs(revision, derived), claim
                    )
                    claim.assert_owned()
                    self._mark_promoted(revision.lecture_id)
                    claim.assert_owned()
                    return self.repository.complete_promoted_revision(revision.id, item_id)
            destinations = build_slide_destinations(
                self.settings,
                LectureKey(
                    lecture.subject,
                    lecture.exam_number,
                    lecture.lecture_number,
                    lecture.topic,
                ),
                source_suffix=revision.immutable_source_path.suffix,
            )
            self._set_slide_steps(
                revision.lecture_id,
                StepStatus.RUNNING,
                "Validating and preparing the uploaded lecture material",
            )
            self._preserve_source(
                item.staged_path,
                revision.immutable_source_path,
                revision.source_sha256,
            )
            self._evaluate_document(item.original_filename, revision)
            self.catalog.set_step_status(
                revision.lecture_id,
                V2StepName.SLIDES_VALIDATED,
                StepStatus.COMPLETE,
                "Original lecture material preserved and checksum verified",
            )
            checkpoint()
            derived_sha256 = self._ensure_pdf(
                revision.immutable_source_path,
                derived,
                revision.derived_sha256,
            )
            self.catalog.set_step_status(
                revision.lecture_id,
                V2StepName.PDF_CONVERTED,
                StepStatus.COMPLETE,
                "Converted PDF validated",
            )
            revision = self.repository.update_revision_paths(
                revision.id,
                derived_sha256=derived_sha256,
                canonical_source_path=destinations.source,
                canonical_derived_path=destinations.pdf,
                icloud_path=destinations.icloud_pdf,
            )
            checkpoint()
            with self.writes.claim(revision.lecture_id, "slide-promotion") as claim:
                if self.repository.has_other_current_revision(
                    revision.lecture_id, UploadKind.SLIDES, revision.id
                ):
                    claim.assert_owned()
                    self.catalog.set_step_status(
                        revision.lecture_id,
                        V2StepName.SLIDES_FILED,
                        StepStatus.NEEDS_REVIEW,
                        "A slide replacement is ready for approval",
                    )
                    claim.assert_owned()
                    return self.repository.finish_revision(
                        item_id,
                        revision.id,
                        UploadState.NEEDS_REVIEW,
                        current=False,
                        error="lecture replacement awaits approval",
                    )
                revision = self._promote_revision(
                    revision,
                    [
                        (revision.immutable_source_path, destinations.source),
                        (derived, destinations.pdf),
                        (derived, destinations.icloud_pdf),
                    ],
                    claim,
                )
                claim.assert_owned()
                self._mark_promoted(revision.lecture_id)
                claim.assert_owned()
                return self.repository.complete_promoted_revision(revision.id, item_id)
        except Exception as error:
            if isinstance(error, (ArtifactWriteContended, ArtifactWriteClaimLost, ProcessHeld)):
                raise
            self._mark_failed(revision.lecture_id, str(error))
            revision_state = None
            if isinstance(error, PromotionSourceError):
                revision_state = "failed"
            elif isinstance(error, PromotionRecoveryError):
                revision_state = "promoting"
            elif recovering_promotion:
                stored = self.repository.get_study_revision(revision.id)
                if stored.state in {"proposed", "promoting"}:
                    revision_state = stored.state
            elif isinstance(
                error,
                (
                    OfficeConversionError,
                    OfficeTimeoutError,
                    OfficeUnavailableError,
                ),
            ):
                revision_state = "proposed"
            self.repository.finish_revision(
                item_id,
                revision.id,
                UploadState.FAILED,
                current=False,
                error=str(error),
                revision_state=revision_state,
            )
            raise

    def _evaluate_document(self, title: str, revision: StudyRevision) -> None:
        if (
            self.document_evaluator is None
            or revision.immutable_source_path.suffix.casefold() != ".pptx"
        ):
            return
        snapshot = SourceSnapshot(
            id=f"slide-revision-{revision.id}",
            title=title,
            path=revision.immutable_source_path,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            sha256=revision.source_sha256,
        )
        destination = (
            expanded_path(self.settings.data_dir)
            / "document-processing"
            / "shadow"
            / f"{revision.id}-{revision.source_sha256}.json"
        )
        try:
            result = self.document_evaluator.parse(
                snapshot,
                expanded_path(self.settings.data_dir)
                / "document-processing"
                / "assets"
                / str(revision.id),
                ParserMode(self.settings.document_parser_mode),
            )
            self.last_document = result.document
        except Exception:  # noqa: BLE001 - document analysis must not block filing
            result = None
        if result is None:
            report = self.document_evaluator.exceptional_report(
                revision.source_sha256,
                ParserMode(self.settings.document_parser_mode),
                "document_evaluation_failed",
            )
        else:
            report = result.report
        try:
            self.document_evaluator.write_report(report, destination)
        except Exception:
            return

    def _preserve_source(
        self,
        staged: Path,
        immutable: Path,
        expected_sha256: str,
    ) -> None:
        if sha256_file(staged) != expected_sha256:
            raise ValueError("staged lecture material checksum mismatch")
        if immutable.is_file() and sha256_file(immutable) == expected_sha256:
            return
        copied_sha256 = verified_atomic_copy(staged, immutable)
        if copied_sha256 != expected_sha256:
            raise ValueError("preserved lecture material checksum mismatch")

    def _ensure_pdf(
        self,
        source: Path,
        destination: Path,
        expected_sha256: str | None,
    ) -> str:
        if (
            destination.is_file()
            and expected_sha256
            and sha256_file(destination) == expected_sha256
        ):
            validate_pdf(destination)
            return expected_sha256
        destination.unlink(missing_ok=True)
        if source.suffix.casefold() == ".pdf":
            validate_pdf(source)
            verified_atomic_copy(source, destination)
        elif source.suffix.casefold() in {".pptx", *CONVERTED_LECTURE_SUFFIXES}:
            self.converter.convert(source, destination)
        else:
            self.last_document = parse_lecture_source(
                source, source.parent / "document-assets", require_text=False
            )
            if not self.last_document.segments and not self.last_document.assets:
                raise ValueError("lecture material contains no extractable text or images")
            render_reading_pdf(self.last_document, destination)
        validate_pdf(destination)
        return sha256_file(destination)

    def _promote_revision(
        self,
        revision: StudyRevision,
        pairs: list[tuple[Path, Path]],
        claim: ArtifactWriteClaim,
    ) -> StudyRevision:
        try:
            self._validate_promotion_sources(revision)
        except PromotionSourceError:
            if revision.state == "promoting":
                self.promotion.restore_backups(pairs, revision.id, claim)
            raise
        if revision.state == "promoting":
            recovered = self.promotion.recover(
                pairs,
                revision.id,
                lambda: self._commit_promotion(revision.id, claim),
                lambda: self._reset_promotion(revision.id, claim),
                claim,
            )
            if recovered is not None:
                return recovered
            revision = self.repository.get_study_revision(revision.id)
        claim.assert_owned()
        self.repository.begin_study_promotion(revision.id)
        try:
            return self.promotion.promote(
                pairs,
                revision.id,
                lambda: self._commit_promotion(revision.id, claim),
                claim,
            )
        except PromotionRecoveryError:
            raise
        except Exception:
            self._reset_promotion(revision.id, claim)
            raise

    @staticmethod
    def _validate_promotion_sources(revision: StudyRevision) -> None:
        derived = revision.immutable_derived_path
        try:
            if (
                sha256_file(revision.immutable_source_path) != revision.source_sha256
                or derived is None
                or revision.derived_sha256 is None
                or sha256_file(derived) != revision.derived_sha256
            ):
                raise PromotionSourceError(
                    "immutable promotion source checksum mismatch; upload the file again"
                )
        except OSError as error:
            raise PromotionSourceError(
                "immutable promotion source is unavailable; upload the file again"
            ) from error

    def _repair_current_revision(
        self,
        staged: Path,
        revision: StudyRevision,
        derived: Path,
        claim: ArtifactWriteClaim,
    ) -> StudyRevision:
        if (
            revision.provenance_kind == "imported_derived"
            or self.repository.has_imported_derived_audit(revision.id)
        ):
            return self._repair_imported_derived_revision(revision, claim)
        self._preserve_source(
            staged,
            revision.immutable_source_path,
            revision.source_sha256,
        )
        derived_sha256 = self._ensure_pdf(
            revision.immutable_source_path,
            derived,
            revision.derived_sha256,
        )
        if derived_sha256 != revision.derived_sha256:
            pairs = self._persisted_promotion_pairs(revision, derived)
            revision = self.repository.update_revision_paths(
                revision.id,
                derived_sha256=derived_sha256,
                canonical_source_path=pairs[0][1],
                canonical_derived_path=pairs[1][1],
                icloud_path=pairs[2][1],
            )
        return self.promotion.promote(
            self._persisted_promotion_pairs(revision, derived),
            revision.id,
            lambda: revision,
            claim,
        )

    def _repair_imported_derived_revision(
        self, revision: StudyRevision, claim: ArtifactWriteClaim
    ) -> StudyRevision:
        """Repair only from the audited imported archive, never Office."""
        if (
            revision.import_id is None
            or revision.immutable_derived_path is None
            or not self.repository.imported_derived_audit_matches(
                revision,
                allow_repair_destinations=True,
            )
        ):
            raise PromotionSourceError("imported-derived slide audit is incomplete")
        if revision.derived_sha256 is None:
            raise PromotionSourceError("imported-derived slide audit is invalid")
        archived = revision.immutable_derived_path
        if revision.canonical_derived_path is None or revision.icloud_path is None:
            raise PromotionSourceError("imported-derived slide destinations are incomplete")
        claim.assert_owned()
        if self.settings.icloud_staging_root is None:
            raise PromotionSourceError("imported-derived slide destinations are incomplete")
        try:
            return hardened_promote_with_rollback(
                [
                    (
                        archived,
                        revision.canonical_derived_path,
                        expanded_path(self.settings.study_root),
                        revision.derived_sha256,
                    ),
                    (
                        archived,
                        revision.icloud_path,
                        expanded_path(self.settings.icloud_staging_root),
                        revision.derived_sha256,
                    ),
                ],
                revision.id,
                lambda: revision,
                claim.assert_owned,
            )
        except OSError as error:
            raise PromotionRecoveryError(
                "slide file promotion could not complete"
            ) from error

    def _commit_promotion(self, revision_id: int, claim: ArtifactWriteClaim) -> StudyRevision:
        claim.assert_owned()
        return self.repository.promote_study_revision(revision_id, complete_item=False)

    def _reset_promotion(self, revision_id: int, claim: ArtifactWriteClaim) -> None:
        claim.assert_owned()
        self.repository.reset_study_promotion(revision_id)

    @staticmethod
    def _persisted_promotion_pairs(
        revision: StudyRevision,
        derived: Path,
    ) -> list[tuple[Path, Path]]:
        if (
            revision.canonical_source_path is None
            or revision.canonical_derived_path is None
            or revision.icloud_path is None
        ):
            raise ValueError("promoting slide revision has incomplete canonical paths")
        return [
            (revision.immutable_source_path, revision.canonical_source_path),
            (derived, revision.canonical_derived_path),
            (derived, revision.icloud_path),
        ]

    def _set_slide_steps(
        self,
        lecture_id: int,
        status: StepStatus,
        detail: str,
    ) -> None:
        for step in SLIDE_PIPELINE_STEPS:
            self.catalog.set_step_status(
                lecture_id,
                step,
                status,
                detail,
            )

    def _mark_promoted(self, lecture_id: int) -> None:
        details = {
            V2StepName.SLIDES_VALIDATED: ("Original PowerPoint preserved and checksum verified"),
            V2StepName.PDF_CONVERTED: "Converted PDF validated",
            V2StepName.SLIDES_FILED: "PowerPoint and PDF filed on the NUC",
            V2StepName.ICLOUD_PDF_STAGED: "PDF staged in iCloud",
        }
        for step in SLIDE_PIPELINE_STEPS:
            self.catalog.set_step_status(
                lecture_id,
                step,
                StepStatus.COMPLETE,
                details[step],
            )

    def _mark_failed(self, lecture_id: int, detail: str) -> None:
        for step in SLIDE_PIPELINE_STEPS:
            self.catalog.set_step_status(
                lecture_id,
                step,
                StepStatus.FAILED,
                detail,
            )
