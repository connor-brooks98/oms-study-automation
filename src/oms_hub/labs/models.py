"""Lab slide decks. They stay apart from lectures: a lab's number is not a lecture's number."""

from sqlalchemy import CheckConstraint, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from oms_hub.models import Base, utc_now


class LabDeckModel(Base):
    __tablename__ = "lab_decks"
    __table_args__ = (
        UniqueConstraint("subject", "source_sha256"),
        CheckConstraint("state IN ('converting', 'ready', 'failed')", name="ck_lab_decks_state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    subject: Mapped[str] = mapped_column(String(100))
    # Null when the file name does not say which lab it is.
    number: Mapped[int | None] = mapped_column(nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(300))
    source_sha256: Mapped[str] = mapped_column(String(64))
    pdf_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(20), default="converting")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The lab's folder in OMS-II once its files are there.
    filed_folder: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)


LAB_MODELS = (LabDeckModel,)
