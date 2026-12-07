"""``/api/boards``: the Level 1 Hub JSON API (owner only; mutations need CSRF)."""

import csv
import io
import json
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal, cast

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from oms_hub.boards.qids import InvalidQid, parse_qids
from oms_hub.boards.schemas import (
    BlockIn,
    BlockPatch,
    EventIn,
    EventPatch,
    MissedPatch,
    QidPaste,
    QueueDecision,
    SettingsPatch,
    WeekPatch,
)
from oms_hub.boards.service import (
    BoardsConflict,
    BoardsInvalid,
    BoardsNotFound,
    BoardsService,
    CapExceeded,
)
from oms_hub.models import Base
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


@router.get("/api/boards/queue")
def queue(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json(service.queue())


@router.post("/api/boards/queue/approve")
def decide_queue(request: Request, decision: QueueDecision) -> JSONResponse:
    service = _mutation(request)
    try:
        with _errors():
            return _json(service.decide_queue(decision))
    except CapExceeded as error:
        return _json({"detail": str(error), "remaining_today": error.remaining}, 409)


@router.get("/api/boards/today")
def today(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json(service.today())


@router.get("/api/boards/settings")
def settings(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json(service.settings())


@router.patch("/api/boards/settings")
def update_settings(request: Request, patch: SettingsPatch) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.update_settings(patch))


@router.get("/api/boards/events")
def events(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json({"events": [event.model_dump(mode="json") for event in service.events()]})


@router.post("/api/boards/events")
def add_event(request: Request, event: EventIn) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.add_event(event), 201)


@router.patch("/api/boards/events/{external_id}")
def update_event(request: Request, external_id: str, patch: EventPatch) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.update_event(external_id, patch))


@router.delete("/api/boards/events/{external_id}")
def delete_event(request: Request, external_id: str) -> Response:
    service = _mutation(request)
    with _errors():
        service.delete_event(external_id)
    return Response(status_code=204, headers=_NO_STORE)


@router.get("/api/boards/export")
def export(request: Request, format: Literal["json", "csv"] = "json") -> Response:
    service = _service(request)
    with _errors():
        tables = service.export_tables()
        stamp = service.export_stamp()
    if format == "json":
        name = f"study-hub-boards-{stamp}.json"
        body = json.dumps(tables, indent=2).encode()
        media = "application/json"
    else:
        name = f"study-hub-boards-{stamp}.zip"
        body = _csv_zip(tables)
        media = "application/zip"
    return Response(
        body,
        media_type=media,
        headers={**_NO_STORE, "Content-Disposition": f'attachment; filename="{name}"'},
    )


def _csv_zip(tables: dict[str, list[dict[str, object]]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, rows in tables.items():
            text = io.StringIO()
            columns = [column.name for column in Base.metadata.tables[name].columns]
            writer = csv.DictWriter(text, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
            archive.writestr(f"{name}.csv", text.getvalue())
    return buffer.getvalue()
