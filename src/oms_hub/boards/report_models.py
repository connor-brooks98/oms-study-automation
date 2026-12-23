"""Tables for TrueLearn reports and the AnKing notes matched to their misses.

Only the topic of a missed question is kept: never its stem, answers or the PDF.
"""

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from oms_hub.models import Base

REPORT_STATUSES = ("matching", "ready", "failed")
MATCH_LEVELS = ("green", "orange", "red")
REPORT_KINDS = ("truelearn", "practice")
DECISIONS = ("good", "bad")


def _one_of(column: str, values: tuple[str, ...], name: str) -> CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name)


class TrueLearnReportModel(Base):
    __tablename__ = "boards_truelearn_report"
    __table_args__ = (
        _one_of("status", REPORT_STATUSES, "ck_boards_report_status"),
        _one_of("kind", REPORT_KINDS, "ck_boards_report_kind"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(
        String(9), default="truelearn", server_default=text("'truelearn'")
    )
    title: Mapped[str] = mapped_column(String(200))
    completed_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    question_count: Mapped[int]
    status: Mapped[str] = mapped_column(
        String(8), default="matching", server_default=text("'matching'")
    )
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[str] = mapped_column(String(20))


class ReportMissModel(Base):
    """One missed question. ``query`` is what was searched; the owner can reword it."""

    __tablename__ = "boards_report_miss"
    __table_args__ = (UniqueConstraint("report_id", "number", name="uq_boards_report_miss"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    report_id: Mapped[str] = mapped_column(
        ForeignKey("boards_truelearn_report.id", ondelete="CASCADE")
    )
    number: Mapped[int]
    topic: Mapped[str] = mapped_column(String(300))
    national_average: Mapped[float | None] = mapped_column(nullable=True)
    query: Mapped[str] = mapped_column(String(300))
    matched_at: Mapped[str | None] = mapped_column(String(20), nullable=True)


class ReportMatchModel(Base):
    """An AnKing note offered for a miss.

    ``cards`` is JSON: ``[[card id, label], ...]``. ``pick`` is Gemma's order of
    preference from 0, or null if it passed the note over.
    """

    __tablename__ = "boards_report_match"
    __table_args__ = (
        _one_of("level", MATCH_LEVELS, "ck_boards_report_match_level"),
        UniqueConstraint("miss_id", "note_id", name="uq_boards_report_match"),
        Index("ix_boards_report_match_miss", "miss_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    miss_id: Mapped[str] = mapped_column(ForeignKey("boards_report_miss.id", ondelete="CASCADE"))
    note_id: Mapped[int]
    rank: Mapped[int]
    score: Mapped[float]
    pick: Mapped[int | None] = mapped_column(nullable=True)
    level: Mapped[str] = mapped_column(String(6))
    reason: Mapped[str] = mapped_column(String(120))
    card_preview: Mapped[str] = mapped_column(String(300))
    cards: Mapped[str] = mapped_column(Text)


class MatchDecisionModel(Base):
    """The owner's verdict on one note for one topic. It outlives a new search.

    ``kind`` says where the topic came from. Only ``practice`` rows may be used
    to tune or train anything; TrueLearn's terms rule out the others.
    """

    __tablename__ = "boards_match_decision"
    __table_args__ = (
        _one_of("kind", REPORT_KINDS, "ck_boards_match_decision_kind"),
        _one_of("decision", DECISIONS, "ck_boards_match_decision"),
        UniqueConstraint("kind", "topic", "note_id", name="uq_boards_match_decision"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(9))
    topic: Mapped[str] = mapped_column(String(300))
    note_id: Mapped[int]
    decision: Mapped[str] = mapped_column(String(4))
    score: Mapped[float]
    pick: Mapped[int | None] = mapped_column(nullable=True)
    card_preview: Mapped[str] = mapped_column(String(300))
    decided_at: Mapped[str] = mapped_column(String(20))


REPORT_MODELS = (
    TrueLearnReportModel,
    ReportMissModel,
    ReportMatchModel,
    MatchDecisionModel,
)
