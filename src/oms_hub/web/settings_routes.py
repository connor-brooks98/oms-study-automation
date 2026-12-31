import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, cast
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from oms_hub.llm.catalog import FALLBACK_MODELS
from oms_hub.llm.domain import DiagnosticSource, LLMRequestError
from oms_hub.llm.repository import LLMSettingsRepository
from oms_hub.llm.service import LLMService
from oms_hub.repositories import CatalogRepository
from oms_hub.tracker_preview import TrackerPreview, TrackerPreviewService
from oms_hub.transcripts.prompt import STARTER_PROMPT, PromptInvalid, TranscriptPromptStore
from oms_hub.web.llm_schemas import CredentialUpdate, ModelUpdate, PromptUpdate

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
router = APIRouter(prefix="/settings")
api_router = APIRouter(prefix="/api/settings")
logger = logging.getLogger(__name__)

_MAX_TRACKER_BYTES = 25 * 1024 * 1024
_MODEL_CACHE_TTL_SECONDS = 3600.0
_model_cache: dict[str, tuple[float, tuple[str, ...]]] = {}
_model_cache_lock = threading.Lock()
_OPENAI = "openai"


def _cached_models() -> tuple[str, ...] | None:
    with _model_cache_lock:
        entry = _model_cache.get(_OPENAI)
    if entry is None:
        return None
    cached_at, models = entry
    if time.monotonic() - cached_at > _MODEL_CACHE_TTL_SECONDS:
        return None
    return models


def _cache_models(models: tuple[str, ...]) -> None:
    with _model_cache_lock:
        _model_cache[_OPENAI] = (time.monotonic(), models)


def _service(request: Request) -> TrackerPreviewService:
    return TrackerPreviewService(
        CatalogRepository(request.app.state.database),
        request.app.state.settings.data_dir / "tracker-previews",
    )


def _preview_courses(preview: TrackerPreview) -> tuple[dict[str, object], ...]:
    grouped: dict[str, dict[int, list[object]]] = {}
    for lecture in preview.detected:
        grouped.setdefault(lecture.subject, {}).setdefault(
            lecture.exam_number,
            [],
        ).append(lecture)
    return tuple(
        {
            "name": subject,
            "lecture_count": sum(len(lectures) for lectures in exams.values()),
            "exams": tuple(
                {
                    "number": exam_number,
                    "lectures": tuple(exams[exam_number]),
                }
                for exam_number in sorted(exams)
            ),
        }
        for subject, exams in sorted(grouped.items())
    )


@router.get("", response_class=HTMLResponse)
def settings_page(request: Request) -> HTMLResponse:
    prompt = _prompts(request).latest()
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={
            "openai": _llm_settings(request).get(),
            "sonnet_cleans": request.app.state.settings.transcript_cleaner == "sonnet",
            "configured": _llm_service(request).credential_configured(),
            "prompt": prompt,
            "prompt_text": prompt.text if prompt is not None else STARTER_PROMPT,
        },
    )


@router.post("/openai/credential")
def save_openai_credential(request: Request, update: CredentialUpdate) -> JSONResponse:
    if update.credential.strip():
        _llm_service(request).save_credential(update.credential)
        _llm_settings(request).clear_test()
    return _no_store({"configured": _llm_service(request).credential_configured()})


@router.post("/openai/model")
def save_openai_model(request: Request, update: ModelUpdate) -> JSONResponse:
    try:
        preference = _llm_settings(request).set_model(update.model)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return _no_store({"model": preference.model})


@router.post("/openai/test")
def test_openai_connection(request: Request) -> JSONResponse:
    correlation_id = str(uuid4())
    tested_at = datetime.now(UTC).isoformat()
    model = _llm_settings(request).get().model
    try:
        connection = _llm_service(request).test_connection()
    except LLMRequestError as error:
        return _failed_test(
            request, correlation_id, tested_at, model, error.source, str(error), error
        )
    except Exception as error:  # noqa: BLE001 - HTTP boundary is sanitized
        logger.error(
            "OpenAI connection test internal failure correlation=%s model=%s exception_type=%s",
            correlation_id,
            model,
            type(error).__name__,
        )
        return _failed_test(
            request,
            correlation_id,
            tested_at,
            model,
            DiagnosticSource.STUDY_HUB,
            "Study Hub could not complete the connection test",
            None,
        )
    _llm_settings(request).record_test(
        state="connected",
        tested_at=tested_at,
        provider_request_id=connection.request_id,
    )
    logger.info(
        "OpenAI connection test succeeded correlation=%s model=%s request_id=%s",
        correlation_id,
        connection.model,
        connection.request_id,
    )
    return _no_store(
        {
            "state": "connected",
            "tested_at": tested_at,
            "correlation_id": correlation_id,
            "provider_request_id": connection.request_id,
            "diagnostic": None,
        }
    )


def _failed_test(
    request: Request,
    correlation_id: str,
    tested_at: str,
    model: str,
    source: DiagnosticSource,
    message: str,
    error: LLMRequestError | None,
) -> JSONResponse:
    http_status = error.http_status if error is not None else None
    request_id = error.provider_request_id if error is not None else None
    _llm_settings(request).record_test(
        state="failed",
        tested_at=tested_at,
        diagnostic_source=source.value,
        diagnostic_message=message,
        http_status=http_status,
        provider_request_id=request_id,
    )
    if error is not None:
        logger.info(
            "OpenAI connection test failed correlation=%s model=%s source=%s status=%s "
            "request_id=%s",
            correlation_id,
            model,
            source.value,
            http_status,
            request_id,
        )
    return _no_store(
        {
            "state": "failed",
            "tested_at": tested_at,
            "correlation_id": correlation_id,
            "provider_request_id": request_id,
            "diagnostic": _diagnostic(source, message, http_status),
        }
    )


@router.post("/transcript-prompt")
def save_transcript_prompt(request: Request, update: PromptUpdate) -> JSONResponse:
    store = _prompts(request)
    previous = store.latest()
    try:
        saved = store.save(update.text)
    except PromptInvalid as error:
        raise HTTPException(422, str(error)) from error
    return _no_store(
        {
            "version": saved.number,
            "sha256": saved.sha256,
            "created_at": saved.created_at,
            "changed": previous is None or previous.number != saved.number,
        }
    )


@router.post("/tracker/preview")
async def preview_tracker(
    request: Request,
    workbook: Annotated[UploadFile, File()],
) -> Response:
    filename = Path(workbook.filename or "").name
    if Path(filename).suffix.casefold() != ".xlsx":
        raise HTTPException(415, "tracker must be an .xlsx workbook")
    incoming_root = request.app.state.settings.data_dir / "tracker-previews" / "incoming"
    incoming_root.mkdir(parents=True, exist_ok=True)
    incoming = incoming_root / f"{uuid4()}.xlsx"
    size = 0
    try:
        with incoming.open("xb") as output:
            while chunk := await workbook.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_TRACKER_BYTES:
                    raise HTTPException(413, "tracker workbook is too large")
                output.write(chunk)
        preview = _service(request).preview(incoming, source_name=filename)
        if "application/json" in request.headers.get("accept", "").casefold():
            return JSONResponse(preview.public_dict())
        courses = _preview_courses(preview)
        return templates.TemplateResponse(
            request=request,
            name="tracker_preview.html",
            context={
                "preview": preview,
                "courses": courses,
                "course_count": len(courses),
                "exam_count": len(
                    {
                        (lecture.subject, lecture.exam_number)
                        for lecture in preview.detected
                    }
                ),
            },
        )
    finally:
        incoming.unlink(missing_ok=True)


@router.post("/tracker/apply")
def apply_tracker(
    request: Request,
    preview_id: Annotated[str, Form()],
) -> RedirectResponse:
    try:
        _service(request).apply(preview_id)
    except (ValueError, FileNotFoundError, json.JSONDecodeError) as error:
        raise HTTPException(409, str(error)) from error
    return RedirectResponse("/", status_code=303)


@api_router.get("/openai/models")
def list_openai_models(request: Request) -> JSONResponse:
    fallback = _no_store({"models": list(FALLBACK_MODELS), "source": "fallback"})
    if not _llm_service(request).credential_configured():
        return fallback
    cached = _cached_models()
    if cached is not None:
        return _no_store({"models": list(cached), "source": "live"})
    try:
        models = _llm_service(request).list_models()
    except LLMRequestError:
        return fallback
    _cache_models(models)
    return _no_store({"models": list(models), "source": "live"})


def _llm_service(request: Request) -> LLMService:
    return cast(LLMService, request.app.state.llm_service)


def _llm_settings(request: Request) -> LLMSettingsRepository:
    return cast(LLMSettingsRepository, request.app.state.llm_settings)


def _prompts(request: Request) -> TranscriptPromptStore:
    return cast(TranscriptPromptStore, request.app.state.transcript_prompt)


def _no_store(payload: dict[str, object]) -> JSONResponse:
    return JSONResponse(
        payload,
        headers={"Cache-Control": "no-store"},
    )


def _diagnostic(
    source: DiagnosticSource,
    message: str,
    http_status: int | None,
) -> dict[str, object]:
    next_actions = {
        DiagnosticSource.STUDY_HUB: (
            "Check the Study Hub service log using the correlation ID."
        ),
        DiagnosticSource.NETWORK: (
            "Check this computer's internet connection, DNS, and clock."
        ),
        DiagnosticSource.AUTHENTICATION: (
            "Replace the OpenAI API key and test again."
        ),
        DiagnosticSource.MODEL: (
            "Choose a model available to your OpenAI account."
        ),
        DiagnosticSource.REQUEST: (
            "Check the model name, then try again."
        ),
        DiagnosticSource.QUOTA: (
            "Check OpenAI billing, quota, and rate limits."
        ),
        DiagnosticSource.SERVICE: (
            "Check status.openai.com and try again."
        ),
    }
    return {
        "source": source.value,
        "message": message,
        "http_status": http_status,
        "next_action": next_actions[source],
    }
