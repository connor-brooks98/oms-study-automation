"""The Grades pages and the API behind them."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PurePath
from typing import cast
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response

from oms_hub.grades.service import (
    CourseIn,
    CourseOut,
    CoursePatch,
    GradesInvalid,
    GradesNotFound,
    GradesOut,
    GradesService,
    ItemPatch,
    ItemsIn,
)
from oms_hub.grades.syllabus import (
    SyllabusPart,
    SyllabusReading,
    SyllabusService,
    SyllabusTask,
)
from oms_hub.grades.syllabus_text import MAX_SYLLABUS_BYTES, SyllabusUnreadable
from oms_hub.web.routes import templates

router = APIRouter()


def _grades(request: Request) -> GradesService:
    return cast(GradesService, request.app.state.grades)


def _syllabi(request: Request) -> SyllabusService:
    return cast(SyllabusService, request.app.state.syllabi)


@contextmanager
def _answers() -> Iterator[None]:
    try:
        yield
    except GradesNotFound as error:
        raise HTTPException(404, str(error)) from error
    except GradesInvalid as error:
        raise HTTPException(409, str(error)) from error
    except SyllabusUnreadable as error:
        raise HTTPException(422, str(error)) from error


@router.get("/grades", response_class=HTMLResponse)
def grades_page(request: Request) -> Response:
    return templates.TemplateResponse(request=request, name="grades.html", context={"course": None})


@router.get("/grades/{slug}", response_class=HTMLResponse)
def course_page(request: Request, slug: str) -> Response:
    course = next((row for row in _grades(request).overview().courses if row.slug == slug), None)
    if course is None:
        raise HTTPException(404, "Class not found.")
    return templates.TemplateResponse(
        request=request, name="grades.html", context={"course": course}
    )


@router.get("/api/grades")
def grades(request: Request, response: Response) -> GradesOut:
    response.headers["Cache-Control"] = "private, no-store"
    return _grades(request).overview()


@router.post("/api/grades/tracker-courses")
def add_tracker_courses(request: Request) -> GradesOut:
    _grades(request).add_tracker_courses()
    return _grades(request).overview()


@router.post("/api/grades/courses", status_code=201)
def add_course(request: Request, body: CourseIn) -> CourseOut:
    with _answers():
        return _grades(request).add_course(body)


@router.patch("/api/grades/courses/{course_id}")
def update_course(request: Request, course_id: int, body: CoursePatch) -> CourseOut:
    with _answers():
        return _grades(request).update_course(course_id, body)


@router.delete("/api/grades/courses/{course_id}", status_code=204)
def delete_course(request: Request, course_id: int) -> None:
    with _answers():
        _grades(request).delete_course(course_id)


@router.post("/api/grades/courses/{course_id}/items", status_code=201)
def add_items(request: Request, course_id: int, body: ItemsIn) -> CourseOut:
    with _answers():
        return _grades(request).add_items(course_id, body)


@router.patch("/api/grades/items/{item_id}")
def update_item(request: Request, item_id: int, body: ItemPatch) -> CourseOut:
    with _answers():
        return _grades(request).update_item(item_id, body)


@router.delete("/api/grades/items/{item_id}")
def delete_item(request: Request, item_id: int) -> CourseOut:
    with _answers():
        return _grades(request).delete_item(item_id)


@router.post("/api/grades/courses/{course_id}/syllabus", status_code=201)
def upload_syllabus(request: Request, course_id: int, file: UploadFile) -> CourseOut:
    content = file.file.read(MAX_SYLLABUS_BYTES + 1)
    if len(content) > MAX_SYLLABUS_BYTES:
        raise HTTPException(413, "That file is larger than 20 MB.")
    with _answers():
        return _syllabi(request).upload(course_id, file.filename or "", content)


@router.delete("/api/grades/courses/{course_id}/syllabus")
def remove_syllabus(request: Request, course_id: int) -> CourseOut:
    with _answers():
        return _syllabi(request).remove(course_id)


@router.get("/api/grades/courses/{course_id}/syllabus/file")
def syllabus_file(request: Request, course_id: int) -> Response:
    with _answers():
        filename, content = _syllabi(request).file(course_id)
    is_pdf = PurePath(filename).suffix.casefold() == ".pdf"
    return Response(
        content,
        media_type="application/pdf" if is_pdf else "application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/api/grades/syllabi")
def waiting_syllabi(request: Request) -> list[SyllabusTask]:
    """Uploaded syllabi that School Scout has not read yet."""
    return _syllabi(request).waiting()


@router.get("/api/grades/syllabi/{syllabus_id}/parts/{part}")
def syllabus_part(request: Request, syllabus_id: str, part: int) -> SyllabusPart:
    with _answers():
        return _syllabi(request).part(syllabus_id, part)


@router.post("/api/grades/syllabi/{syllabus_id}/reading")
def save_reading(request: Request, syllabus_id: str, body: SyllabusReading) -> CourseOut:
    with _answers():
        return _syllabi(request).save_reading(syllabus_id, body)
