"""Local AnkiConnect commands: ``oms-hub boards anki-export`` and ``anki-pull``.

The Hub and Anki share the Mac mini, so these call ``BoardsService`` in-process
and talk to AnkiConnect on loopback only. ``AnkiSender`` does the same when the
owner approves or sends cards on the site. They can read notes and cards, unsuspend cards and start
an AnkiWeb sync; nothing else. Review history, intervals and FSRS state are
never touched.
"""

import html
import logging
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import httpx

from oms_hub.boards.schemas import AnkingIndexRow
from oms_hub.boards.service import BoardsService

logger = logging.getLogger(__name__)

ANKI_CONNECT_URL = "http://127.0.0.1:8765"
ALLOWED_ACTIONS = frozenset(
    {"version", "findNotes", "notesInfo", "findCards", "areSuspended", "unsuspend", "sync"}
)
# Spec §6. ``tag:x`` also matches x's children in Anki.
ANKING_QUERIES = (
    "tag:#AK_Step1_v12::#UWorld*",
    "tag:#AK_Step1_v12::#COMBANK*",
    "tag:*#TrueLearn*",
)
# Step 2 UWorld QIDs reuse some Step 1 numbers, so only Step 1 UWorld tags count.
UWORLD_DECK_PREFIX = "#ak_step1_v12::"
OVERDUE_QUERY = "is:due -is:new prop:due<0"
NOTES_INFO_BATCH = 500
PREVIEW_CHARS = 120
SEND_AGAIN = "Send them again on the Anki Queue page, or the Hub does it at 3:30 AM."
FOCUS_SCRIPT = Path(__file__).with_name("anki_focus.js")
# A send counts its 60 s from before the wait, so both stay under Cloudflare's 100 s.
WAIT_SECONDS = 60.0
SEND_SECONDS = 60.0
# Jobs of their own, which hold up nothing else. Anki may first have to finish a sync and close.
JOB_WAIT_SECONDS = 300.0
# Work on the Hub's one card worker, where a stuck Anki must not hold up the next job for long.
WORKER_WAIT_SECONDS = 90.0
RELAUNCH_SECONDS = 10.0
# Well inside the 15 idle minutes after which Anki closes itself.
KEEP_OPEN_SECONDS = 240.0

_QID = re.compile(r"^[A-Za-z0-9-]{1,32}$")
_HTML_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


class AnkiUnavailable(RuntimeError):
    """Anki is closed or AnkiConnect is not answering."""


class AnkiError(RuntimeError):
    """AnkiConnect answered with an error."""


class SafeAnkiConnect:
    """AnkiConnect limited to read actions, ``unsuspend`` and ``sync``."""

    allowed = ALLOWED_ACTIONS

    def __init__(self, url: str = ANKI_CONNECT_URL, client: httpx.Client | None = None) -> None:
        self._url = url
        self._client = client or httpx.Client(timeout=30.0)

    def invoke(self, action: str, **params: Any) -> Any:
        if action not in self.allowed:
            raise ValueError(f"AnkiConnect action {action!r} is not allowed")
        try:
            response = self._client.post(
                self._url, json={"action": action, "version": 6, "params": params}
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.TransportError, httpx.HTTPStatusError, ValueError) as error:
            raise AnkiUnavailable(f"AnkiConnect did not answer {action}: {error}") from error
        if not isinstance(body, dict) or "result" not in body:
            raise AnkiUnavailable(f"AnkiConnect gave an unexpected reply to {action}")
        if body.get("error"):
            raise AnkiError(str(body["error"]))
        return body["result"]


def parse_anking_qid_tag(tag: str) -> tuple[Literal["truelearn", "uworld"], str] | None:
    """``#AK_Step1_v12::#UWorld::COMLEX::106228`` → ``("uworld", "106228")``.

    The bank comes from a ``#UWorld``, ``#COMBANK`` or ``#TrueLearn`` segment;
    the QID is the last segment, kept verbatim (leading zeros too). It must
    contain a digit and not start with ``#``, so topic and self-assessment tags
    (``#UWSA1``) are not mistaken for QIDs. UWorld tags count only under
    ``#AK_Step1_v12``. TrueLearn QIDs (Step 2 COMBANK and COMAT in AnKing) look
    like one numbering, so they count wherever they are.
    """
    segments = tag.split("::")
    provider: Literal["truelearn", "uworld"] | None = None
    for segment in segments[:-1]:
        name = segment.lstrip("#").casefold()
        if name == "uworld":
            provider = "uworld"
        elif name in {"combank", "truelearn"}:
            provider = "truelearn"
    qid = segments[-1]
    if provider is None or not _QID.match(qid) or not any(ch.isdigit() for ch in qid):
        return None
    if provider == "uworld" and not tag.casefold().startswith(UWORLD_DECK_PREFIX):
        return None
    return provider, qid


def card_preview(fields: dict[str, Any]) -> str | None:
    """The first field as plain text, at most 120 characters."""
    ordered = sorted(fields.values(), key=lambda item: item.get("order", 0))
    if not ordered:
        return None
    text = _SPACE.sub(" ", html.unescape(_HTML_TAG.sub(" ", str(ordered[0].get("value", "")))))
    text = text.strip()
    return text[:PREVIEW_CHARS] or None


def _batches(items: list[int], size: int) -> Iterable[list[int]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def export_anking_index(service: BoardsService, anki: SafeAnkiConnect, today: date) -> int:
    """Read every AnKing QID tag from Anki and upsert the Hub's QID → note index."""
    note_ids: dict[int, None] = {}
    for query in ANKING_QUERIES:
        for note_id in anki.invoke("findNotes", query=query):
            note_ids.setdefault(int(note_id), None)
    rows: dict[tuple[str, str, int], AnkingIndexRow] = {}
    for batch in _batches(list(note_ids), NOTES_INFO_BATCH):
        for note in anki.invoke("notesInfo", notes=batch):
            if not note:
                continue
            preview = card_preview(note.get("fields", {}))
            for tag in note.get("tags", []):
                parsed = parse_anking_qid_tag(tag)
                if parsed is None:
                    continue
                provider, qid = parsed
                key = (provider, qid, int(note["noteId"]))
                rows[key] = AnkingIndexRow(
                    provider=provider,
                    raw_qid=qid,
                    note_id=key[2],
                    card_preview=preview,
                    source_tag=tag[:300],
                    snapshot_date=today,
                )
    return service.upsert_anking_index(list(rows.values()))


@dataclass
class PullResult:
    anki_open: bool = True
    # No approved card needs Anki now, so it was left alone.
    nothing_to_do: bool = False
    paused: bool = False
    overdue_count: int = 0
    synced: list[str] = field(default_factory=list)
    already_active: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    interrupted: str | None = None
    sync_started: bool = False
    cards_unsuspended: int = 0
    # Queue items a send was asked to handle; what it can't stays approved for the nightly job.
    asked: int = 0

    @property
    def waiting(self) -> int:
        return self.asked - len(self.synced) - len(self.already_active)

    @property
    def exit_code(self) -> int:
        return 1 if self.interrupted else 0

    def message(self) -> str:
        """What a send did, for the page."""
        cards, active, waiting = self.cards_unsuspended, len(self.already_active), self.waiting
        if not self.asked:
            message = "Nothing left to send: these cards were already sent or skipped."
        elif not self.anki_open:
            message = (
                "Anki didn't open on the mini, so no card was sent. Your choices are saved. "
                f"{SEND_AGAIN}"
            )
        elif self.paused:
            message = (
                f"Approved, but not sent: Anki has {self.overdue_count} overdue reviews. The Hub "
                "checks again at 3:30 AM. To send them anyway, use the Anki Queue page."
            )
        else:
            parts = []
            if cards:
                parts.append(f"{cards} card{'' if cards == 1 else 's'} unsuspended on the mini.")
            if active:
                parts.append(f"{active} match{'' if active == 1 else 'es'} already active.")
            if waiting:
                why = f": {self.failed[0][1]}" if self.failed else "."
                parts.append(
                    f"{waiting} match{'' if waiting == 1 else 'es'} not sent{why} {SEND_AGAIN}"
                )
            if self.sync_started:
                parts.append("Now sync Anki on your other computer to get them there.")
            elif cards:
                parts.append("Anki on the mini didn't start its sync, so sync it there first.")
            message = " ".join(parts)
        return message

    def summary(self) -> str:
        if self.nothing_to_do:
            return "waiting=0"
        if not self.anki_open:
            return "anki=closed"
        parts = [
            f"overdue={self.overdue_count}",
            f"paused={'yes' if self.paused else 'no'}",
            f"synced={len(self.synced)}",
            f"already_active={len(self.already_active)}",
            f"failed={len(self.failed)}",
        ]
        if self.interrupted:
            parts.append(f"interrupted={self.interrupted}")
        return " ".join(parts)


def _unsuspend_items(
    anki: SafeAnkiConnect,
    items: Iterable[tuple[str, int, int | None]],
    result: PullResult,
    keep_going: Callable[[], bool] = lambda: True,
) -> None:
    """Unsuspend each item's suspended cards; raises only if AnkiConnect drops."""
    for item_id, note_id, card_id in items:
        if not keep_going():
            return
        # The note id stays in the search, so a wrong card id cannot reach another note.
        query = f"nid:{note_id}" if card_id is None else f"nid:{note_id} cid:{card_id}"
        try:
            cards = [int(card) for card in anki.invoke("findCards", query=query)]
            if not cards:
                gone = "note" if card_id is None else "card"
                result.failed.append((item_id, f"This {gone} is no longer in Anki."))
                continue
            suspended = anki.invoke("areSuspended", cards=cards)
            if not isinstance(suspended, list) or len(suspended) != len(cards):
                raise AnkiError("areSuspended did not answer for every card")
            to_unsuspend = [
                card for card, is_suspended in zip(cards, suspended, strict=True) if is_suspended
            ]
            if to_unsuspend:
                anki.invoke("unsuspend", cards=to_unsuspend)
                result.synced.append(item_id)
                result.cards_unsuspended += len(to_unsuspend)
            else:
                result.already_active.append(item_id)
        except AnkiError as error:
            result.failed.append((item_id, str(error)))


def _start_ankiweb_sync(anki: SafeAnkiConnect, result: PullResult) -> None:
    """Ask Anki to sync, so its other computers get the cards. Never fails the run.

    Anki itself asks on screen if a full one-way sync is ever needed.
    """
    if not result.synced:
        return
    try:
        anki.invoke("sync")
        result.sync_started = True
    except (AnkiError, AnkiUnavailable):
        logger.warning("Anki did not start an AnkiWeb sync", exc_info=True)


def pull_approved_queue(
    service: BoardsService,
    anki: SafeAnkiConnect,
    wait: Callable[[SafeAnkiConnect], int | None] | None = None,
) -> PullResult:
    """Unsuspend every card still approved, unless Anki's overdue backlog pauses the queue.

    The nightly job runs this for what an approval could not send. Without such cards Anki is
    not even asked. If Anki does not open, nothing happens (exit 0). If AnkiConnect drops
    mid-run, only the cards already handled are recorded; the rest stay approved for next time.
    """
    result = PullResult()
    if not service.approved_queue_items():
        result.nothing_to_do = True
        return result
    overdue = (wait or wait_for_anki_job)(anki)
    if overdue is None:
        result.anki_open = False
        return result
    result.overdue_count = overdue
    threshold = service.settings().overdue_pause_threshold
    try:
        if result.overdue_count >= threshold:
            result.paused = True
            return result
        _unsuspend_items(anki, service.approved_queue_items(), result)
    except AnkiUnavailable as error:
        result.interrupted = str(error)
    finally:
        service.record_pull_result(
            result.synced, result.already_active, result.failed, result.overdue_count
        )
    _start_ankiweb_sync(anki, result)
    return result


def open_anki() -> None:
    """Start Anki on this Mac, and give the front back to the app that had it."""
    try:
        # Started first, so that it sees which app is in front. Anki opens without it as well.
        subprocess.Popen(
            [
                "/usr/bin/osascript",
                "-l",
                "JavaScript",
                str(FOCUS_SCRIPT),
                str(int(time.time() * 1000)),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("Anki may stay in front of the other apps", exc_info=True)
    try:
        subprocess.run(["/usr/bin/open", "-g", "-a", "Anki"], check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        logger.warning("Anki could not be started", exc_info=True)


def anki_running() -> bool:
    """Whether Anki's process exists, also while it starts or closes."""
    try:
        found = subprocess.run(
            ["/usr/bin/pgrep", "-x", "Anki"], check=False, timeout=5, capture_output=True
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return found.returncode == 0


def wait_for_anki(
    anki: SafeAnkiConnect,
    launch: Callable[[], None] = open_anki,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    running: Callable[[], bool] = anki_running,
    seconds: float = WAIT_SECONDS,
) -> int | None:
    """The overdue count once Anki's collection answers, starting Anki if it is closed.

    ``open`` does nothing for an Anki that is just closing, so that one is left to exit first.
    """
    give_up = monotonic() + seconds
    launched_at: float | None = None
    while True:
        try:
            return len(anki.invoke("findCards", query=OVERDUE_QUERY))
        except AnkiUnavailable:
            recent = launched_at is not None and monotonic() - launched_at < RELAUNCH_SECONDS
            if not recent and not running():
                launch()
                launched_at = monotonic()
        except AnkiError:
            pass  # open, but still loading or already closing its collection
        if monotonic() >= give_up:
            return None
        sleep(1.0)


def wait_for_anki_job(anki: SafeAnkiConnect) -> int | None:
    """``wait_for_anki`` with the patience of a background job."""
    return wait_for_anki(anki, seconds=JOB_WAIT_SECONDS)


def wait_for_anki_worker(anki: SafeAnkiConnect) -> int | None:
    """``wait_for_anki`` for the worker that deck builds, adding and matching share."""
    return wait_for_anki(anki, seconds=WORKER_WAIT_SECONDS)


@contextmanager
def anki_kept_open(anki: SafeAnkiConnect, every: float = KEEP_OPEN_SECONDS) -> Iterator[None]:
    """Ask Anki something now and then, so it doesn't close as idle while a job runs."""
    done = threading.Event()

    def ask() -> None:
        while not done.wait(every):
            with suppress(AnkiError, AnkiUnavailable):
                anki.invoke("version")

    thread = threading.Thread(target=ask, name="keep-anki-open", daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


class AnkiSender:
    """Send to Anki: unsuspend chosen queue items now, on the computer the Hub runs on."""

    def __init__(
        self,
        anki: SafeAnkiConnect | None = None,
        launch: Callable[[], None] = open_anki,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        running: Callable[[], bool] = anki_running,
    ) -> None:
        self._running = running
        self._anki = anki or SafeAnkiConnect()
        self._launch = launch
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()

    def send(
        self, service: BoardsService, item_ids: Iterable[str], *, pause: bool = False
    ) -> PullResult:
        """Approve the items, then unsuspend them. What Anki misses stays approved.

        One send at a time, so that two quick ones can't handle the same card. ``pause`` holds
        the cards back while Anki has too many overdue reviews; an explicit send doesn't.
        """
        asked_at = self._monotonic()
        with self._lock:
            # A page waits for this answer, so time spent behind another send counts as well.
            waited = self._monotonic() - asked_at
            chosen = set(service.approve_for_send(list(item_ids)))
            result = PullResult(asked=len(chosen))
            if not chosen:
                return result
            deadline = self._monotonic() + max(10.0, SEND_SECONDS - waited)
            overdue = wait_for_anki(
                self._anki,
                self._launch,
                self._sleep,
                self._monotonic,
                self._running,
                max(0.0, WAIT_SECONDS - waited),
            )
            if overdue is None:
                result.anki_open = False
                return result
            result.overdue_count = overdue
            if pause and overdue >= service.settings().overdue_pause_threshold:
                result.paused = True
                service.record_pull_result([], [], [], overdue)
                return result
            items = [item for item in service.approved_queue_items() if item[0] in chosen]
            try:
                _unsuspend_items(self._anki, items, result, lambda: self._monotonic() < deadline)
            except AnkiUnavailable as error:
                result.interrupted = str(error)
            finally:
                service.record_pull_result(
                    result.synced, result.already_active, result.failed, result.overdue_count
                )
            _start_ankiweb_sync(self._anki, result)
            return result
