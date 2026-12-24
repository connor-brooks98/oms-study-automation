"""The lecture's Anki deck page. Nothing goes to Anki until the owner approves the deck."""

import mimetypes
from collections.abc import Callable
from functools import partial
from typing import cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from oms_hub.boards.anki_sync import AnkiError
from oms_hub.lecture_cards.anki_deck import NOTE_TYPE
from oms_hub.lecture_cards.service import CUSTOM_COURSES, DeckNotReady, LectureCardService
from oms_hub.lecture_groups import lecture_key
from oms_hub.naming import group_display_title
from oms_hub.web.csrf import require_form_csrf
from oms_hub.web.routes import templates

router = APIRouter()
_NO_STORE = {"Cache-Control": "private, no-store"}


class Approval(BaseModel):
    """What the page showed when the owner pressed the button."""

    version: str
    deck: str
    tag: str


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
    state = service.state(lecture_id)
    where, where_problem = None, ""
    if state and state.deck and state.deck.kept and not (state.deck.anki and state.deck.anki.done):
        try:
            where = service.anki_target(lecture_id)
        except AnkiError as error:
            where_problem = str(error)
    return templates.TemplateResponse(
        request=request,
        name="lecture_cards.html",
        context={
            "lecture": lecture,
            "title": group_display_title(
                [lecture_key(hour) for hour in repository.lecture_group(lecture_id)]
            ),
            "state": state,
            "where": where,
            "where_problem": where_problem,
            "note_type": NOTE_TYPE,
            "all_custom": CUSTOM_COURSES.match(lecture.subject) is not None,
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


@router.get("/lectures/{lecture_id}/media/{file}")
def media(request: Request, lecture_id: int, file: str) -> FileResponse:
    path = _cards(request).media_path(lecture_id, file)
    if path is None:
        raise HTTPException(404, "Picture not found.")
    return FileResponse(path, media_type=mimetypes.guess_type(file)[0], headers=_NO_STORE)


@router.post("/api/lectures/{lecture_id}/cards")
def build_deck(request: Request, lecture_id: int, without_video: bool = False) -> JSONResponse:
    start = partial(_cards(request).start, without_video=without_video)
    return _start(request, lecture_id, start)


@router.post("/api/lectures/{lecture_id}/clips")
def cut_clips(request: Request, lecture_id: int) -> JSONResponse:
    return _start(request, lecture_id, _cards(request).start_clips)


@router.post("/api/lectures/{lecture_id}/anki")
def add_to_anki(request: Request, lecture_id: int, approval: Approval) -> JSONResponse:
    start = partial(
        _cards(request).start_adding,
        version=approval.version,
        deck_name=approval.deck,
        tag=approval.tag,
    )
    return _start(request, lecture_id, start)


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
