import argparse
import getpass
import logging
import sys
from pathlib import Path

import httpx
import uvicorn

from oms_hub.app import create_app
from oms_hub.boards.anki_sync import (
    AnkiError,
    AnkiUnavailable,
    SafeAnkiConnect,
    anki_kept_open,
    export_anking_index,
    pull_approved_queue,
    wait_for_anki_job,
)
from oms_hub.boards.card_search import CARD_COPY_NAME, CardSearch, EmptyAnki
from oms_hub.boards.clock import EASTERN, utc_now
from oms_hub.boards.ics import MAX_FEED_BYTES, parse_feed
from oms_hub.boards.local_models import LocalModelError, local_models
from oms_hub.boards.related import suggest_all_related, suggest_related
from oms_hub.boards.service import BoardsService
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.lecture_cards.service import lecture_card_search
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import expanded_path
from oms_hub.security.secret_store import KeyringSecretStore, SecretStore
from oms_hub.study_folder import file_lectures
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


def _open_anki(anki: SafeAnkiConnect) -> None:
    if wait_for_anki_job(anki) is None:
        raise AnkiUnavailable("it did not open")


def boards_anki_export(args: argparse.Namespace) -> int:
    """The 1st and 15th: rebuild the QID → AnKing note index from the local Anki collection."""
    del args
    today = utc_now().astimezone(EASTERN).date()
    anki = SafeAnkiConnect()
    try:
        _open_anki(anki)
        with anki_kept_open(anki):
            count = export_anking_index(_boards_service(Settings()), anki, today)
    except AnkiUnavailable as error:
        print(f"Anki is not open; the QID index is unchanged ({error}).", file=sys.stderr)
        return 1
    print(f"indexed={count}")
    return 0


def boards_cards_refresh(args: argparse.Namespace) -> int:
    """Nightly: copy the AnKing notes from Anki so matching works without it.

    Reports search Step 1 notes only; lectures have their own copy with Step 2 as well.
    Anki is open then, so related cards for recent misses are looked up too. Last, approved
    cards that are not in Anki yet are sent: last because the sync this starts locks Anki.
    """
    del args
    settings, anki = Settings(), SafeAnkiConnect()
    failed = _refresh_card_copies(settings, anki)
    try:
        result = pull_approved_queue(_boards_service(settings), anki)
    except Exception:
        logger.exception("Sending the approved cards failed")
        return 1
    print(f"send: {result.summary()}")
    return max(failed, result.exit_code)


def _refresh_card_copies(settings: Settings, anki: SafeAnkiConnect) -> int:
    """The copies, then the related cards. Returns the exit code."""
    copies = {
        "reports": CardSearch(settings.data_dir / CARD_COPY_NAME),
        "lectures": lecture_card_search(settings),
    }
    try:
        for name, search in copies.items():
            _open_anki(anki)
            with anki_kept_open(anki):  # embedding can take longer than Anki's idle time
                result = search.refresh(anki, local_models(settings), utc_now)
            print(
                f"{name}: notes={result.notes} embedded={result.embedded} removed={result.removed}"
            )
        _open_anki(anki)
    except AnkiUnavailable as error:
        print(f"Anki is not open; the card copy is unchanged ({error}).", file=sys.stderr)
        return 1
    except (AnkiError, LocalModelError, EmptyAnki) as error:
        print(f"The card copy was not finished: {error}", file=sys.stderr)
        return 1
    try:
        print(f"related: suggested={suggest_all_related(_boards_service(settings), anki)}")
    except Exception:
        # The copies are complete; the misses stay unsearched for the next run.
        logger.exception("Related-card suggestions failed")
        return 1
    return 0


def boards_anki_pull(args: argparse.Namespace) -> int:
    """By hand: what the nightly job does for approved cards that are not in Anki yet."""
    del args
    service, anki = _boards_service(Settings()), SafeAnkiConnect()
    result = pull_approved_queue(service, anki)
    summary = result.summary()
    ran = result.anki_open and not result.nothing_to_do
    if ran and not result.paused and not result.interrupted:
        try:
            suggested: int | str = suggest_related(service, anki)
        except Exception:
            # The pull itself is committed; still print its summary line.
            logger.exception("Related-card suggestions failed")
            suggested = "error"
        summary += f" suggested={suggested}"
    print(summary)
    return result.exit_code


CALENDAR_SECRET_KEY = "oms2-calendar-ics-url"
CALENDAR_TIMEOUT_SECONDS = 20.0


class _FeedTooLarge(Exception):
    pass


class _InsecureRequest(Exception):
    pass


def _require_https(request: httpx.Request) -> None:
    """Refuse any request, including a redirect hop, that is not https."""
    if request.url.scheme != "https":
        raise _InsecureRequest


def _calendar_secrets() -> SecretStore:
    return KeyringSecretStore()


def _calendar_http_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=CALENDAR_TIMEOUT_SECONDS,
        follow_redirects=True,
        transport=transport,
        event_hooks={"request": [_require_https]},
    )


def boards_calendar_url(args: argparse.Namespace) -> int:
    """Store (or clear) the secret OMS-2 calendar feed URL in the keychain."""
    store = _calendar_secrets()
    if args.clear:
        store.delete(CALENDAR_SECRET_KEY)
        print("Calendar feed URL removed from the system keychain")
        return 0
    value = getpass.getpass("OMS-2 calendar feed URL: ").strip()
    if value.lower().startswith("webcal://"):
        value = "https://" + value[len("webcal://") :]
    if not value.lower().startswith("https://") or len(value) <= len("https://"):
        raise SystemExit("The calendar feed URL must start with https:// or webcal://")
    store.set(CALENDAR_SECRET_KEY, value)
    print("Calendar feed URL stored in the system keychain")
    return 0


def _fetch_calendar(client: httpx.Client, url: str) -> bytes:
    """Stream the feed, refusing anything over MAX_FEED_BYTES."""
    with client.stream("GET", url) as response:
        response.raise_for_status()
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_FEED_BYTES:
            raise _FeedTooLarge
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > MAX_FEED_BYTES:
                raise _FeedTooLarge
    return bytes(body)


def boards_calendar_sync(args: argparse.Namespace) -> int:
    """Every 6 hours: read the school calendar feed into the Hub (read-only feed)."""
    del args
    # Every failure maps to a fixed reason code: exception text and tracebacks can
    # contain the secret feed URL, so none of it is printed or logged.
    try:
        url = _calendar_secrets().get(CALENDAR_SECRET_KEY)
    except Exception:
        print("calendar=error reason=keychain")
        return 0
    if not url:
        print("calendar=not-configured")
        return 0
    # httpx logs every request URL at INFO; keep the secret URL out of the logs.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    reason = ""
    data = b""
    try:
        with _calendar_http_client() as client:
            data = _fetch_calendar(client, url)
    except _FeedTooLarge:
        reason = "too-large"
    except Exception:
        reason = "fetch"
    start = utc_now().astimezone(EASTERN).date()
    events = []
    if not reason:
        try:
            events = parse_feed(data, start)
        except Exception:
            reason = "invalid"
    if reason:
        print(f"calendar=error reason={reason}")
        return 0
    try:
        result = _boards_service(Settings()).sync_calendar(events, start)
    except Exception:
        print("calendar=error reason=database")
        return 0
    print(
        f"calendar=ok events={len(events)} added={result.added} "
        f"updated={result.updated} removed={result.removed} kept={result.kept}"
    )
    return 0


def mcp_serve(args: argparse.Namespace) -> int:
    """Let an assistant on this computer list lectures and upload files, over stdio."""
    del args
    from oms_hub.hub_mcp import HubClient, build_server

    with HubClient(f"http://127.0.0.1:{Settings().dashboard_port}") as hub:
        build_server(hub).run("stdio")
    return 0


def panopto_due(args: argparse.Namespace) -> int:
    """Print the lectures to look for on Panopto now, for School Scout's cron job."""
    from oms_hub.hub_mcp import HubClient, lecture_summaries
    from oms_hub.panopto_due import class_times, due, report

    now = utc_now()
    times = class_times(Path(args.calendar).expanduser().read_bytes(), now)
    with HubClient(f"http://127.0.0.1:{Settings().dashboard_port}") as hub:
        rows = lecture_summaries(hub.lectures())
    print(report(due(times, rows, now)))
    return 0


def syllabi_due(args: argparse.Namespace) -> int:
    """Print the syllabi waiting to be read, for School Scout's cron job."""
    del args
    from oms_hub.hub_mcp import HubClient
    from oms_hub.syllabi_due import due, report

    with HubClient(f"http://127.0.0.1:{Settings().dashboard_port}") as hub:
        print(report(due(hub.syllabi(), utc_now())))
    return 0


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


def file_lectures_command(args: argparse.Namespace) -> int:
    """Make each lecture's OMS-II folder and bring files filed elsewhere into it."""
    del args
    settings = Settings()
    database = Database(settings.database_url)
    try:
        result = file_lectures(database, settings)
    finally:
        database.close()
    print(
        f"folders_made={result.folders_made} folders_kept={result.folders_kept} "
        f"powerpoints={len(result.originals)} problems={len(result.problems)}"
    )
    for problem in result.problems:
        print(f"problem: {problem}")
    return 1 if result.problems else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oms-hub")
    commands = parser.add_subparsers(required=True)

    tracker = commands.add_parser("import-tracker")
    tracker.add_argument("path")
    tracker.set_defaults(handler=import_tracker)

    server = commands.add_parser("serve")
    server.set_defaults(handler=serve)

    mcp = commands.add_parser("mcp", help="MCP server for an assistant on this computer")
    mcp.set_defaults(handler=mcp_serve)

    panopto = commands.add_parser(
        "panopto-due", help="lectures whose Panopto transcript should be looked for now"
    )
    panopto.add_argument("--calendar", required=True, help="the school calendar as an .ics file")
    panopto.set_defaults(handler=panopto_due)

    syllabi = commands.add_parser("syllabi-due", help="uploaded syllabi waiting to be read")
    syllabi.set_defaults(handler=syllabi_due)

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

    filing = commands.add_parser(
        "file-lectures", help="make every lecture's OMS-II folder and move filed files into it"
    )
    filing.set_defaults(handler=file_lectures_command)
    boards = commands.add_parser("boards", help="Level 1 Hub commands")
    boards_commands = boards.add_subparsers(required=True)
    anki_export = boards_commands.add_parser("anki-export")
    anki_export.set_defaults(handler=boards_anki_export)
    cards_refresh = boards_commands.add_parser("cards-refresh")
    cards_refresh.set_defaults(handler=boards_cards_refresh)
    anki_pull = boards_commands.add_parser("anki-pull")
    anki_pull.set_defaults(handler=boards_anki_pull)
    calendar_url = boards_commands.add_parser("calendar-url")
    calendar_url.add_argument("--clear", action="store_true")
    calendar_url.set_defaults(handler=boards_calendar_url)
    calendar_sync = boards_commands.add_parser("calendar-sync")
    calendar_sync.set_defaults(handler=boards_calendar_sync)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(args.handler(args))


if __name__ == "__main__":
    main()
