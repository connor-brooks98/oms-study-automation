"""TrueLearn report upload, matching status and the card approval page."""

from typing import Annotated, Literal, cast

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from oms_hub.boards.report_match import ReportService
from oms_hub.boards.routes import _errors, _json, _last_sync, _mutation, _page, _service
from oms_hub.boards.truelearn_report import MAX_REPORT_BYTES, ReportUnreadable, parse_report

router = APIRouter()


class CardChoice(BaseModel):
    card_ids: list[int] = Field(min_length=1, max_length=500)


class Decision(BaseModel):
    decision: Literal["good", "bad"] | None


class Reword(BaseModel):
    query: str = Field(min_length=1, max_length=300)


def _reports(request: Request, *, mutate: bool = False) -> ReportService:
    if mutate:
        _mutation(request)
    else:
        _service(request)
    return cast(ReportService, request.app.state.report_service)


@router.post("/api/boards/reports")
def upload_report(request: Request, report: Annotated[UploadFile, File()]) -> JSONResponse:
    """Read the missed topics. The PDF itself is never stored."""
    service = _reports(request, mutate=True)
    data = report.file.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        raise HTTPException(413, "That PDF is too large for a TrueLearn report.")
    try:
        parsed = parse_report(data)
    except ReportUnreadable as error:
        raise HTTPException(422, str(error)) from error
    with _errors():
        return _json({"id": service.add(parsed)}, 201)


@router.post("/api/boards/practice-topics")
def match_practice_topics(request: Request) -> JSONResponse:
    service = _reports(request, mutate=True)
    with _errors():
        return _json({"id": service.add_practice()}, 201)


@router.get("/api/boards/reports/{report_id}")
def report_status(request: Request, report_id: str) -> JSONResponse:
    service = _reports(request)
    with _errors():
        return _json({"status": service.status(report_id)})


@router.post("/api/boards/reports/{report_id}/retry")
def retry_report(request: Request, report_id: str) -> JSONResponse:
    service = _reports(request, mutate=True)
    with _errors():
        service.retry(report_id)
        return _json({"id": report_id})


@router.post("/api/boards/reports/{report_id}/queue")
def queue_report_cards(request: Request, report_id: str, body: CardChoice) -> JSONResponse:
    """Put the chosen cards in the Anki queue; the page then sends the returned items."""
    service = _reports(request, mutate=True)
    with _errors():
        return _json({"item_ids": service.queue_cards(report_id, body.card_ids)})


@router.post("/api/boards/report-matches/{match_id}/decision")
def decide_match(request: Request, match_id: str, body: Decision) -> JSONResponse:
    service = _reports(request, mutate=True)
    with _errors():
        service.decide(match_id, body.decision)
        return _json({"decision": body.decision})


@router.post("/api/boards/report-misses/{miss_id}/search")
def reword_miss(request: Request, miss_id: str, body: Reword) -> JSONResponse:
    service = _reports(request, mutate=True)
    with _errors():
        return _json({"id": service.reword(miss_id, body.query)})


@router.get("/boards/reports", response_class=HTMLResponse)
def reports_page(request: Request) -> HTMLResponse:
    service = _reports(request)
    return _page(
        request,
        "boards_reports.html",
        {
            "reports": service.list_reports(),
            "cards_refreshed": _last_sync(service.cards_refreshed_at() or ""),
        },
    )


@router.get("/boards/reports/{report_id}", response_class=HTMLResponse)
def report_page(request: Request, report_id: str) -> HTMLResponse:
    service = _reports(request)
    with _errors():
        report = service.detail(report_id)
    return _page(
        request,
        "boards_report.html",
        {"report": report, "queue": _service(request).queue()},
    )
