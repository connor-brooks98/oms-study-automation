"""Level 1 Hub tables (spec §3, with the plan's ``boards_`` prefix and deviations)."""

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from oms_hub.models import Base

# Question banks a block can come from, with their display names. AnKing tags
# question IDs only for TrueLearn/COMBANK and UWorld; its Step 1 AMBOSS tags are
# article IDs, so AMBOSS QIDs are logged without AnKing matches.
PROVIDER_NAMES = {"truelearn": "TrueLearn", "uworld": "UWorld", "amboss": "AMBOSS"}
PROVIDERS = tuple(PROVIDER_NAMES)
TIMING_MODES = ("timed", "untimed")
SELECTION_MODES = ("targeted", "mixed")
PASS_TYPES = ("first_pass", "repeat", "mixed")
REVIEW_STATUSES = ("not_reviewed", "in_review", "reviewed")
RULE_STATUSES = ("provisional", "verified")
ERROR_TYPES = ("knowledge", "reasoning", "test_taking")
QUEUE_STATUSES = ("pending_approval", "approved", "synced", "skipped", "already_active")
CAPACITY_FLAGS = ("light", "normal", "heavy", "exam")


def _one_of(column: str, values: tuple[str, ...], name: str) -> CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name)


class RequirementWeekModel(Base):
    __tablename__ = "boards_requirement_week"
    __table_args__ = (
        _one_of("required_mode", TIMING_MODES, "ck_boards_week_mode"),
        _one_of("rule_status", RULE_STATUSES, "ck_boards_week_status"),
        CheckConstraint("min_questions > 0", name="ck_boards_week_min"),
        CheckConstraint("end_date >= start_date", name="ck_boards_week_dates"),
    )

    week_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    week_number: Mapped[int] = mapped_column(unique=True)
    start_date: Mapped[str] = mapped_column(String(10))
    end_date: Mapped[str] = mapped_column(String(10))
    deadline_at: Mapped[str] = mapped_column(String(40))
    min_questions: Mapped[int]
    min_truelearn_pct: Mapped[float] = mapped_column(default=0.50, server_default=text("0.50"))
    completion_pct: Mapped[float] = mapped_column(default=0.90, server_default=text("0.90"))
    required_mode: Mapped[str] = mapped_column(String(10))
    video_required: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    video_completed: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    rule_status: Mapped[str] = mapped_column(
        String(12), default="provisional", server_default=text("'provisional'")
    )
    rule_version: Mapped[str] = mapped_column(
        String(40), default="2026-11-13-draft", server_default=text("'2026-11-13-draft'")
    )


class QuestionBlockModel(Base):
    __tablename__ = "boards_question_block"
    __table_args__ = (
        _one_of("provider", PROVIDERS, "ck_boards_block_provider"),
        _one_of("timing_mode", TIMING_MODES, "ck_boards_block_timing"),
        _one_of("selection_mode", SELECTION_MODES, "ck_boards_block_selection"),
        _one_of("pass_type", PASS_TYPES, "ck_boards_block_pass"),
        _one_of("review_status", REVIEW_STATUSES, "ck_boards_block_review"),
        CheckConstraint("attempted > 0", name="ck_boards_block_attempted"),
        CheckConstraint("correct >= 0 AND correct <= attempted", name="ck_boards_block_correct"),
        Index("ix_boards_block_week_deleted", "week_id", "deleted_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    completed_at: Mapped[str] = mapped_column(String(20))
    week_id: Mapped[str | None] = mapped_column(
        ForeignKey("boards_requirement_week.week_id"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(10))
    attempted: Mapped[int]
    correct: Mapped[int]
    timing_mode: Mapped[str] = mapped_column(String(10))
    selection_mode: Mapped[str] = mapped_column(String(10))
    pass_type: Mapped[str] = mapped_column(
        String(12), default="first_pass", server_default=text("'first_pass'")
    )
    block_topic: Mapped[str | None] = mapped_column(String(80), nullable=True)
    review_status: Mapped[str] = mapped_column(
        String(14), default="not_reviewed", server_default=text("'not_reviewed'")
    )
    counts_toward_dosys: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    duration_min: Mapped[int | None] = mapped_column(nullable=True)
    external_test_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deleted_at: Mapped[str | None] = mapped_column(String(20), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(20))


class MissedQuestionModel(Base):
    __tablename__ = "boards_missed_question"
    __table_args__ = (
        _one_of("provider", PROVIDERS, "ck_boards_missed_provider"),
        CheckConstraint(
            "error_type IS NULL OR error_type IN ('knowledge', 'reasoning', 'test_taking')",
            name="ck_boards_missed_error",
        ),
        UniqueConstraint("block_id", "raw_qid", name="uq_boards_missed_block_qid"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    block_id: Mapped[str] = mapped_column(
        ForeignKey("boards_question_block.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(String(10))
    raw_qid: Mapped[str] = mapped_column(String(32))
    system_tag: Mapped[str] = mapped_column(
        String(40), default="Unknown", server_default=text("'Unknown'")
    )
    discipline_tag: Mapped[str] = mapped_column(
        String(40), default="Unknown", server_default=text("'Unknown'")
    )
    is_omm: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    error_type: Mapped[str | None] = mapped_column(String(12), nullable=True)
    error_subtype: Mapped[str | None] = mapped_column(String(40), nullable=True)
    takeaway: Mapped[str | None] = mapped_column(String(220), nullable=True)
    created_at: Mapped[str] = mapped_column(String(20))


class AnkingQidIndexModel(Base):
    __tablename__ = "boards_anking_qid_index"
    __table_args__ = (_one_of("provider", PROVIDERS, "ck_boards_anking_provider"),)

    provider: Mapped[str] = mapped_column(String(10), primary_key=True)
    raw_qid: Mapped[str] = mapped_column(String(32), primary_key=True)
    note_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    card_preview: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source_tag: Mapped[str] = mapped_column(String(300))
    snapshot_date: Mapped[str] = mapped_column(String(10))


class AnkiQueueItemModel(Base):
    __tablename__ = "boards_anki_queue_item"
    __table_args__ = (
        _one_of("status", QUEUE_STATUSES, "ck_boards_queue_status"),
        Index("ix_boards_queue_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    missed_q_id: Mapped[str | None] = mapped_column(
        ForeignKey("boards_missed_question.id", ondelete="SET NULL"), nullable=True
    )
    note_id: Mapped[int]
    status: Mapped[str] = mapped_column(
        String(20), default="pending_approval", server_default=text("'pending_approval'")
    )
    approved_at: Mapped[str | None] = mapped_column(String(20), nullable=True)
    synced_at: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sync_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[str] = mapped_column(String(20))


class BoardsConfigModel(Base):
    __tablename__ = "boards_schedule_config"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(200))
    updated_at: Mapped[str] = mapped_column(String(20))


class SchoolEventModel(Base):
    __tablename__ = "boards_school_event_snapshot"
    __table_args__ = (_one_of("capacity_flag", CAPACITY_FLAGS, "ck_boards_event_capacity"),)

    external_id: Mapped[str] = mapped_column(String(60), primary_key=True)
    source: Mapped[str] = mapped_column(
        String(20), default="manual", server_default=text("'manual'")
    )
    title: Mapped[str] = mapped_column(String(120))
    event_date: Mapped[str] = mapped_column(String(10))
    capacity_flag: Mapped[str] = mapped_column(
        String(8), default="heavy", server_default=text("'heavy'")
    )
    manual_override: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    last_seen_at: Mapped[str] = mapped_column(String(20))


BOARDS_MODELS = (
    RequirementWeekModel,
    QuestionBlockModel,
    MissedQuestionModel,
    AnkingQidIndexModel,
    AnkiQueueItemModel,
    BoardsConfigModel,
    SchoolEventModel,
)
