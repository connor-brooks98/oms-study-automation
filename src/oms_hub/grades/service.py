"""Stores classes and scores. The page works out the grades (``static/grades.js``)."""

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from oms_hub.db import Database
from oms_hub.grades.models import GradeCourseModel, GradeItemModel, GradeSyllabusModel
from oms_hub.models import LectureModel

Category = Literal["exam", "quiz", "practical", "other"]
_PASS_PERCENT = 70.0
RULES = ("overall_gate", "exam_gate", "practical_gate", "quizzes_dropped")
_CATEGORY_ORDER = {"exam": 0, "practical": 1, "quiz": 2, "other": 3}


class GradesInvalid(ValueError):
    """The change is well-formed but cannot be saved; the message is for the owner."""


class GradesNotFound(LookupError):
    pass


class GradesBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class CourseIn(GradesBody):
    name: str = Field(min_length=1, max_length=100)
    subject: str | None = Field(default=None, max_length=100)
    overall_gate: float | None = Field(default=_PASS_PERCENT, gt=0, le=100)
    exam_gate: float | None = Field(default=_PASS_PERCENT, gt=0, le=100)
    practical_gate: float | None = Field(default=None, gt=0, le=100)
    quizzes_dropped: int = Field(default=0, ge=0, le=50)


class CoursePatch(CourseIn):
    name: str = Field(default="", min_length=1, max_length=100)


class ItemsIn(GradesBody):
    """One assignment, or several alike: "Quiz" with count 3 makes Quiz 1 to Quiz 3."""

    category: Category
    name: str = Field(min_length=1, max_length=90)
    count: int = Field(default=1, ge=1, le=50)
    points: float | None = Field(default=None, gt=0, le=10_000)
    counts: bool = True


class ItemPatch(GradesBody):
    name: str = Field(default="", min_length=1, max_length=100)
    points: float | None = Field(default=None, gt=0, le=10_000)
    counted_points: float | None = Field(default=None, gt=0, le=10_000)
    dropped_right: float | None = Field(default=None, ge=0, le=10_000)
    earned: float | None = Field(default=None, ge=0, le=10_000)
    counts: bool = True


class ItemOut(BaseModel):
    id: int
    category: Category
    name: str
    points: float | None
    counted_points: float | None
    dropped_right: float | None
    earned: float | None
    counts: bool
    date: str | None


class SyllabusOut(BaseModel):
    id: str
    filename: str
    uploaded_at: str
    read_at: str | None
    filled: list[str]
    to_check: list[str]


class CourseOut(BaseModel):
    id: int
    name: str
    slug: str
    subject: str | None
    overall_gate: float | None
    exam_gate: float | None
    practical_gate: float | None
    quizzes_dropped: int
    items: list[ItemOut]
    syllabus: SyllabusOut | None


class GradesOut(BaseModel):
    courses: list[CourseOut]
    # Lecture subjects that have no class here yet.
    new_subjects: list[str]


def course_slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()
    return "-".join(re.findall(r"[a-z0-9]+", plain)) or "class"


class GradesService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def overview(self) -> GradesOut:
        with self._database.session() as session:
            exams = tracker_exams(session)
            rows = session.scalars(select(GradeCourseModel).order_by(GradeCourseModel.name)).all()
            return GradesOut(
                courses=[course_out(row, exams) for row in rows],
                new_subjects=_new_subjects(session, exams),
            )

    def add_tracker_courses(self) -> None:
        """One class for each lecture subject without one, with the tracker's exams."""
        with self._database.session() as session:
            exams = tracker_exams(session)
            for subject in _new_subjects(session, exams):
                course = _add_course(session, CourseIn(name=subject, subject=subject))
                course.items = [
                    GradeItemModel(category="exam", name=f"Exam {number}", exam_number=number)
                    for number in sorted(exams[subject])
                ]

    def add_course(self, body: CourseIn) -> CourseOut:
        with self._database.session() as session:
            course = _add_course(session, body)
            session.flush()
            return course_out(course, tracker_exams(session))

    def update_course(self, course_id: int, patch: CoursePatch) -> CourseOut:
        with self._database.session() as session:
            course = find_course(session, course_id)
            changes = patch.model_dump(exclude_unset=True)
            if "name" in changes:
                changes["slug"] = _free_slug(session, changes["name"], course_id)
            for key, value in changes.items():
                setattr(course, key, value)
            course.rules_set = course.rules_set or not changes.keys().isdisjoint(RULES)
            session.flush()
            return course_out(course, tracker_exams(session))

    def delete_course(self, course_id: int) -> None:
        with self._database.session() as session:
            session.delete(find_course(session, course_id))

    def add_items(self, course_id: int, body: ItemsIn) -> CourseOut:
        with self._database.session() as session:
            course = find_course(session, course_id)
            first = 1 + sum(
                re.fullmatch(re.escape(body.name) + r" \d+", item.name) is not None
                for item in course.items
            )
            for number in range(first, first + body.count):
                name = body.name if body.count == 1 else f"{body.name} {number}"
                course.items.append(
                    GradeItemModel(
                        category=body.category,
                        name=name,
                        exam_number=exam_number(name) if body.category == "exam" else None,
                        points=body.points,
                        counts=body.counts,
                    )
                )
            session.flush()
            return course_out(course, tracker_exams(session))

    def update_item(self, item_id: int, patch: ItemPatch) -> CourseOut:
        with self._database.session() as session:
            item = _item(session, item_id)
            for key, value in patch.model_dump(exclude_unset=True).items():
                setattr(item, key, value)
            _check_item(item)
            session.flush()
            return course_out(find_course(session, item.course_id), tracker_exams(session))

    def delete_item(self, item_id: int) -> CourseOut:
        with self._database.session() as session:
            item = _item(session, item_id)
            course = find_course(session, item.course_id)
            course.items.remove(item)
            session.flush()
            return course_out(course, tracker_exams(session))


def _check_item(item: GradeItemModel) -> None:
    if item.earned is not None and item.points is None and item.counted_points is None:
        raise GradesInvalid("Enter how many points it is worth first.")
    if item.dropped_right is None:
        return
    dropped = (item.points or 0) - (item.counted_points or item.points or 0)
    if item.dropped_right > dropped + 1e-9:
        raise GradesInvalid(
            f"Only {max(dropped, 0):g} dropped, so {item.dropped_right:g} of them can't be right."
        )


def exam_number(name: str) -> int | None:
    """"Written Exam 2" is the tracker's exam 2."""
    match = re.search(r"\bexam (\d{1,2})$", name, re.IGNORECASE)
    return int(match[1]) if match else None


def find_course(session: Session, course_id: int) -> GradeCourseModel:
    course = session.get(GradeCourseModel, course_id)
    if course is None:
        raise GradesNotFound("That class is no longer here.")
    return course


def _item(session: Session, item_id: int) -> GradeItemModel:
    item = session.get(GradeItemModel, item_id)
    if item is None:
        raise GradesNotFound("That assignment is no longer here.")
    return item


def _add_course(session: Session, body: CourseIn) -> GradeCourseModel:
    course = GradeCourseModel(slug=_free_slug(session, body.name), **body.model_dump())
    course.rules_set = not body.model_fields_set.isdisjoint(RULES)
    session.add(course)
    return course


def _free_slug(session: Session, name: str, course_id: int | None = None) -> str:
    slug = course_slug(name)
    taken = session.scalar(select(GradeCourseModel.id).where(GradeCourseModel.slug == slug))
    if taken is not None and taken != course_id:
        raise GradesInvalid(f"There is already a class called {name}.")
    return slug


def tracker_exams(session: Session) -> dict[str, dict[int, str | None]]:
    """Exam number to date, per lecture subject. Dates that differ count as no date."""
    dates: dict[str, dict[int, set[str]]] = {}
    for subject, number, date in session.execute(
        select(LectureModel.subject, LectureModel.exam_number, LectureModel.exam_date).distinct()
    ):
        found = dates.setdefault(subject, {}).setdefault(number, set())
        if date:
            found.add(date)
    return {
        subject: {
            number: next(iter(found)) if len(found) == 1 else None
            for number, found in exams.items()
        }
        for subject, exams in dates.items()
    }


def _new_subjects(session: Session, exams: dict[str, dict[int, str | None]]) -> list[str]:
    rows = session.execute(select(GradeCourseModel.subject, GradeCourseModel.slug)).all()
    subjects = {row.subject for row in rows}
    slugs = {row.slug for row in rows}
    return sorted(
        subject
        for subject in exams
        if subject not in subjects and course_slug(subject) not in slugs
    )


def course_out(
    course: GradeCourseModel, exams: dict[str, dict[int, str | None]]
) -> CourseOut:
    dates = exams.get(course.subject or "", {})
    items = sorted(course.items, key=lambda item: (_CATEGORY_ORDER[item.category], item.id or 0))
    return CourseOut(
        id=course.id,
        name=course.name,
        slug=course.slug,
        subject=course.subject,
        overall_gate=course.overall_gate,
        exam_gate=course.exam_gate,
        practical_gate=course.practical_gate,
        quizzes_dropped=course.quizzes_dropped,
        items=[
            ItemOut.model_validate(
                {
                    "id": item.id,
                    "category": item.category,
                    "name": item.name,
                    "points": item.points,
                    "counted_points": item.counted_points,
                    "dropped_right": item.dropped_right,
                    "earned": item.earned,
                    "counts": item.counts,
                    "date": dates.get(item.exam_number) if item.exam_number else None,
                }
            )
            for item in items
        ],
        syllabus=_syllabus_out(course.syllabus),
    )


def _syllabus_out(syllabus: GradeSyllabusModel | None) -> SyllabusOut | None:
    if syllabus is None:
        return None
    return SyllabusOut(
        id=syllabus.id,
        filename=syllabus.filename,
        uploaded_at=syllabus.uploaded_at,
        read_at=syllabus.read_at,
        filled=syllabus.filled.splitlines(),
        to_check=syllabus.to_check.splitlines(),
    )
