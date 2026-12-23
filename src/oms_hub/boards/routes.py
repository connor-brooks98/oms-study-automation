"""``/api/boards``: the Level 1 Hub JSON API (owner only; mutations need CSRF)."""

import csv
import io
import json
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal, cast, get_args
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError

from oms_hub.boards.analytics import (
    AnalyticsFilters,
    AnalyticsSummary,
    GridCell,
    summarize,
    tier_for,
)
from oms_hub.boards.analytics_store import load_facts
from oms_hub.boards.anki_sync import AnkiSender, PullResult
from oms_hub.boards.assessments import AssessmentsService
from oms_hub.boards.blueprint import load_blueprint
from oms_hub.boards.charts import score_line, stacked_bars
from oms_hub.boards.clock import EASTERN, parse_utc_iso
from oms_hub.boards.models import PLAN_FLAGS, PROVIDER_NAMES, PROVIDERS
from oms_hub.boards.pacing import PlanDay
from oms_hub.boards.qids import InvalidQid, parse_qids
from oms_hub.boards.related import dismiss_suggestion, queue_suggestion, suggestions_for_block
from oms_hub.boards.schemas import (
    AssessmentIn,
    AssessmentPatch,
    BlockIn,
    BlockPatch,
    DayOverrideIn,
    DisciplineTag,
    EventIn,
    EventOut,
    EventPatch,
    MissedPatch,
    PacingPatch,
    Provider,
    QidPaste,
    QueueDecision,
    QueueSend,
    SendOut,
    SettingsPatch,
    SystemTag,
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
templates = Jinja2Templates(directory=str(Path(__file__).parents[1] / "web" / "templates"))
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


def _assessments(request: Request, *, mutate: bool = False) -> AssessmentsService:
    _owner(request)
    service = cast(AssessmentsService, request.app.state.assessments_service)
    if mutate:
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


def _analytics_filters(
    provider: Provider | None,
    selection_mode: Literal["mixed", "targeted", "all"],
    timing_mode: Literal["timed", "untimed", "all"],
    pass_type: Literal["first_pass", "repeat", "mixed", "all"],
    days: Literal[14, 30] | None,
) -> AnalyticsFilters:
    return AnalyticsFilters(
        provider=provider,
        selection_mode=selection_mode,
        timing_mode=timing_mode,
        pass_type=pass_type,
        days=days,
    )


@router.get("/api/boards/analytics/summary")
def analytics_summary(
    request: Request,
    provider: Provider | None = None,
    selection_mode: Literal["mixed", "targeted", "all"] = "mixed",
    timing_mode: Literal["timed", "untimed", "all"] = "timed",
    pass_type: Literal["first_pass", "repeat", "mixed", "all"] = "first_pass",
    days: Literal[14, 30] | None = None,
) -> JSONResponse:
    service = _service(request)
    filters = _analytics_filters(provider, selection_mode, timing_mode, pass_type, days)
    today = service.eastern_today()
    blocks, misses = load_facts(service.database, filters, today)
    return _json(summarize(blocks, misses, filters, today, load_blueprint()))


@router.get("/api/boards/analytics/blueprint")
def analytics_blueprint(
    request: Request,
    provider: Provider | None = None,
    selection_mode: Literal["mixed", "targeted", "all"] = "mixed",
    timing_mode: Literal["timed", "untimed", "all"] = "timed",
    pass_type: Literal["first_pass", "repeat", "mixed", "all"] = "first_pass",
    days: Literal[14, 30] | None = None,
) -> JSONResponse:
    service = _service(request)
    filters = _analytics_filters(provider, selection_mode, timing_mode, pass_type, days)
    today = service.eastern_today()
    blueprint = load_blueprint()
    blocks, misses = load_facts(service.database, filters, today)
    summary = summarize(blocks, misses, filters, today, blueprint)
    content = summary.model_dump(mode="json")
    return _json(
        {
            "blueprint_version": blueprint.version,
            "dim1_table": content["dim1_table"],
            "dim2_table": content["dim2_table"],
        }
    )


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
    provider: Provider | None = None,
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


@router.post("/api/boards/related/{suggestion_id}/queue")
def queue_related(request: Request, suggestion_id: str) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json({"status": queue_suggestion(service, suggestion_id)})


@router.post("/api/boards/related/{suggestion_id}/dismiss")
def dismiss_related(request: Request, suggestion_id: str) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json({"status": dismiss_suggestion(service, suggestion_id)})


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


@router.post("/api/boards/queue/send")
def send_queue(request: Request, body: QueueSend) -> JSONResponse:
    """Unsuspend the chosen cards now, in the Anki on the computer the Hub runs on."""
    service = _mutation(request)
    sender = cast(AnkiSender, request.app.state.boards_sender)
    with _errors():
        ids = body.item_ids or service.waiting_block_items(cast(str, body.block_id))
        return _json(_send_out(sender.send(service, ids)))


def _send_out(result: PullResult) -> SendOut:
    cards, active, waiting = result.cards_unsuspended, len(result.already_active), result.waiting
    if not result.asked:
        message = "Nothing left to send: these cards were already sent or skipped."
    elif not result.anki_open:
        message = (
            "Anki didn't open on the mini. Your choices are saved, and the cards will be "
            "unsuspended after it's open."
        )
    else:
        parts = []
        if cards:
            parts.append(f"{cards} card{'' if cards == 1 else 's'} unsuspended on the mini.")
        if active:
            parts.append(f"{active} match{'' if active == 1 else 'es'} already active.")
        if waiting:
            parts.append(
                f"{waiting} match{'' if waiting == 1 else 'es'} not done yet; "
                "the Hub keeps trying every 15 minutes while Anki is open."
            )
        if result.sync_started:
            parts.append("Now sync Anki on your other computer to get them there.")
        elif cards:
            parts.append("Anki on the mini didn't start its sync, so sync it there first.")
        message = " ".join(parts)
    return SendOut(
        anki_open=result.anki_open,
        cards_unsuspended=cards,
        already_active=active,
        waiting=waiting,
        sync_started=result.sync_started,
        message=message,
    )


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


@router.post("/api/boards/events/{external_id}/keep")
def keep_event(request: Request, external_id: str) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.keep_event(external_id))


@router.post("/api/boards/events/{external_id}/dismiss")
def dismiss_event(request: Request, external_id: str) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.dismiss_event(external_id))


@router.get("/api/boards/calendar/status")
def calendar_status(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json(service.calendar_status())


@router.get("/api/boards/plan")
def get_plan(request: Request) -> JSONResponse:
    service = _service(request)
    with _errors():
        return _json(service.dedicated_plan())


@router.post("/api/boards/plan/recalculate")
def recalculate_plan(request: Request, patch: PacingPatch) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.update_pacing(patch))


@router.patch("/api/boards/plan/day/{day}")
def set_plan_day(request: Request, day: date, body: DayOverrideIn) -> JSONResponse:
    service = _mutation(request)
    with _errors():
        return _json(service.set_day_override(day, body))


@router.delete("/api/boards/plan/day/{day}")
def clear_plan_day(request: Request, day: date) -> Response:
    service = _mutation(request)
    with _errors():
        service.clear_day_override(day)
    return Response(status_code=204, headers=_NO_STORE)


@router.get("/api/boards/assessments")
def list_assessments(request: Request) -> JSONResponse:
    service = _assessments(request)
    with _errors():
        rows = service.list()
    return _json({"assessments": [row.model_dump(mode="json") for row in rows]})


@router.get("/api/boards/assessments/banner")
def clearance_banner(request: Request) -> JSONResponse:
    service = _assessments(request)
    with _errors():
        return _json(service.clearance_banner())


@router.post("/api/boards/assessments")
def create_assessment(request: Request, body: AssessmentIn) -> JSONResponse:
    service = _assessments(request, mutate=True)
    with _errors():
        return _json(service.create(body), 201)


@router.patch("/api/boards/assessments/{assessment_id}")
def update_assessment(request: Request, assessment_id: str, patch: AssessmentPatch) -> JSONResponse:
    service = _assessments(request, mutate=True)
    with _errors():
        return _json(service.update(assessment_id, patch))


@router.delete("/api/boards/assessments/{assessment_id}")
def delete_assessment(request: Request, assessment_id: str) -> Response:
    service = _assessments(request, mutate=True)
    with _errors():
        service.delete(assessment_id)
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


_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _csv_cell(value: object) -> object:
    """Keep a spreadsheet from running a text cell as a formula."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def _csv_zip(tables: dict[str, list[dict[str, object]]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, rows in tables.items():
            text = io.StringIO()
            columns = [column.name for column in Base.metadata.tables[name].columns]
            writer = csv.DictWriter(text, fieldnames=columns)
            writer.writeheader()
            writer.writerows({key: _csv_cell(value) for key, value in row.items()} for row in rows)
            archive.writestr(f"{name}.csv", text.getvalue())
    return buffer.getvalue()


# -- pages -----------------------------------------------------------------

_REVIEW_LABELS = {"not_reviewed": "Not reviewed", "in_review": "In review", "reviewed": "Reviewed"}


def _last_sync(value: str) -> str:
    if not value:
        return "Never"
    moment = parse_utc_iso(value).astimezone(EASTERN)
    return moment.strftime("%b %-d, %-I:%M %p").replace("AM", "am").replace("PM", "pm")


def _hours_since(moment: datetime | None, now: datetime) -> int | None:
    """Whole hours from ``moment`` to ``now`` (never negative); ``None`` when never."""
    if moment is None:
        return None
    return max(0, int((now - moment).total_seconds() // 3600))


def _page(request: Request, name: str, context: dict[str, object]) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request, name=name, context=context, headers=_NO_STORE
    )


def _plan_weeks(days: list[PlanDay]) -> list[tuple[date, list[PlanDay | None]]]:
    """Monday-to-Sunday rows of consecutive plan days; ``None`` pads the first and last week."""
    weeks: list[tuple[date, list[PlanDay | None]]] = []
    for day in days:
        weekday = day.plan_date.weekday()
        if not weeks or weekday == 0:
            weeks.append((day.plan_date - timedelta(days=weekday), [None] * weekday))
        weeks[-1][1].append(day)
    if weeks:
        weeks[-1][1].extend([None] * (7 - len(weeks[-1][1])))
    return weeks


@router.get("/boards", response_class=HTMLResponse)
def today_page(request: Request) -> HTMLResponse:
    service = _service(request)
    today = service.today()
    weeks = service.list_weeks()
    pacing = service.pacing_settings()
    dedicated_day = dedicated_conflict = None
    if pacing.dedicated_start_date <= today.today <= pacing.target_exam_date:
        plan = service.dedicated_plan()
        dedicated_day = next((day for day in plan.days if day.plan_date == today.today), None)
        dedicated_conflict = plan.conflict
    return _page(
        request,
        "boards_today.html",
        {
            "today": today,
            "first_week": weeks[0] if weeks else None,
            "last_sync": _last_sync(today.queue_summary.last_mac_pull_at),
            "dedicated_day": dedicated_day,
            "dedicated_conflict": dedicated_conflict,
        },
    )


@router.get("/boards/log", response_class=HTMLResponse)
def log_page(
    request: Request,
    block: str | None = None,
    undone: str | None = None,
    duplicate: bool = False,
    provider: str = "",
    review_status: str = "",
    week_id: str = "",
) -> HTMLResponse:
    service = _service(request)
    filters = {
        "provider": provider if provider in PROVIDERS else "",
        "review_status": review_status if review_status in _REVIEW_LABELS else "",
        "week_id": week_id,
    }
    weeks = service.list_weeks()
    today = service.eastern_today()
    week = next((item for item in weeks if item.start_date <= today <= item.end_date), None)
    blocks = service.list_blocks(
        week_id=filters["week_id"] or None,
        provider=filters["provider"] or None,
        review_status=filters["review_status"] or None,
        limit=100,
    )
    selected = missed = None
    related: dict[str, list[Any]] = {}
    if block:
        try:
            selected = service.find_block(block)
            missed = service.list_missed(block)
            related = suggestions_for_block(service, block)
        except BoardsNotFound:
            selected = missed = None
    return _page(
        request,
        "boards_log.html",
        {
            "today": today,
            "week": week,
            "weeks": weeks,
            "default_mode": week.required_mode if week else "timed",
            "default_attempted": 40,
            "blocks": blocks,
            "filters": filters,
            "filtered": any(filters.values()),
            "selected": selected,
            "missed": missed,
            "related": related,
            "undone": undone,
            "duplicate": duplicate,
            "review_labels": _REVIEW_LABELS,
            "system_tags": get_args(SystemTag),
            "discipline_tags": get_args(DisciplineTag),
            "blueprint": load_blueprint(),
        },
    )


@router.get("/boards/queue", response_class=HTMLResponse)
def queue_page(request: Request) -> HTMLResponse:
    service = _service(request)
    queue_state = service.queue()
    return _page(
        request,
        "boards_queue.html",
        {
            "queue": queue_state,
            "last_sync": _last_sync(queue_state.last_mac_pull_at),
            "index_size": service.anking_index_size(),
        },
    )


def _split_events(events: list[EventOut]) -> tuple[list[EventOut], list[EventOut]]:
    """Plan page list only (R10): past calendar events are hidden, and calendar
    events flagged normal go to a collapsed "Other calendar events" list."""
    shown = [e for e in events if not (e.source == "ics" and e.days < 0)]
    other = [e for e in shown if e.source == "ics" and e.capacity_flag == "normal"]
    main = [e for e in shown if not (e.source == "ics" and e.capacity_flag == "normal")]
    return main, other


@router.get("/boards/plan", response_class=HTMLResponse)
def plan_page(request: Request) -> HTMLResponse:
    service = _service(request)
    plan = service.dedicated_plan()
    calendar = service.calendar_status()
    events, other_events = _split_events(service.events())
    return _page(
        request,
        "boards_plan.html",
        {
            "calendar": calendar,
            "calendar_hours": _hours_since(calendar.last_calendar_sync_at, service.now()),
            "weeks": service.list_weeks(),
            "events": events,
            "other_events": other_events,
            "settings": service.settings(),
            "pacing": service.pacing_settings(),
            "plan": plan,
            "plan_weeks": _plan_weeks(plan.days),
            "plan_flags": PLAN_FLAGS,
        },
    )


# -- Strengths & Blueprint ---------------------------------------------------

_ANALYTICS_PATH = "/boards/analytics"
_DEFAULT_FILTERS = AnalyticsFilters()
_MODE_CHIPS: tuple[tuple[str, tuple[str, str, str]], ...] = (
    ("Timed mixed", ("mixed", "timed", "first_pass")),
    ("Untimed mixed", ("mixed", "untimed", "first_pass")),
    ("Targeted", ("targeted", "all", "first_pass")),
    ("All modes", ("all", "all", "all")),
)
_TIMEFRAME_CHIPS: tuple[tuple[str, Literal[14, 30] | None], ...] = (
    ("All", None),
    ("30d", 30),
    ("14d", 14),
)
_PASS_WORDS = {"first_pass": "first-pass", "repeat": "repeat", "mixed": "mixed-pass", "all": ""}
_ERROR_SERIES = (
    ("knowledge", "Knowledge"),
    ("reasoning", "Reasoning"),
    ("test_taking", "Test-taking"),
    ("untyped", "Untyped"),
)


def _one(value: str, allowed: tuple[str, ...], default: str) -> str:
    return value if value in allowed else default


def _page_filters(
    provider: str, selection_mode: str, timing_mode: str, pass_type: str, days: str
) -> AnalyticsFilters:
    """Like the API's filters, but a bad value falls back to its default instead of a 422."""
    return AnalyticsFilters(
        provider=cast(Provider, provider) if provider in PROVIDERS else None,
        selection_mode=cast(
            Literal["mixed", "targeted", "all"],
            _one(selection_mode, ("mixed", "targeted", "all"), _DEFAULT_FILTERS.selection_mode),
        ),
        timing_mode=cast(
            Literal["timed", "untimed", "all"],
            _one(timing_mode, ("timed", "untimed", "all"), _DEFAULT_FILTERS.timing_mode),
        ),
        pass_type=cast(
            Literal["first_pass", "repeat", "mixed", "all"],
            _one(pass_type, ("first_pass", "repeat", "mixed", "all"), _DEFAULT_FILTERS.pass_type),
        ),
        days=14 if days == "14" else 30 if days == "30" else None,
    )


def _analytics_href(filters: AnalyticsFilters) -> str:
    """The page URL for ``filters``; values left at their defaults are not repeated."""
    query: dict[str, object] = {}
    if filters.provider is not None:
        query["provider"] = filters.provider
    for name in ("selection_mode", "timing_mode", "pass_type", "days"):
        value = getattr(filters, name)
        if value != getattr(_DEFAULT_FILTERS, name):
            query[name] = value
    return f"{_ANALYTICS_PATH}?{urlencode(query)}" if query else _ANALYTICS_PATH


def _filter_chips(filters: AnalyticsFilters) -> list[tuple[str, list[tuple[str, str, bool]]]]:
    """Three chip groups; each chip changes its own group and keeps the other two."""
    banks: list[tuple[str, Provider | None]] = [("All", None)]
    banks += [(name, cast(Provider, code)) for code, name in PROVIDER_NAMES.items()]
    mode = (filters.selection_mode, filters.timing_mode, filters.pass_type)
    return [
        (
            "Bank",
            [
                (label, _analytics_href(replace(filters, provider=code)), filters.provider == code)
                for label, code in banks
            ],
        ),
        (
            "Mode",
            [
                (
                    label,
                    _analytics_href(
                        replace(
                            filters,
                            selection_mode=cast(Any, chip[0]),
                            timing_mode=cast(Any, chip[1]),
                            pass_type=cast(Any, chip[2]),
                        )
                    ),
                    mode == chip,
                )
                for label, chip in _MODE_CHIPS
            ],
        ),
        (
            "Timeframe",
            [
                (label, _analytics_href(replace(filters, days=days)), filters.days == days)
                for label, days in _TIMEFRAME_CHIPS
            ],
        ),
    ]


def _filter_words(filters: AnalyticsFilters) -> str:
    kinds = [
        _PASS_WORDS[filters.pass_type],
        "" if filters.timing_mode == "all" else filters.timing_mode,
        "" if filters.selection_mode == "all" else filters.selection_mode,
    ]
    blocks = ", ".join(word for word in kinds if word) or "all"
    bank = PROVIDER_NAMES[filters.provider] if filters.provider else "all banks"
    span = f"last {filters.days} days" if filters.days else "all time"
    return f"Showing {blocks} blocks from {bank}, {span}."


def _grid_rows(cells: list[GridCell]) -> tuple[list[str], list[tuple[str, list[GridCell | None]]]]:
    """System rows by discipline columns, in tag order, for the tags that have misses."""
    by_key = {(cell.system, cell.discipline): cell for cell in cells}
    systems = [tag for tag in get_args(SystemTag) if any(c.system == tag for c in cells)]
    columns = [tag for tag in get_args(DisciplineTag) if any(c.discipline == tag for c in cells)]
    return columns, [
        (system, [by_key.get((system, discipline)) for discipline in columns]) for system in systems
    ]


def _hidden_text(has_blocks: bool, logged: int) -> str | None:
    """When the filter keeps no block but some are logged, say how many it hides."""
    if has_blocks or not logged:
        return None
    noun, verb = ("block", "is") if logged == 1 else ("blocks", "are")
    return f"{logged} logged {noun} {verb} hidden by this filter. Try another mode."


def _analytics_context(
    summary: AnalyticsSummary, filters: AnalyticsFilters, logged: int
) -> dict[str, object]:
    columns, rows = _grid_rows(summary.grid)
    has_blocks = bool(summary.accuracy_trend)
    logged_errors = sum(
        week.knowledge + week.reasoning + week.test_taking + week.untyped
        for week in summary.error_type_trend
    )
    accuracy = [(week.week_start, week.pct) for week in summary.accuracy_trend]
    return {
        "summary": summary,
        "chips": _filter_chips(filters),
        "filter_words": _filter_words(filters),
        "has_blocks": has_blocks,
        "hidden_text": _hidden_text(has_blocks, logged),
        "grid_columns": columns,
        "grid_rows": rows,
        "error_chart": stacked_bars(summary.error_type_trend) if logged_errors else None,
        "error_series": _ERROR_SERIES,
        "omm_tier": tier_for(summary.omm_row.total),
        "accuracy_chart": (
            score_line(accuracy, thresholds=(), y_range=(0, 100), title="Accuracy")
            if accuracy
            else None
        ),
    }


@router.get("/boards/analytics", response_class=HTMLResponse)
def analytics_page(
    request: Request,
    provider: str = "",
    selection_mode: str = "",
    timing_mode: str = "",
    pass_type: str = "",
    days: str = "",
) -> HTMLResponse:
    service = _service(request)
    filters = _page_filters(provider, selection_mode, timing_mode, pass_type, days)
    today = service.eastern_today()
    blocks, misses = load_facts(service.database, filters, today)
    summary = summarize(blocks, misses, filters, today, load_blueprint())
    return _page(
        request, "boards_analytics.html", _analytics_context(summary, filters, len(blocks))
    )


# -- Assessments & Clearance -------------------------------------------------

_CLEARANCE_LABELS = {
    "pending": "Pending",
    "cleared": "Cleared",
    "remediation": "Remediation",
    "not_applicable": "Not applicable",
}
_ASSESSMENT_TYPE_LABELS = {
    "truelearn_midterm": "TrueLearn midterm",
    "comsae": "COMSAE",
    "uworld_sa": "UWorld self-assessment",
    "other": "Other",
}


@router.get("/boards/assessments", response_class=HTMLResponse)
def assessments_page(request: Request) -> HTMLResponse:
    service = _assessments(request)
    rows = service.list()
    comsae = [
        (row.exam_date, row.score_value)
        for row in rows
        if row.exam_type == "comsae"
        and row.score_unit == "comsae_3digit"
        and row.score_value is not None
    ]
    return _page(
        request,
        "boards_assessments.html",
        {
            "assessments": rows,
            "banner": service.clearance_banner(),
            "comsae_chart": score_line(comsae, title="COMSAE scores") if comsae else None,
            "percent_scores": [
                row for row in rows if row.score_unit == "percent" and row.score_value is not None
            ],
            "blueprint": load_blueprint(),
            "clearance_labels": _CLEARANCE_LABELS,
            "type_labels": _ASSESSMENT_TYPE_LABELS,
        },
    )
