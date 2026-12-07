from datetime import UTC, datetime

from sqlalchemy import ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Base(DeclarativeBase):
    pass


class ProcessControlModel(Base):
    """User holds and history visibility; the original job remains authoritative."""

    __tablename__ = "process_controls"
    family: Mapped[str] = mapped_column(String(20), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(320))
    requested_action: Mapped[str | None] = mapped_column(String(20), nullable=True)
    acknowledged_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    hidden_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    events_json: Mapped[str] = mapped_column(Text, default="[]")
    updated_at: Mapped[str] = mapped_column(String(40), default=utc_now, onupdate=utc_now)


class SchemaVersionModel(Base):
    __tablename__ = "schema_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int]
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )


class LectureModel(Base):
    __tablename__ = "lectures"
    __table_args__ = (
        UniqueConstraint("subject", "exam_number", "lecture_number"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(String(100))
    exam_number: Mapped[int]
    lecture_number: Mapped[int]
    topic: Mapped[str] = mapped_column(String(300))
    lecturer: Mapped[str] = mapped_column(String(300), default="")
    exam_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    scheduled_start_utc: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )
    campus: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )
    steps: Mapped[list["LectureStepModel"]] = relationship(
        back_populates="lecture",
        cascade="all, delete-orphan",
        order_by="LectureStepModel.id",
    )
    passes: Mapped[list["LecturePassModel"]] = relationship(
        back_populates="lecture",
        cascade="all, delete-orphan",
        order_by="LecturePassModel.position",
    )


class LectureStepModel(Base):
    __tablename__ = "lecture_steps"
    __table_args__ = (UniqueConstraint("lecture_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id"))
    name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(30))
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )
    lecture: Mapped[LectureModel] = relationship(back_populates="steps")


class LecturePassModel(Base):
    __tablename__ = "lecture_passes"
    __table_args__ = (UniqueConstraint("lecture_id", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id"))
    position: Mapped[int]
    completed_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    resource: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )
    lecture: Mapped[LectureModel] = relationship(back_populates="passes")


class LecturePassResourceModel(Base):
    __tablename__ = "lecture_pass_resources"
    __table_args__ = (UniqueConstraint("name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100, collation="NOCASE"))
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)


class ImportIssueModel(Base):
    __tablename__ = "import_issues"

    id: Mapped[int] = mapped_column(primary_key=True)
    sheet: Mapped[str] = mapped_column(String(150))
    row_number: Mapped[int]
    message: Mapped[str] = mapped_column(Text)
    raw_values: Mapped[str] = mapped_column(Text)


class ImportRunModel(Base):
    __tablename__ = "import_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    source_name: Mapped[str] = mapped_column(String(300))
    imported_at: Mapped[str] = mapped_column(String(40), default=utc_now)


class UploadBatchModel(Base):
    __tablename__ = "upload_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(30), default="uploading")
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )


class UploadItemModel(Base):
    __tablename__ = "upload_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    batch_id: Mapped[str] = mapped_column(ForeignKey("upload_batches.id"))
    kind: Mapped[str] = mapped_column(String(20))
    original_filename: Mapped[str] = mapped_column(String(500))
    staged_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    state: Mapped[str] = mapped_column(String(30), default="matching")
    lecture_id: Mapped[int | None] = mapped_column(
        ForeignKey("lectures.id"),
        nullable=True,
    )
    confidence: Mapped[float] = mapped_column(default=0.0)
    evidence_json: Mapped[str] = mapped_column(Text, default="[]")
    manual_assignment: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )


class StudyRevisionModel(Base):
    __tablename__ = "study_revisions"
    __table_args__ = (
        UniqueConstraint("upload_item_id"),
        UniqueConstraint("lecture_id", "kind", "source_sha256"),
        Index(
            "uq_study_revisions_current_lecture_kind",
            "lecture_id",
            "kind",
            unique=True,
            sqlite_where=text("current = 1"),
        ),
        Index(
            "uq_study_revisions_transcript_cleaning_lecture",
            "lecture_id",
            unique=True,
            sqlite_where=text("kind='transcripts' AND state='cleaning'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_item_id: Mapped[str] = mapped_column(ForeignKey("upload_items.id"))
    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id"))
    kind: Mapped[str] = mapped_column(String(20))
    source_sha256: Mapped[str] = mapped_column(String(64))
    immutable_source_path: Mapped[str] = mapped_column(Text)
    derived_sha256: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    immutable_derived_path: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    canonical_source_path: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    canonical_derived_path: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    icloud_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_sha256: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    # ``llm_cleaned`` is deliberately the compatibility value: historical
    # revisions were produced by the cleaning pipeline.  Imports never claim
    # that provenance.
    provenance_kind: Mapped[str] = mapped_column(
        String(40), default="llm_cleaned", server_default="llm_cleaned"
    )
    # Historical id of the retired existing-artifact import audit (dropped in
    # schema v43). Kept as plain data; nothing references it any more.
    import_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    state: Mapped[str] = mapped_column(String(30), default="proposed")
    current: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    promoted_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class StudyUsageModel(Base):
    __tablename__ = "study_usage"

    id: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("study_revisions.id"),
        unique=True,
    )
    provider: Mapped[str] = mapped_column(
        String(30),
        default="openai",
        server_default="openai",
    )
    model: Mapped[str] = mapped_column(String(100))
    request_id: Mapped[str] = mapped_column(String(200))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_microusd: Mapped[int]
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)


class LLMProviderSettingModel(Base):
    __tablename__ = "llm_provider_settings"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    model: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(default=False)
    last_test_state: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )
    last_tested_at: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )
    diagnostic_source: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )
    diagnostic_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    http_status: Mapped[int | None] = mapped_column(nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )


class LLMTaskAssignmentModel(Base):
    __tablename__ = "llm_task_assignments"

    task: Mapped[str] = mapped_column(String(30), primary_key=True)
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str] = mapped_column(String(200))
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )


class IngestionJobModel(Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (UniqueConstraint("upload_item_id", "action"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    upload_item_id: Mapped[str] = mapped_column(ForeignKey("upload_items.id"))
    action: Mapped[str] = mapped_column(String(30))
    backend: Mapped[str] = mapped_column(
        String(30), default="legacy_api", server_default="legacy_api"
    )
    state: Mapped[str] = mapped_column(String(30), default="queued")
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    updated_at: Mapped[str] = mapped_column(
        String(40),
        default=utc_now,
        onupdate=utc_now,
    )


class StudyPromptSettingModel(Base):
    __tablename__ = "study_prompt_settings"

    kind: Mapped[str] = mapped_column(String(30), primary_key=True)
    path: Mapped[str] = mapped_column(Text, default="")
    last_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_modified_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(40), default=utc_now, onupdate=utc_now)


class LectureArtifactWriteClaimModel(Base):
    __tablename__ = "lecture_artifact_write_claims"

    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id"), primary_key=True)
    owner: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str] = mapped_column(String(100))
    acquired_at: Mapped[str] = mapped_column(String(40), default=utc_now)


