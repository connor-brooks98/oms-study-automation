"""The Lab slides page and the API behind it."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response

from oms_hub.labs.service import (
    LAB_SUFFIXES,
    LabConflict,
    LabDeckOut,
    LabInvalid,
    LabNameIn,
    LabNotFound,
    LabService,
    LabsOut,
)
from oms_hub.web.routes import templates

router = APIRouter()


def _labs(request: Request) -> LabService:
    return cast(LabService, request.app.state.labs)


@contextmanager
def _answers() -> Iterator[None]:
    try:
        yield
    except LabNotFound as error:
        raise HTTPException(404, str(error)) from error
    except LabConflict as error:
        raise HTTPException(409, str(error)) from error
    except LabInvalid as error:
        raise HTTPException(422, str(error)) from error


@router.get("/labs", response_class=HTMLResponse)
def labs_page(request: Request) -> Response:
    return templates.TemplateResponse(
        request=request,
        name="labs.html",
        context={
            "courses": _labs(request).overview().courses,
            "accept": ",".join(LAB_SUFFIXES),
        },
    )


@router.get("/api/labs")
def labs(request: Request, response: Response) -> LabsOut:
    response.headers["Cache-Control"] = "private, no-store"
    return _labs(request).overview()


@router.post("/api/labs/{subject}", status_code=202)
def upload_lab(request: Request, subject: str, file: UploadFile) -> LabDeckOut:
    with _answers():
        return _labs(request).upload(subject, file.filename or "", file.file)


@router.patch("/api/labs/decks/{deck_id}")
def rename_lab(request: Request, deck_id: str, body: LabNameIn) -> LabDeckOut:
    with _answers():
        return _labs(request).rename(deck_id, body)


@router.post("/api/labs/decks/{deck_id}/retry", status_code=202)
def retry_lab(request: Request, deck_id: str) -> LabDeckOut:
    with _answers():
        return _labs(request).retry(deck_id)


@router.delete("/api/labs/decks/{deck_id}", status_code=204)
def delete_lab(request: Request, deck_id: str) -> None:
    with _answers():
        _labs(request).delete(deck_id)


@router.get("/labs/decks/{deck_id}/{kind}")
def lab_file(request: Request, deck_id: str, kind: Literal["pdf", "original"]) -> FileResponse:
    with _answers():
        path, name = _labs(request).file(deck_id, kind)
    is_pdf = path.suffix == ".pdf"
    return FileResponse(
        path,
        media_type="application/pdf" if is_pdf else "application/octet-stream",
        filename=name,
        content_disposition_type="inline" if is_pdf else "attachment",
        headers={"Cache-Control": "private, no-store"},
    )
