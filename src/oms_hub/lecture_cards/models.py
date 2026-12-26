"""A lecture's latest card deck, the owner's choices on it, and what they teach the next one."""

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from oms_hub.models import Base

DECK_STATUSES = ("building", "ready", "failed")
REASONS = ("off_topic", "too_detailed", "duplicate", "badly_written", "wrong", "other")


class LectureDeckModel(Base):
    """Rebuilding replaces it."""

    __tablename__ = "lecture_card_deck"
    __table_args__ = (
        CheckConstraint(
            "status IN ('building', 'ready', 'failed')", name="ck_lecture_card_deck_status"
        ),
    )

    lecture_id: Mapped[int] = mapped_column(
        ForeignKey("lectures.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(8))
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    started_at: Mapped[str] = mapped_column(String(20))
    # The slide and transcript revisions the deck was built from, so a later upload shows.
    sources: Mapped[str] = mapped_column(String(200))
    # JSON of ``service.DeckOut``; null until the first build finishes.
    deck: Mapped[str | None] = mapped_column(Text, nullable=True)


class LectureCardDraftModel(Base):
    """The owner's choices on the stored deck so far. A finished rebuild removes them."""

    __tablename__ = "lecture_card_draft"

    lecture_id: Mapped[int] = mapped_column(
        ForeignKey("lectures.id", ondelete="CASCADE"), primary_key=True
    )
    saved_at: Mapped[str] = mapped_column(String(20))
    # JSON of ``review.Draft``.
    draft: Mapped[str] = mapped_column(Text)


class LectureCardReviewModel(Base):
    """How many notes of an approved deck the owner kept. Notes the owner added don't count."""

    __tablename__ = "lecture_card_review"

    lecture_id: Mapped[int] = mapped_column(
        ForeignKey("lectures.id", ondelete="CASCADE"), primary_key=True
    )
    # ``LectureDeckModel.started_at`` of the deck that the owner approved.
    deck_version: Mapped[str] = mapped_column(String(20), primary_key=True)
    decided_at: Mapped[str] = mapped_column(String(20))
    anking_shown: Mapped[int] = mapped_column(Integer)
    anking_kept: Mapped[int] = mapped_column(Integer)
    custom_shown: Mapped[int] = mapped_column(Integer)
    custom_kept: Mapped[int] = mapped_column(Integer)


class LectureCardFeedbackModel(Base):
    """One card that the owner rejected, edited or added before approving a deck.

    A card that was edited and then rejected counts as rejected, with the edit in ``text_after``.
    """

    __tablename__ = "lecture_card_feedback"
    __table_args__ = (
        CheckConstraint("kind IN ('anking', 'custom')", name="ck_lecture_card_feedback_kind"),
        CheckConstraint(
            "action IN ('rejected', 'edited', 'added')", name="ck_lecture_card_feedback_action"
        ),
        CheckConstraint(
            "reason IN ('off_topic', 'too_detailed', 'duplicate', 'badly_written', 'wrong',"
            " 'other')",
            name="ck_lecture_card_feedback_reason",
        ),
    )

    lecture_id: Mapped[int] = mapped_column(
        ForeignKey("lectures.id", ondelete="CASCADE"), primary_key=True
    )
    deck_version: Mapped[str] = mapped_column(String(20), primary_key=True)
    # "nid:<AnKing note>", "custom:<index in deck.kept>" or "new:<made on the page>".
    card_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    decided_at: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(6))
    action: Mapped[str] = mapped_column(String(8))
    # The lecture facts that the card was made for.
    fact: Mapped[str] = mapped_column(Text)
    text_before: Mapped[str] = mapped_column(Text)
    extra_before: Mapped[str] = mapped_column(Text)
    # Null when that side was not changed.
    text_after: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_after: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(13), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)


LECTURE_REVIEW_MODELS = (LectureCardDraftModel, LectureCardReviewModel, LectureCardFeedbackModel)
