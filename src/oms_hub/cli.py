import argparse
import getpass
import logging
import sys
from pathlib import Path

import uvicorn

from oms_hub.app import create_app
from oms_hub.boards.anki_sync import (
    AnkiUnavailable,
    SafeAnkiConnect,
    export_anking_index,
    pull_approved_queue,
)
from oms_hub.boards.clock import EASTERN, utc_now
from oms_hub.boards.related import suggest_related
from oms_hub.boards.service import BoardsService
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import expanded_path
from oms_hub.security.secret_store import KeyringSecretStore
from oms_hub.tracker_import import TrackerImporter
from oms_hub.transcripts.prompt import MAX_PROMPT_BYTES, PromptInvalid, TranscriptPromptStore

logger = logging.getLogger(__name__)


def _repository(settings: Settings) -> CatalogRepository:
    database = Database(settings.database_url)
    database.migrate()
    return CatalogRepository(database)


def import_tracker(args: argparse.Namespace) -> int:
    result = TrackerImporter(_repository(Settings())).import_once(Path(args.path))
    print(
        f"imported={result.imported} issues={result.issues} "
        f"sha256={result.source_sha256}"
    )
    return 0


def _boards_service(settings: Settings) -> BoardsService:
    database = Database(settings.database_url)
    database.migrate()
    return BoardsService(database, clock=utc_now)


def boards_anki_export(args: argparse.Namespace) -> int:
    """Monthly: rebuild the QID → AnKing note index from the local Anki collection."""
    del args
    today = utc_now().astimezone(EASTERN).date()
    try:
        count = export_anking_index(_boards_service(Settings()), SafeAnkiConnect(), today)
    except AnkiUnavailable as error:
        print(f"Anki is not open; the QID index is unchanged ({error}).", file=sys.stderr)
        return 1
    print(f"indexed={count}")
    return 0


def boards_anki_pull(args: argparse.Namespace) -> int:
    """Every 15 minutes: unsuspend approved cards unless the overdue backlog pauses it."""
    del args
    service, anki = _boards_service(Settings()), SafeAnkiConnect()
    result = pull_approved_queue(service, anki)
    summary = result.summary()
    if result.anki_open and not result.paused and not result.interrupted:
        try:
            suggested: int | str = suggest_related(service, anki)
        except Exception:
            # The pull itself is committed; still print its summary line.
            logger.exception("Related-card suggestions failed")
            suggested = "error"
        summary += f" suggested={suggested}"
    print(summary)
    return result.exit_code


def serve(args: argparse.Namespace) -> int:
    """Run the Hub in the foreground; launchd's KeepAlive restarts it if it exits."""
    del args
    settings = Settings()
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        proxy_headers=False,
    )
    return 0


def worker_once(args: argparse.Namespace) -> int:
    del args
    app = create_app(Settings())
    worked = app.state.ingestion_worker.run_once()
    print("processed=1" if worked else "processed=0")
    return 0


def recover_jobs(args: argparse.Namespace) -> int:
    del args
    app = create_app(Settings())
    recovered = app.state.ingestion_worker.recover_interrupted_jobs()
    print(f"requeued={recovered}")
    return 0


def openai_set_key(args: argparse.Namespace) -> int:
    del args
    value = getpass.getpass("OpenAI API key: ")
    if not value:
        raise SystemExit("API key cannot be empty")
    KeyringSecretStore().set("openai-api-key", value)
    print("OpenAI API key stored in the system keychain")
    return 0


def prompt_import(args: argparse.Namespace) -> int:
    """Save a prompt file (such as the NUC's Obsidian prompt) as the next version."""
    path = Path(args.path)
    try:
        with path.open("rb") as source:
            payload = source.read(MAX_PROMPT_BYTES + 1)
        text = payload.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SystemExit(f"Cannot read a UTF-8 prompt from {path}") from error
    settings = Settings()
    database = Database(settings.database_url)
    database.migrate()
    try:
        version = TranscriptPromptStore(database).save(text)
    except PromptInvalid as error:
        raise SystemExit(str(error)) from error
    finally:
        database.close()
    print(f"transcript_prompt_version={version.number} sha256={version.sha256}")
    return 0


def validate_config(args: argparse.Namespace) -> int:
    del args
    settings = Settings()
    required_paths = {"study root": expanded_path(settings.study_root)}
    missing = [name for name, path in required_paths.items() if not path.exists()]
    if missing:
        raise SystemExit("Missing configured path(s): " + ", ".join(missing))
    if settings.dashboard_host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("OMS_HUB_DASHBOARD_HOST must stay on loopback")
    access_values = (
        settings.public_hostname,
        settings.cloudflare_access_issuer,
        settings.cloudflare_access_audience,
        settings.cloudflare_access_allowed_email,
    )
    if not all(access_values):
        raise SystemExit("Cloudflare hostname, issuer, audience, and email are required")
    database = Database(settings.database_url)
    try:
        database.migrate()
        prompt = TranscriptPromptStore(database).latest()
    finally:
        database.close()
    version = f"version {prompt.number}" if prompt is not None else "not saved yet"
    print(f"configuration=valid transcript_prompt={version}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oms-hub")
    commands = parser.add_subparsers(required=True)

    tracker = commands.add_parser("import-tracker")
    tracker.add_argument("path")
    tracker.set_defaults(handler=import_tracker)

    server = commands.add_parser("serve")
    server.set_defaults(handler=serve)

    worker = commands.add_parser("worker-once")
    worker.set_defaults(handler=worker_once)

    recover = commands.add_parser("recover-jobs")
    recover.set_defaults(handler=recover_jobs)

    openai_key = commands.add_parser("openai-set-key")
    openai_key.set_defaults(handler=openai_set_key)

    import_prompt = commands.add_parser("prompt-import")
    import_prompt.add_argument("path")
    import_prompt.set_defaults(handler=prompt_import)

    validate = commands.add_parser("validate-config")
    validate.set_defaults(handler=validate_config)

    boards = commands.add_parser("boards", help="Level 1 Hub commands")
    boards_commands = boards.add_subparsers(required=True)
    anki_export = boards_commands.add_parser("anki-export")
    anki_export.set_defaults(handler=boards_anki_export)
    anki_pull = boards_commands.add_parser("anki-pull")
    anki_pull.set_defaults(handler=boards_anki_pull)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.handler(args))


if __name__ == "__main__":
    main()
