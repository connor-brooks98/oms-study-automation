"""One lecture's latest card deck. Rebuilding replaces it."""

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from oms_hub.models import Base

DECK_STATUSES = ("building", "ready", "failed")


class LectureDeckModel(Base):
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


LECTURE_CARD_MODELS = (LectureDeckModel,)
