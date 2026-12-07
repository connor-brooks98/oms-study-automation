import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from oms_hub import __version__
from oms_hub.config import Settings, get_settings
from oms_hub.db import Database
from oms_hub.document_processing.anydoc_adapter import AnydocProcessor
from oms_hub.document_processing.pptx_locator import PptxLocatorEnricher
from oms_hub.document_processing.shadow import DocumentShadowEvaluator, LegacyPptxProcessor
from oms_hub.files.cli_converter import office_worker_for
from oms_hub.files.office import SerialOfficeConverter
from oms_hub.ingestion.matcher import UploadMatcher
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.ingestion.service import (
    IngestionService as ManualIngestionService,
)
from oms_hub.ingestion.staging import StagingService
from oms_hub.ingestion.worker import IngestionWorker
from oms_hub.llm.anthropic import AnthropicProvider
from oms_hub.llm.codex_session import CodexSessionClient
from oms_hub.llm.domain import ProviderName
from oms_hub.llm.gemini import GeminiProvider
from oms_hub.llm.openai import OpenAIProvider
from oms_hub.llm.openrouter import OpenRouterProvider
from oms_hub.llm.repository import LLMSettingsRepository
from oms_hub.llm.service import LLMService
from oms_hub.migrations import LATEST_SCHEMA_VERSION
from oms_hub.processes import ProcessService
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import expanded_path
from oms_hub.runtime import WorkerSupervisor, configure_application_logging
from oms_hub.runtime_settings import RuntimeSettingsRepository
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
from oms_hub.transcripts.codex_cleaner import CodexTranscriptCleaner
from oms_hub.transcripts.pipeline import (
    TranscriptPipeline as V2TranscriptPipeline,
)
from oms_hub.transcripts.prompt import PromptLoader as V2PromptLoader
from oms_hub.transcripts.prompt import saved_transcript_prompt_path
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


def _provider_clients(resolved: Settings) -> dict[ProviderName, Any]:
    return {
        ProviderName.OPENAI: OpenAIProvider(
            input_usd_per_million=resolved.openai_input_usd_per_million,
            output_usd_per_million=resolved.openai_output_usd_per_million,
        ),
        ProviderName.GEMINI: GeminiProvider(),
        ProviderName.ANTHROPIC: AnthropicProvider(),
        ProviderName.OPENROUTER: OpenRouterProvider(),
    }


@asynccontextmanager
async def _app_lifespan(app: FastAPI) -> AsyncIterator[None]:
    supervisor = app.state.worker_supervisor
    supervisor.start()
    try:
        yield
    finally:
        try:
            codex_client = getattr(app.state, "codex_session", None)
            if codex_client is not None:
                await asyncio.to_thread(codex_client.close)
            supervisor.stop()
        finally:
            database = getattr(app.state, "database", None)
            if database is not None:
                database.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    # Bootstrap from the immutable deployment configuration exactly once.  The
    # runtime repository may then apply its single allowlisted, staged value.
    base_settings = settings or get_settings()
    base_settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(base_settings.database_url)
    database.migrate()
    runtime_settings = RuntimeSettingsRepository(database, base_settings)
    resolved = runtime_settings.effective_settings()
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
    app.state.runtime_settings = runtime_settings
    app.state.secrets = KeyringSecretStore()
    app.state.llm_settings = LLMSettingsRepository(
        database,
        default_openai_model=resolved.openai_model,
    )
    app.state.llm_service = LLMService(
        app.state.llm_settings,
        app.state.secrets,
        _provider_clients(resolved),
    )
    app.state.catalog_repository = CatalogRepository(database)
    app.state.ingestion_repository = IngestionRepository(
        database,
        # Transcript cleaning honors its separate provider/model task assignment.
        # Already queued subscription jobs retain their recorded backend.
        transcript_backend="legacy_api",
        artifact_v2_root=expanded_path(resolved.data_dir) / "artifacts" / "v2",
        study_root=expanded_path(resolved.study_root),
        icloud_root=(
            expanded_path(resolved.icloud_staging_root)
            if resolved.icloud_staging_root is not None
            else None
        ),
    )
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
    app.state.slide_pipeline = SlidePipeline(
        database,
        resolved,
        SerialOfficeConverter(
            resolved.office_timeout_seconds,
            worker=office_worker_for(resolved),
            admission_reporter=_office_admission_reporter("slides"),
        ),
        DocumentShadowEvaluator(
            AnydocProcessor(PptxLocatorEnricher()),
            LegacyPptxProcessor(),
        ),
    )
    saved_transcript_prompt = saved_transcript_prompt_path(database)
    transcript_prompt_path = (
        Path(saved_transcript_prompt)
        if saved_transcript_prompt
        else resolved.transcript_prompt_path
    )
    app.state.transcript_prompt = V2PromptLoader(
        (expanded_path(transcript_prompt_path) if transcript_prompt_path is not None else None),
        resolved.transcript_prompt_sha256,
    )
    app.state.codex_session = (
        CodexSessionClient(
            resolved.codex_executable,
            resolved.data_dir / "codex-session",
            resolved.data_dir / "codex-work",
            binary_sha256=resolved.codex_binary_sha256,
            turn_timeout=600,
        )
        if resolved.codex_executable is not None and resolved.codex_binary_sha256
        else None
    )
    app.state.codex_model = resolved.codex_model
    app.state.gpt_transcript_cleaner = (
        CodexTranscriptCleaner(app.state.codex_session, app.state.codex_model)
        if app.state.codex_session is not None
        else None
    )
    app.state.gpt_transcript_pipeline = (
        V2TranscriptPipeline(
            database, resolved, app.state.transcript_prompt, app.state.gpt_transcript_cleaner
        )
        if app.state.gpt_transcript_cleaner is not None
        else None
    )
    app.state.transcript_pipeline = V2TranscriptPipeline(
        database,
        resolved,
        app.state.transcript_prompt,
        app.state.llm_service,
    )
    app.state.ingestion_worker = IngestionWorker(
        app.state.ingestion_repository,
        app.state.slide_pipeline,
        app.state.transcript_pipeline,
        gpt_transcript_pipeline=app.state.gpt_transcript_pipeline,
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
    app.include_router(artifact_router)
    app.include_router(material_router)
    app.include_router(process_router)
    app.include_router(settings_router)
    app.include_router(settings_api_router)
    app.include_router(upload_router)
    app.include_router(quarantine_router)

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
