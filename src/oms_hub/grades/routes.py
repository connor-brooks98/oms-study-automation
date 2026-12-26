"""The Grades pages and the API behind them."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

from fastapi import APIRouter, HTTPException, Request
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
from oms_hub.web.routes import templates

router = APIRouter()


def _grades(request: Request) -> GradesService:
    return cast(GradesService, request.app.state.grades)


@contextmanager
def _answers() -> Iterator[None]:
    try:
        yield
    except GradesNotFound as error:
        raise HTTPException(404, str(error)) from error
    except GradesInvalid as error:
        raise HTTPException(409, str(error)) from error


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
