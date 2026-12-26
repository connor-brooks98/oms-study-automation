"""Readable addresses for lecture pages, such as ``/lectures/endocrine/1`` and its ``/anki``.

The addresses with a lecture's ID keep working and lead here. Forms and the API use the ID.
"""

import re
import unicodedata
from collections.abc import Iterable
from typing import NamedTuple

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from oms_hub.models import LectureModel

# The tracker shortens these course names.
COURSES = {
    "endo": "endocrine",
    "gastro": "gastrointestinal",
    "integ": "integumentary",
    "repro": "reproductive",
    "resp": "respiratory",
}


class LectureName(NamedTuple):
    id: int
    subject: str
    exam_number: int
    lecture_number: int
    combined_into_id: int | None


def course_slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()
    slug = "-".join(re.findall(r"[a-z0-9]+", plain)) or "course"
    return COURSES.get(slug, slug)


def readable_url(request: Request, lecture_id: int, page: str = "") -> str:
    """Where this lecture's page is. A later hour of a combined lecture has the first hour's."""
    lectures = _lectures(request)
    lecture = lectures.get(lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found.")
    lecture = lectures.get(lecture.combined_into_id or lecture.id, lecture)
    slug = course_slug(lecture.subject)
    url = f"/lectures/{slug}/{lecture.lecture_number}{page}"
    # Lecture numbers normally run on through a course's exams.
    if len(_named(lectures.values(), slug, lecture.lecture_number)) > 1:
        url += f"?exam={lecture.exam_number}"
    return url


def find_lecture(
    request: Request, course: str, number: int, exam: int | None, page: str = ""
) -> int | RedirectResponse:
    """The ID of the lecture at this address, or a redirect to the address it should have."""
    found = _named(_lectures(request).values(), course_slug(course), number)
    if exam is not None and len(found) > 1:
        found = [item for item in found if item.exam_number == exam]
    if not found:
        raise HTTPException(404, "Lecture not found.")
    if len(found) > 1:
        return RedirectResponse("/lectures", status_code=303)
    url = readable_url(request, found[0].id, page)
    asked = request.url.path + (f"?{request.url.query}" if "?" in url else "")
    return found[0].id if asked == url else RedirectResponse(url, status_code=303)


def _lectures(request: Request) -> dict[int, LectureName]:
    columns = (getattr(LectureModel, name) for name in LectureName._fields)
    with request.app.state.database.session() as session:
        return {row[0]: LectureName(*row) for row in session.execute(select(*columns))}


def _named(lectures: Iterable[LectureName], slug: str, number: int) -> list[LectureName]:
    return [
        item
        for item in lectures
        if item.lecture_number == number and course_slug(item.subject) == slug
    ]
