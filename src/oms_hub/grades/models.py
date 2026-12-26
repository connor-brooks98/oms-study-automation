"""Classes and their graded work. Every figure shown is worked out from these rows."""

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from oms_hub.models import Base, utc_now


class GradeCourseModel(Base):
    __tablename__ = "grade_courses"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100, collation="NOCASE"), unique=True)
    # The name in the page's address.
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    # The lecture subject whose exam dates this class shows.
    subject: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Percentages the class must meet to pass; null where it has no such rule.
    overall_gate: Mapped[float | None] = mapped_column(nullable=True)
    exam_gate: Mapped[float | None] = mapped_column(nullable=True)
    # Every practical must reach this one by itself.
    practical_gate: Mapped[float | None] = mapped_column(nullable=True)
    quizzes_dropped: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[str] = mapped_column(String(40), default=utc_now)
    items: Mapped[list["GradeItemModel"]] = relationship(
        cascade="all, delete-orphan", order_by="GradeItemModel.id"
    )


class GradeItemModel(Base):
    __tablename__ = "grade_items"
    __table_args__ = (
        CheckConstraint(
            "category IN ('exam', 'quiz', 'practical', 'other')", name="ck_grade_items_category"
        ),
        CheckConstraint("points > 0", name="ck_grade_items_points"),
        CheckConstraint(
            "earned IS NULL OR"
            " (earned >= 0 AND (points IS NOT NULL OR counted_points IS NOT NULL))",
            name="ck_grade_items_earned",
        ),
        CheckConstraint("counted_points > 0", name="ck_grade_items_counted_points"),
        CheckConstraint("dropped_right >= 0", name="ck_grade_items_dropped_right"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("grade_courses.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(10))
    name: Mapped[str] = mapped_column(String(100))
    # Links an exam to the date in the exam tracker.
    exam_number: Mapped[int | None] = mapped_column(nullable=True)
    # What the syllabus says it is worth.
    points: Mapped[float | None] = mapped_column(nullable=True)
    # What an exam was graded out of once its bad questions were dropped; null until known.
    counted_points: Mapped[float | None] = mapped_column(nullable=True)
    # Points for dropped questions the owner had answered correctly, from the exam report.
    dropped_right: Mapped[float | None] = mapped_column(nullable=True)
    earned: Mapped[float | None] = mapped_column(nullable=True)
    # False for pass/fail work that is not part of the point total.
    counts: Mapped[bool] = mapped_column(default=True)


GRADE_MODELS = (GradeCourseModel, GradeItemModel)
