import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from oms_hub import __version__
from oms_hub.boards.anki_sync import AnkiSender
from oms_hub.boards.assessments import AssessmentsService
from oms_hub.boards.card_search import CARD_COPY_NAME, CardSearch
from oms_hub.boards.claude_picks import TIMEOUT_SECONDS as PICK_TIMEOUT_SECONDS
from oms_hub.boards.clock import utc_now as boards_clock
from oms_hub.boards.local_models import local_models
from oms_hub.boards.report_match import ReportService
from oms_hub.boards.report_routes import router as boards_report_router
from oms_hub.boards.routes import router as boards_router
from oms_hub.boards.service import BoardsService
from oms_hub.config import Settings, get_settings
from oms_hub.db import Database
from oms_hub.document_processing.anydoc_adapter import AnydocProcessor
from oms_hub.document_processing.pptx_locator import PptxLocatorEnricher
from oms_hub.document_processing.shadow import DocumentShadowEvaluator, LegacyPptxProcessor
from oms_hub.files.cli_converter import office_worker_for
from oms_hub.files.office import SerialOfficeConverter
from oms_hub.grades.routes import router as grades_router
from oms_hub.grades.service import GradesService
from oms_hub.grades.syllabus import SyllabusService
from oms_hub.ingestion.matcher import UploadMatcher
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.ingestion.service import (
    IngestionService as ManualIngestionService,
)
from oms_hub.ingestion.staging import StagingService
from oms_hub.ingestion.worker import IngestionWorker
from oms_hub.labs.routes import router as labs_router
from oms_hub.labs.service import LabService
from oms_hub.lecture_cards.anki_deck import DeckAnkiConnect
from oms_hub.lecture_cards.claude_cli import ClaudeCli
from oms_hub.lecture_cards.routes import router as lecture_cards_router
from oms_hub.lecture_cards.service import LectureCardService, lecture_card_search
from oms_hub.llm.openai import OpenAIProvider
from oms_hub.llm.repository import LLMSettingsRepository
from oms_hub.llm.service import LLMService
from oms_hub.migrations import LATEST_SCHEMA_VERSION
from oms_hub.processes import ProcessService
from oms_hub.repositories import CatalogRepository
from oms_hub.runtime import WorkerSupervisor, configure_application_logging
from oms_hub.security.access import (
    AccessIdentityForbidden,
    AccessTokenInvalid,
    CloudflareAccessVerifier,
)
from oms_hub.security.csrf import (
    CsrfProtector,
    browser_csrf_required,
    origin_is_allowed,
)
from oms_hub.security.secret_store import KeyringSecretStore
from oms_hub.slides.pipeline import SlidePipeline
from oms_hub.transcripts.pipeline import (
    TranscriptPipeline as V2TranscriptPipeline,
)
from oms_hub.transcripts.prompt import TranscriptPromptStore
from oms_hub.transcripts.sonnet import CLEAN_TIMEOUT_SECONDS, SonnetCleaner
from oms_hub.web.artifact_routes import router as artifact_router
from oms_hub.web.material_routes import router as material_router
from oms_hub.web.process_routes import router as process_router
from oms_hub.web.quarantine_routes import router as quarantine_router
from oms_hub.web.routes import router
from oms_hub.web.settings_routes import api_router as settings_api_router
from oms_hub.web.settings_routes import router as settings_router
from oms_hub.web.upload_routes import router as upload_router

logger = logging.getLogger(__name__)


def _office_admission_reporter(surface: str) -> Callable[[str], None]:
    def report(state: str) -> None:
        logger.info("office conversion admission surface=%s state=%s", surface, state)

    return report


@asynccontextmanager
async def _app_lifespan(app: FastAPI) -> AsyncIterator[None]:
    supervisor = app.state.worker_supervisor
    supervisor.start()
    app.state.labs.resume()
    try:
        yield
    finally:
        try:
            supervisor.stop()
        finally:
            database = getattr(app.state, "database", None)
            if database is not None:
                database.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    # Bootstrap from the immutable deployment configuration exactly once.
    base_settings = settings or get_settings()
    base_settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(base_settings.database_url)
    database.migrate()
    resolved = base_settings
    log_path = configure_application_logging(resolved.data_dir)
    app = FastAPI(
        title="OMS II Study Automation Hub",
        version=__version__,
        lifespan=_app_lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    allowed_hosts = ["127.0.0.1", "localhost", "testserver"]
    if resolved.public_hostname:
        allowed_hosts.append(resolved.public_hostname)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts,
    )
    csrf = CsrfProtector.from_data_dir(resolved.data_dir)
    app.state.csrf = csrf
    app.state.application_log_path = log_path
    access_values = (
        resolved.cloudflare_access_issuer,
        resolved.cloudflare_access_audience,
        resolved.cloudflare_access_allowed_email,
    )
    if all(access_values):
        assert resolved.cloudflare_access_issuer is not None
        assert resolved.cloudflare_access_audience is not None
        assert resolved.cloudflare_access_allowed_email is not None
        app.state.access_verifier = CloudflareAccessVerifier(
            issuer=resolved.cloudflare_access_issuer,
            audience=resolved.cloudflare_access_audience,
            allowed_email=resolved.cloudflare_access_allowed_email,
        )
    else:
        app.state.access_verifier = None

    @app.middleware("http")
    async def secure_dashboard_requests(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        host = (request.url.hostname or "").lower().rstrip(".")
        local_hosts = {"127.0.0.1", "localhost", "testserver"}
        is_public = bool(resolved.public_hostname and host == resolved.public_hostname)

        def harden(response: Response) -> Response:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "base-uri 'none'; "
                "connect-src 'self'; "
                "font-src 'self' https://fonts.gstatic.com; "
                "form-action 'self'; "
                "frame-ancestors 'none'; "
                "img-src 'self' data:; "
                "object-src 'none'; "
                "script-src 'self'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com"
            )
            response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            content_type = response.headers.get("content-type", "")
            if (
                response.status_code in {401, 403, 503}
                or "text/html" in content_type
                or request.url.path.startswith("/artifacts/")
            ):
                response.headers.setdefault("Cache-Control", "no-store")
            if is_public:
                response.headers["Strict-Transport-Security"] = (
                    "max-age=31536000; includeSubDomains"
                )
            return response

        if is_public:
            verifier = request.app.state.access_verifier
            if verifier is None:
                return harden(
                    JSONResponse(
                        {"detail": "Cloudflare Access is not configured"},
                        status_code=503,
                    )
                )
            assertion = request.headers.get("Cf-Access-Jwt-Assertion")
            if not assertion:
                return harden(
                    JSONResponse(
                        {"detail": "Cloudflare Access identity is required"},
                        status_code=401,
                    )
                )
            try:
                request.state.access_identity = verifier.verify(assertion)
            except AccessIdentityForbidden:
                return harden(
                    JSONResponse(
                        {"detail": "Cloudflare Access identity is not allowed"},
                        status_code=403,
                    )
                )
            except AccessTokenInvalid as exc:
                logger.warning("cloudflare_access_validation_failed reason=%s", exc.reason)
                return harden(
                    JSONResponse(
                        {"detail": "Cloudflare Access identity is invalid"},
                        status_code=401,
                    )
                )
        elif host in local_hosts:
            if not resolved.allow_local_access:
                return harden(JSONResponse({"detail": "Local access is disabled"}, status_code=403))
        else:
            return harden(JSONResponse({"detail": "Host is not allowed"}, status_code=400))

        request.state.study_owner_id = (
            resolved.cloudflare_access_allowed_email or "local-owner"
        ).casefold()

        origin = request.headers.get("origin")
        allowed_origins = {
            f"http://127.0.0.1:{resolved.dashboard_port}",
            f"http://localhost:{resolved.dashboard_port}",
            "http://testserver",
        }
        if resolved.public_hostname:
            allowed_origins.add(f"https://{resolved.public_hostname}")
        allowed_origin = origin_is_allowed(origin, allowed_origins)
        same_origin_fetch = request.headers.get("sec-fetch-site", "").casefold() == "same-origin"
        is_mutation = browser_csrf_required(request.method, request.url.path)
        if is_mutation:
            if origin and not (allowed_origin or same_origin_fetch):
                return harden(
                    JSONResponse(
                        {"detail": "cross-site request rejected"},
                        status_code=403,
                    )
                )
            content_type = request.headers.get("content-type", "")
            trusted_native_form = bool(
                (allowed_origin or same_origin_fetch)
                and content_type.startswith(
                    (
                        "application/x-www-form-urlencoded",
                        "multipart/form-data",
                    )
                )
            )
            valid_token = csrf.verify(
                request.cookies.get(csrf.cookie_name),
                request.headers.get(csrf.header_name),
            )
            if is_public and not (valid_token or trusted_native_form):
                return harden(
                    JSONResponse(
                        {"detail": "request verification failed"},
                        status_code=403,
                    )
                )

        csrf_token = request.cookies.get(csrf.cookie_name)
        if not csrf.verify(csrf_token, csrf_token):
            csrf_token = csrf.issue()
        assert csrf_token is not None
        request.state.csrf_token = csrf_token
        response: Response = await call_next(request)
        if request.cookies.get(csrf.cookie_name) != csrf_token:
            response.set_cookie(
                csrf.cookie_name,
                csrf_token,
                secure=is_public,
                httponly=False,
                samesite="strict",
                path="/",
            )
        return harden(response)

    app.state.base_settings = base_settings
    app.state.settings = resolved
    app.state.database = database
    app.state.process_service = ProcessService(database)
    app.state.secrets = KeyringSecretStore()
    app.state.llm_settings = LLMSettingsRepository(database, default_model=resolved.openai_model)
    app.state.llm_service = LLMService(
        app.state.llm_settings,
        app.state.secrets,
        OpenAIProvider(
            input_usd_per_million=resolved.openai_input_usd_per_million,
            output_usd_per_million=resolved.openai_output_usd_per_million,
        ),
    )
    app.state.catalog_repository = CatalogRepository(database)
    app.state.boards_service = BoardsService(database, clock=boards_clock)
    app.state.boards_sender = AnkiSender()
    # One worker for both: two matches at once would fight over the local model servers.
    matching = ThreadPoolExecutor(1, "card-matching")
    app.state.report_service = ReportService(
        app.state.boards_service,
        CardSearch(resolved.data_dir / CARD_COPY_NAME),
        local_models(resolved),
        lambda item_ids: app.state.boards_sender.send(app.state.boards_service, item_ids),
        submit=matching.submit,
        claude=(
            ClaudeCli(resolved.claude_path, timeout=PICK_TIMEOUT_SECONDS)
            if resolved.report_picker == "sonnet"
            else None
        ),
    )
    app.state.lecture_cards = LectureCardService(
        database,
        resolved,
        lecture_card_search(resolved),
        local_models(resolved),
        ClaudeCli(resolved.claude_path),
        clock=boards_clock,
        submit=matching.submit,
        anki=DeckAnkiConnect(),
    )
    app.state.grades = GradesService(database)
    app.state.syllabi = SyllabusService(database)
    app.state.assessments_service = AssessmentsService(database, clock=boards_clock)
    app.state.ingestion_repository = IngestionRepository(database)
    app.state.upload_staging = StagingService(
        resolved.data_dir / "staging",
        resolved.max_upload_file_bytes,
        resolved.max_upload_batch_bytes,
        resolved.upload_session_hours,
    )
    app.state.ingestion_service = ManualIngestionService(
        app.state.ingestion_repository,
        app.state.catalog_repository,
        UploadMatcher(),
        app.state.upload_staging,
    )
    converter = SerialOfficeConverter(
        resolved.office_timeout_seconds,
        worker=office_worker_for(resolved),
        admission_reporter=_office_admission_reporter("slides"),
    )
    app.state.labs = LabService(
        database, resolved, converter, submit=ThreadPoolExecutor(1, "lab-slides").submit
    )
    app.state.slide_pipeline = SlidePipeline(
        database,
        resolved,
        converter,
        DocumentShadowEvaluator(
            AnydocProcessor(PptxLocatorEnricher()),
            LegacyPptxProcessor(),
        ),
    )
    app.state.transcript_prompt = TranscriptPromptStore(database)
    app.state.transcript_pipeline = V2TranscriptPipeline(
        database,
        resolved,
        app.state.transcript_prompt,
        SonnetCleaner(
            ClaudeCli(resolved.claude_path, timeout=CLEAN_TIMEOUT_SECONDS),
            app.state.llm_service,
            resolved.transcript_max_clean_ratio,
        )
        if resolved.transcript_cleaner == "sonnet"
        else app.state.llm_service,
    )
    app.state.ingestion_worker = IngestionWorker(
        app.state.ingestion_repository,
        app.state.slide_pipeline,
        app.state.transcript_pipeline,
    )
    app.state.worker_supervisor = WorkerSupervisor(
        {"ingestion_worker": app.state.ingestion_worker},
        maintenance_tasks={
            "ingestion_worker": app.state.ingestion_service.collect_staging,
        },
    )
    web_root = Path(__file__).parent / "web"
    app.mount(
        "/static",
        StaticFiles(directory=web_root / "static"),
        name="static",
    )
    app.include_router(router)
    app.include_router(lecture_cards_router)
    app.include_router(grades_router)
    app.include_router(labs_router)
    app.include_router(artifact_router)
    app.include_router(material_router)
    app.include_router(process_router)
    app.include_router(settings_router)
    app.include_router(settings_api_router)
    app.include_router(upload_router)
    app.include_router(quarantine_router)
    app.include_router(boards_router)
    app.include_router(boards_report_router)

    def health_payload(status: str, reason: str | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "service": "oms-study-automation",
            "status": status,
            "version": __version__,
            "deployment_root": (
                str(resolved.deployment_root)
                if resolved.deployment_root is not None
                else "unreported"
            ),
            "build_revision": resolved.build_revision or "unreported",
            "build_tree": resolved.build_tree or "unreported",
        }
        if reason is not None:
            payload["reason"] = reason
        return payload

    @app.get("/health/live")
    def health_live() -> dict[str, object]:
        return health_payload("ok")

    def readiness_response() -> JSONResponse:
        workers = app.state.worker_supervisor.snapshot()
        try:
            with database.engine.connect() as connection:
                schema_version = connection.exec_driver_sql(
                    "SELECT version FROM schema_version WHERE id = 1"
                ).scalar_one_or_none()
        except Exception:
            payload = health_payload("not_ready", "database_unavailable")
            payload["database_reachable"] = False
            payload["schema_version"] = None
            payload["workers"] = workers
            return JSONResponse(
                payload,
                status_code=503,
            )
        if (
            not isinstance(schema_version, int)
            or isinstance(schema_version, bool)
            or schema_version != LATEST_SCHEMA_VERSION
        ):
            payload = health_payload("not_ready", "schema_outdated")
            payload["database_reachable"] = True
            payload["schema_version"] = schema_version
            payload["workers"] = workers
            return JSONResponse(payload, status_code=503)
        ready, reason = app.state.worker_supervisor.ready()
        if not ready:
            payload = health_payload("not_ready", reason)
            payload["database_reachable"] = True
            payload["schema_version"] = schema_version
            payload["workers"] = workers
            return JSONResponse(payload, status_code=503)
        payload = health_payload("ok")
        payload["database_reachable"] = True
        payload["schema_version"] = schema_version
        payload["workers"] = workers
        return JSONResponse(payload)

    @app.get("/health/ready")
    def health_ready() -> JSONResponse:
        return readiness_response()

    @app.get("/health")
    def health() -> JSONResponse:
        return readiness_response()

    return app
