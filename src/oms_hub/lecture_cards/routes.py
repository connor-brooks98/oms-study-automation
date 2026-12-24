"""The lecture's Anki deck page. It shows the deck; nothing is sent to Anki."""

from collections.abc import Callable
from functools import partial
from typing import cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from oms_hub.lecture_cards.service import DeckNotReady, LectureCardService
from oms_hub.lecture_groups import lecture_key
from oms_hub.naming import group_display_title
from oms_hub.web.csrf import require_form_csrf
from oms_hub.web.routes import templates

router = APIRouter()
_NO_STORE = {"Cache-Control": "private, no-store"}


def _cards(request: Request) -> LectureCardService:
    return cast(LectureCardService, request.app.state.lecture_cards)


@router.get("/lectures/{lecture_id}/cards", response_class=HTMLResponse)
def deck_page(request: Request, lecture_id: int) -> Response:
    repository = request.app.state.catalog_repository
    lecture = repository.get_lecture(lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found.")
    if lecture.combined_into_id is not None:
        return RedirectResponse(f"/lectures/{lecture.combined_into_id}/cards", status_code=303)
    service = _cards(request)
    return templates.TemplateResponse(
        request=request,
        name="lecture_cards.html",
        context={
            "lecture": lecture,
            "title": group_display_title(
                [lecture_key(hour) for hour in repository.lecture_group(lecture_id)]
            ),
            "state": service.state(lecture_id),
            "problem": service.problem(lecture_id),
            "only_video_missing": service.problem(lecture_id) is not None
            and service.problem(lecture_id, without_video=True) is None,
            "videos": service.videos(lecture_id),
            "video_folder": service.video_folder(lecture_id),
        },
        headers=_NO_STORE,
    )


@router.get("/api/lectures/{lecture_id}/cards")
def deck_status(request: Request, lecture_id: int) -> JSONResponse:
    state = _cards(request).state(lecture_id)
    if state is None:
        raise HTTPException(404, "No deck has been built for this lecture.")
    return JSONResponse({"status": state.status}, headers=_NO_STORE)


@router.get("/lectures/{lecture_id}/clips/{file}")
def clip(request: Request, lecture_id: int, file: str) -> FileResponse:
    path = _cards(request).clip_path(lecture_id, file)
    if path is None:
        raise HTTPException(404, "GIF not found.")
    return FileResponse(path, media_type="image/gif", headers=_NO_STORE)


@router.post("/api/lectures/{lecture_id}/cards")
def build_deck(request: Request, lecture_id: int, without_video: bool = False) -> JSONResponse:
    start = partial(_cards(request).start, without_video=without_video)
    return _start(request, lecture_id, start)


@router.post("/api/lectures/{lecture_id}/clips")
def cut_clips(request: Request, lecture_id: int) -> JSONResponse:
    return _start(request, lecture_id, _cards(request).start_clips)


def _start(request: Request, lecture_id: int, start: Callable[[int], None]) -> JSONResponse:
    require_form_csrf(request, None)
    lecture = request.app.state.catalog_repository.get_lecture(lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found.")
    try:
        start(lecture.combined_into_id or lecture.id)
    except DeckNotReady as error:
        raise HTTPException(409, str(error)) from error
    return JSONResponse({"status": "building"}, status_code=202, headers=_NO_STORE)
