"""``/api/boards``: the Level 1 Hub JSON API (owner only; mutations need CSRF)."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal, cast

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from oms_hub.boards.qids import InvalidQid, parse_qids
from oms_hub.boards.schemas import BlockIn, BlockPatch, MissedPatch, QidPaste, WeekPatch
from oms_hub.boards.service import BoardsConflict, BoardsInvalid, BoardsNotFound, BoardsService
from oms_hub.web.csrf import require_form_csrf

router = APIRouter()
_NO_STORE = {"Cache-Control": "private, no-store"}


def _owner(request: Request) -> None:
    owner = getattr(request.state, "study_owner_id", None)
    if not isinstance(owner, str) or not owner:
        raise HTTPException(403, "Private study owner required.")


def _service(request: Request) -> BoardsService:
    _owner(request)
    return cast(BoardsService, request.app.state.boards_service)


def _mutation(request: Request) -> BoardsService:
    service = _service(request)
    require_form_csrf(request, None)
    return service


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except BoardsNotFound as error:
        raise HTTPException(404, "Not found.") from error
    except BoardsConflict as error:
        raise HTTPException(409, str(error)) from error
    except BoardsInvalid as error:
        raise HTTPException(422, str(error)) from error
    except OperationalError as error:
        raise HTTPException(409, "The Hub is busy. Try again.") from error


def _json(
    body: BaseModel | list[BaseModel] | dict[str, object] | None, status: int = 200
) -> JSONResponse:
    if isinstance(body, BaseModel):
        content: object = body.model_dump(mode="json")
    elif isinstance(body, list):
        content = [item.model_dump(mode="json") for item in body]
    else:
        content = body
    return JSONResponse(content, status_code=status, headers=_NO_STORE)


@router.post("/api/boards/blocks")
def save_block(request: Request, payload: BlockIn) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        saved = service.save_block(payload)
    return _json(saved, 201 if saved.created else 200)


@router.get("/api/boards/blocks")
def list_blocks(
    request: Request,
    week_id: str | None = None,
    provider: Literal["truelearn", "uworld"] | None = None,
    review_status: Literal["not_reviewed", "in_review", "reviewed"] | None = None,
    include_deleted: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JSONResponse:
    service = _service(request)
    with _errors():
        page = service.list_blocks(
            week_id=week_id,
            provider=provider,
            review_status=review_status,
            include_deleted=include_deleted,
            limit=limit,
            offset=offset,
        )
    return _json(page)


@router.patch("/api/boards/blocks/{block_id}")
def update_block(request: Request, block_id: str, patch: BlockPatch) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.update_block(block_id, patch))


@router.delete("/api/boards/blocks/{block_id}")
def delete_block(request: Request, block_id: str) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        week = service.delete_block(block_id)
    return _json({"week": None if week is None else week.model_dump(mode="json")})


@router.post("/api/boards/blocks/{block_id}/restore")
def restore_block(request: Request, block_id: str) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.restore_block(block_id))


@router.post("/api/boards/blocks/{block_id}/qids")
def add_missed_qids(request: Request, block_id: str, paste: QidPaste) -> JSONResponse:
    service = _mutation(request)
    raw = paste.raw_text if paste.raw_text is not None else "\n".join(paste.raw_qids or [])
    try:
        qids = parse_qids(raw)
    except InvalidQid as error:
        raise HTTPException(422, str(error)) from error
    with _errors():
        return _json(service.add_missed_qids(block_id, paste.provider, qids))


@router.get("/api/boards/blocks/{block_id}/qids")
def list_missed_qids(request: Request, block_id: str) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json(service.list_missed(block_id))


@router.patch("/api/boards/missed/{missed_id}")
def tag_missed(request: Request, missed_id: str, patch: MissedPatch) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.tag_missed(missed_id, patch))


@router.get("/api/boards/weeks")
def list_weeks(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json({"weeks": [week.model_dump(mode="json") for week in service.list_weeks()]})


@router.patch("/api/boards/weeks/{week_id}")
def update_week(request: Request, week_id: str, patch: WeekPatch) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.update_week(week_id, patch))
