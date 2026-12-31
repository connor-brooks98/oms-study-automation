"""The lecture's Anki deck page. Nothing goes to Anki until the owner approves the deck."""

import mimetypes
from collections.abc import Callable
from functools import partial
from typing import cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from oms_hub.boards.anki_sync import AnkiError, AnkiUnavailable
from oms_hub.lecture_cards.anki_deck import NOTE_TYPE, Target
from oms_hub.lecture_cards.review import ChoiceProblem, Draft, clean
from oms_hub.lecture_cards.service import (
    CUSTOM_COURSES,
    DeckNotReady,
    DeckState,
    LectureCardService,
)
from oms_hub.lecture_groups import lecture_key
from oms_hub.naming import group_display_title
from oms_hub.web.csrf import require_form_csrf
from oms_hub.web.lecture_urls import find_lecture, readable_url
from oms_hub.web.routes import templates

router = APIRouter()
_NO_STORE = {"Cache-Control": "private, no-store"}
MAX_PICTURE_BYTES = 20 * 1024 * 1024


class Choices(BaseModel):
    """What the owner chose on the deck that the page showed."""

    version: str
    draft: Draft


class Approval(Choices):
    """What the page showed when the owner pressed the button."""

    deck: str
    tag: str


def _cards(request: Request) -> LectureCardService:
    return cast(LectureCardService, request.app.state.lecture_cards)


@router.get("/lectures/{lecture_id}/cards")
def deck_by_id(request: Request, lecture_id: int) -> RedirectResponse:
    return RedirectResponse(readable_url(request, lecture_id, "/anki"), status_code=303)


@router.get("/lectures/{course}/{number:int}/anki", response_class=HTMLResponse)
def deck_page(request: Request, course: str, number: int, exam: int | None = None) -> Response:
    lecture_id = find_lecture(request, course, number, exam, "/anki")
    if isinstance(lecture_id, RedirectResponse):
        return lecture_id
    repository = request.app.state.catalog_repository
    lecture = repository.get_lecture(lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found.")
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
            "review": _review(service, lecture_id, state, where) if state and state.deck else None,
            "all_custom": CUSTOM_COURSES.match(lecture.subject) is not None,
            "problem": service.problem(lecture_id),
            "cards_stale": service.cards_stale(lecture_id),
            "only_video_missing": service.problem(lecture_id) is not None
            and service.problem(lecture_id, without_video=True) is None,
            "videos": service.videos(lecture_id),
            "video_folder": service.video_folder(lecture_id),
        },
        headers=_NO_STORE,
    )


def _review(
    service: LectureCardService, lecture_id: int, state: DeckState, where: Target | None
) -> dict[str, object]:
    """The deck as ``deck_editor.js`` reads it."""
    deck = state.deck
    assert deck is not None
    in_anki = service.in_anki(lecture_id, deck)
    closed = state.status == "building" or (deck.anki is not None and deck.anki.done)
    cards = []
    for card, proposed in zip(deck.kept, deck.proposed(), strict=True):
        clip = deck.clip(card.clip) if card.clip else None
        cards.append(
            {
                "key": proposed.key,
                "kind": "custom" if card.note_id is None else "anking",
                "text": clean(proposed.text),
                "extra": clean(proposed.extra),
                "cards": card.cards,
                "why": card.why,
                "picture": card.image if not card.picture else "",
                "clip": card.clip if not (clip and clip.file) else "",
                "clipProblem": clip.reason or "not in the video" if clip and not clip.file else "",
            }
        )
    return {
        "version": state.started_at,
        "closed": closed,
        "inAnki": sorted(in_anki),
        "cards": cards,
        "draft": service.draft(lecture_id).model_dump(exclude_defaults=True),
        "deck": where.deck if where else "",
        "tag": where.anking_tag if where else "",
        "customTags": where.custom_tags if where else [],
        "noteType": NOTE_TYPE,
    }


@router.get("/api/lectures/{lecture_id}/cards")
def deck_status(request: Request, lecture_id: int) -> JSONResponse:
    state = _cards(request).state(lecture_id)
    if state is None:
        raise HTTPException(404, "No deck has been built for this lecture.")
    return JSONResponse({"status": state.status}, headers=_NO_STORE)


@router.get("/lectures/{lecture_id}/media/{file}")
def media(request: Request, lecture_id: int, file: str) -> Response:
    data = _cards(request).media(lecture_id, file)
    if data is None:
        # Anki may still be opening; the page asks again when it has.
        raise HTTPException(404, "Picture not found.", headers=_NO_STORE)
    # A name always means the same picture, and the editor draws its pictures again and again.
    return Response(
        data,
        media_type=mimetypes.guess_type(file)[0],
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/api/lectures/{lecture_id}/cards/anking")
def anking_cards(request: Request, lecture_id: int) -> JSONResponse:
    """The deck's AnKing notes with their clozes, and Anki's card styles."""
    try:
        found = _cards(request).anking_cards(lecture_id)
    except DeckNotReady as error:
        raise HTTPException(409, str(error)) from error
    except (AnkiError, AnkiUnavailable) as error:
        raise HTTPException(503, str(error)) from error
    return JSONResponse(found.model_dump(), headers=_NO_STORE)


@router.post("/api/lectures/{lecture_id}/cards/anking")
def keep_anki_open(request: Request, lecture_id: int) -> JSONResponse:
    """Sent now and then while the owner works on a deck, so Anki doesn't close as idle."""
    require_form_csrf(request, None)
    del lecture_id
    return JSONResponse({"open": _cards(request).keep_anki_open()}, headers=_NO_STORE)


@router.put("/api/lectures/{lecture_id}/cards/draft")
def save_draft(request: Request, lecture_id: int, choices: Choices) -> JSONResponse:
    require_form_csrf(request, None)
    try:
        _cards(request).save_draft(lecture_id, choices.version, choices.draft)
    except (DeckNotReady, ChoiceProblem) as error:
        raise HTTPException(409, str(error)) from error
    return JSONResponse({"saved": True}, headers=_NO_STORE)


@router.post("/api/lectures/{lecture_id}/cards/pictures")
async def add_picture(request: Request, lecture_id: int) -> JSONResponse:
    """Takes the picture itself as the request's body."""
    require_form_csrf(request, None)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_PICTURE_BYTES:
            raise HTTPException(413, "That picture is larger than 20 MB.")
    try:
        name = await run_in_threadpool(_cards(request).add_picture, lecture_id, bytes(data))
    except (DeckNotReady, ChoiceProblem) as error:
        raise HTTPException(409, str(error)) from error
    return JSONResponse({"name": name}, status_code=201, headers=_NO_STORE)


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
        draft=approval.draft,
    )
    return _start(request, lecture_id, start)


def _start(request: Request, lecture_id: int, start: Callable[[int], None]) -> JSONResponse:
    require_form_csrf(request, None)
    lecture = request.app.state.catalog_repository.get_lecture(lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found.")
    try:
        start(lecture.combined_into_id or lecture.id)
    except (DeckNotReady, ChoiceProblem) as error:
        raise HTTPException(409, str(error)) from error
    return JSONResponse({"status": "building"}, status_code=202, headers=_NO_STORE)
