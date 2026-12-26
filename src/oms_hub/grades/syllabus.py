"""Class syllabi: the owner uploads one, School Scout reads it and sends what it says.

A reading only fills blanks. Scores, points already entered and rules already set stay as
they are, and anything in the syllabus that disagrees with them is listed for the owner.
"""

from pathlib import PurePath
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from oms_hub.db import Database
from oms_hub.grades.models import GradeCourseModel, GradeItemModel, GradeSyllabusModel
from oms_hub.grades.service import (
    RULES,
    CourseOut,
    GradesBody,
    GradesInvalid,
    GradesNotFound,
    ItemsIn,
    course_out,
    exam_number,
    find_course,
    tracker_exams,
)
from oms_hub.grades.syllabus_text import syllabus_text
from oms_hub.models import utc_now

# MacRemote cuts long answers off without telling the assistant.
PART_CHARACTERS = 12_000
_RULE_NAMES = {
    "overall_gate": "Class grade to pass",
    "exam_gate": "Exam average to pass",
    "practical_gate": "Each practical to pass",
    "quizzes_dropped": "Lowest quizzes dropped",
}
_PLURALS = {"quiz": "quizzes", "practical": "practical or pass/fail items", "other": "other items"}


class SyllabusRules(GradesBody):
    """What the syllabus says it takes to pass. null means it has no such rule."""

    overall_gate: float | None = Field(
        gt=0, le=100, description="Percent of all counted points needed to pass."
    )
    exam_gate: float | None = Field(
        gt=0, le=100, description="Percent needed on written exams taken alone."
    )
    practical_gate: float | None = Field(
        gt=0, le=100, description="Percent needed on every practical or pass/fail item by itself."
    )
    quizzes_dropped: int = Field(ge=0, le=50, description="How many lowest quizzes are dropped.")


class SyllabusReading(GradesBody):
    items: list[ItemsIn] = Field(max_length=60)
    # Null when the rules could not be read; the class keeps the ones it has.
    rules: SyllabusRules | None
    to_check: list[str] = Field(max_length=20)


class SyllabusTask(BaseModel):
    syllabus_id: str
    class_name: str
    file: str
    uploaded_at: str
    parts: int
    exams_in_study_hub: list[str]


class SyllabusPart(BaseModel):
    part: int
    parts: int
    text: str


class SyllabusService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def upload(self, course_id: int, filename: str, content: bytes) -> CourseOut:
        text = syllabus_text(filename, content)
        path = PurePath(filename.replace("\\", "/"))
        with self._database.session() as session:
            course = find_course(session, course_id)
            course.syllabus = None
            session.flush()
            course.syllabus = GradeSyllabusModel(
                id=str(uuid4()),
                filename=path.stem[:180] + path.suffix,
                content=content,
                text=text,
            )
            session.flush()
            return course_out(course, tracker_exams(session))

    def remove(self, course_id: int) -> CourseOut:
        with self._database.session() as session:
            course = find_course(session, course_id)
            course.syllabus = None
            session.flush()
            return course_out(course, tracker_exams(session))

    def file(self, course_id: int) -> tuple[str, bytes]:
        with self._database.session() as session:
            syllabus = find_course(session, course_id).syllabus
            if syllabus is None:
                raise GradesNotFound("This class has no syllabus.")
            return syllabus.filename, syllabus.content

    def waiting(self) -> list[SyllabusTask]:
        with self._database.session() as session:
            rows = session.scalars(
                select(GradeCourseModel)
                .join(GradeSyllabusModel)
                .where(GradeSyllabusModel.read_at.is_(None))
                .order_by(GradeSyllabusModel.uploaded_at)
            ).all()
            return [
                SyllabusTask(
                    syllabus_id=course.syllabus.id,
                    class_name=course.name,
                    file=course.syllabus.filename,
                    uploaded_at=course.syllabus.uploaded_at,
                    parts=len(_parts(course.syllabus.text)),
                    exams_in_study_hub=[item.name for item in _in(course, "exam")],
                )
                for course in rows
                if course.syllabus is not None
            ]

    def part(self, syllabus_id: str, number: int) -> SyllabusPart:
        with self._database.session() as session:
            parts = _parts(_syllabus(session, syllabus_id).text)
        if not 1 <= number <= len(parts):
            raise GradesNotFound(f"This syllabus has parts 1 to {len(parts)}.")
        return SyllabusPart(part=number, parts=len(parts), text=parts[number - 1])

    def save_reading(self, syllabus_id: str, reading: SyllabusReading) -> CourseOut:
        with self._database.session() as session:
            syllabus = _syllabus(session, syllabus_id)
            if syllabus.read_at is not None:
                raise GradesInvalid("This syllabus was already read. Nothing was changed.")
            course = find_course(session, syllabus.course_id)
            filled, to_check = _fill(course, reading)
            syllabus.filled = "\n".join(filled)
            syllabus.to_check = "\n".join(
                [*(" ".join(note.split())[:400] for note in reading.to_check), *to_check]
            )
            syllabus.read_at = utc_now()
            session.flush()
            return course_out(course, tracker_exams(session))


def _syllabus(session: Session, syllabus_id: str) -> GradeSyllabusModel:
    syllabus = session.get(GradeSyllabusModel, syllabus_id)
    if syllabus is None:
        raise GradesNotFound("That syllabus was removed or replaced. Ask for the waiting ones.")
    return syllabus


def _parts(text: str) -> list[str]:
    parts = [""]
    for line in text.splitlines(keepends=True):
        for start in range(0, len(line), PART_CHARACTERS):
            piece = line[start : start + PART_CHARACTERS]
            if len(parts[-1]) + len(piece) > PART_CHARACTERS:
                parts.append("")
            parts[-1] += piece
    return parts


def _in(course: GradeCourseModel, category: str) -> list[GradeItemModel]:
    rows = [item for item in course.items if item.category == category]
    return sorted(rows, key=lambda item: (item.exam_number or 0, item.id or 0))


def _fill(course: GradeCourseModel, reading: SyllabusReading) -> tuple[list[str], list[str]]:
    filled: list[str] = []
    to_check: list[str] = []
    if reading.rules is not None:
        _fill_rules(course, reading.rules, filled, to_check)
    for category in ("exam", "quiz", "practical", "other"):
        wanted = [
            GradeItemModel(
                category=category,
                name=row.name if row.count == 1 else f"{row.name} {number}",
                points=row.points,
                counts=row.counts,
            )
            for row in reading.items
            if row.category == category
            for number in range(1, row.count + 1)
        ]
        if category == "exam":
            _fill_exams(course, wanted, filled, to_check)
        elif wanted:
            _fill_group(course, category, wanted, filled, to_check)
    return filled, to_check


def _fill_rules(
    course: GradeCourseModel, rules: SyllabusRules, filled: list[str], to_check: list[str]
) -> None:
    for rule in RULES:
        value, current = getattr(rules, rule), getattr(course, rule)
        if not course.rules_set:
            setattr(course, rule, value)
            filled.append(f"{_RULE_NAMES[rule]}: {_rule_text(rule, value)}")
        elif value != current:
            to_check.append(
                f"{_RULE_NAMES[rule]}: the syllabus says {_rule_text(rule, value)}, "
                f"and this class has {_rule_text(rule, current)}. It was not changed."
            )
    course.rules_set = True


def _rule_text(rule: str, value: float | None) -> str:
    if rule == "quizzes_dropped":
        return f"{value or 0:g}"
    return "no rule" if value is None else f"{value:g}%"


def _fill_exams(
    course: GradeCourseModel,
    wanted: list[GradeItemModel],
    filled: list[str],
    to_check: list[str],
) -> None:
    """Pairs exams by name or number, then in order, as with a "Module 5 Exam"."""
    here = _in(course, "exam")
    pairs = []
    for exam in list(wanted):
        number = exam_number(exam.name)
        match = next(
            (
                row
                for row in here
                if row.name.casefold() == exam.name.casefold()
                or (number is not None and row.exam_number == number)
            ),
            None,
        )
        if match is not None:
            pairs.append((match, exam))
            here.remove(match)
            wanted.remove(exam)
    if len(here) == len(wanted):
        for match, exam in zip(here, wanted, strict=True):
            if match.name == f"Exam {match.exam_number}":
                match.name = exam.name
            pairs.append((match, exam))
    elif here and wanted:
        to_check.append(
            f"The syllabus also lists {_names(wanted)}, which could not be matched to "
            f"{_names(here)} here. Nothing was added for them."
        )
    elif here:
        to_check.append(f"The syllabus does not list {_names(here)}.")
    else:
        for exam in wanted:
            exam.exam_number = exam_number(exam.name)
            course.items.append(exam)
            filled.append(f"Added {_worth(exam)}")
    for match, exam in pairs:
        _fill_points(match, exam, filled, to_check)


def _fill_group(
    course: GradeCourseModel,
    category: str,
    wanted: list[GradeItemModel],
    filled: list[str],
    to_check: list[str],
) -> None:
    here = {item.name.casefold(): item for item in _in(course, category)}
    if not here:
        course.items.extend(wanted)
        if len(wanted) > 4 and len({item.points for item in wanted}) == 1:
            each = f", {wanted[0].points:g} points each" if wanted[0].points else ""
            filled.append(f"Added {len(wanted)} {_PLURALS[category]}{each}")
        else:
            filled.extend(f"Added {_worth(item)}" for item in wanted)
        return
    missing = []
    for item in wanted:
        match = here.get(item.name.casefold())
        if match is None:
            missing.append(item)
        else:
            _fill_points(match, item, filled, to_check)
    if missing:
        to_check.append(
            f"The syllabus lists {len(wanted)} {_PLURALS[category]} and this class already has "
            f"{len(here)}, so these were not added: {_names(missing)}."
        )


def _fill_points(
    match: GradeItemModel, item: GradeItemModel, filled: list[str], to_check: list[str]
) -> None:
    if item.points is None or item.points == match.points:
        return
    if match.points is None:
        match.points = item.points
        filled.append(_worth(match))
    else:
        to_check.append(
            f"{match.name}: the syllabus says {item.points:g} points, and it has "
            f"{match.points:g} here. It was not changed."
        )


def _worth(item: GradeItemModel) -> str:
    points = f": {item.points:g} points" if item.points else ""
    return f"{item.name}{points}{'' if item.counts else ' (not in the class grade)'}"


def _names(items: list[GradeItemModel]) -> str:
    return ", ".join(item.name for item in items)
