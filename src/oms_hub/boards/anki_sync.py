"""Local AnkiConnect commands: ``oms-hub boards anki-export`` and ``anki-pull``.

The Hub and Anki share the Mac mini, so these call ``BoardsService`` in-process
and talk to AnkiConnect on loopback only. ``AnkiSender`` does the same for the
site's "Send to Anki". They can read notes and cards, unsuspend cards and start
an AnkiWeb sync; nothing else. Review history, intervals and FSRS state are
never touched.
"""

import html
import logging
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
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
# Together under the 100 s Cloudflare allows a request.
LAUNCH_SECONDS = 40.0
SEND_SECONDS = 60.0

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
    paused: bool = False
    overdue_count: int = 0
    synced: list[str] = field(default_factory=list)
    already_active: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    interrupted: str | None = None
    sync_started: bool = False
    cards_unsuspended: int = 0
    # Queue items a send tried to handle; the rest of them stay approved.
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
            if self.sync_started:
                parts.append("Now sync Anki on your other computer to get them there.")
            elif cards:
                parts.append("Anki on the mini didn't start its sync, so sync it there first.")
            message = " ".join(parts)
        return message

    def summary(self) -> str:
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


def pull_approved_queue(service: BoardsService, anki: SafeAnkiConnect) -> PullResult:
    """Unsuspend approved AnKing cards, unless Anki's overdue backlog pauses the queue.

    Anki closed → nothing happens (exit 0). If AnkiConnect drops mid-run, only
    the cards already handled are recorded; the rest stay approved for next time.
    """
    result = PullResult()
    try:
        anki.invoke("version")
        result.overdue_count = len(anki.invoke("findCards", query=OVERDUE_QUERY))
    except AnkiUnavailable:
        result.anki_open = False
        return result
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
    """Start Anki on this Mac, behind the other windows."""
    try:
        subprocess.run(["/usr/bin/open", "-g", "-a", "Anki"], check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        logger.warning("Anki could not be started", exc_info=True)


def wait_for_anki(
    anki: SafeAnkiConnect,
    launch: Callable[[], None] = open_anki,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int | None:
    """The overdue count once Anki's collection answers, starting Anki if it is closed."""
    give_up = monotonic() + LAUNCH_SECONDS
    launched = False
    while True:
        try:
            return len(anki.invoke("findCards", query=OVERDUE_QUERY))
        except AnkiUnavailable:
            if not launched:
                launch()
                launched = True
        except AnkiError:
            pass  # open, but still loading its collection
        if monotonic() >= give_up:
            return None
        sleep(1.0)


class AnkiSender:
    """Send to Anki: unsuspend chosen queue items now, on the computer the Hub runs on."""

    def __init__(
        self,
        anki: SafeAnkiConnect | None = None,
        launch: Callable[[], None] = open_anki,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._anki = anki or SafeAnkiConnect()
        self._launch = launch
        self._sleep = sleep
        self._monotonic = monotonic
        self._lock = threading.Lock()

    def send(self, service: BoardsService, item_ids: Iterable[str]) -> PullResult:
        """Approve the items, then unsuspend them. What Anki misses stays approved.

        The overdue pause applies to the background job, not to this explicit request.
        """
        with self._lock:
            chosen = set(service.approve_for_send(list(item_ids)))
            result = PullResult(asked=len(chosen))
            if not chosen:
                return result
            deadline = self._monotonic() + SEND_SECONDS
            overdue = wait_for_anki(self._anki, self._launch, self._sleep, self._monotonic)
            if overdue is None:
                result.anki_open = False
                return result
            result.overdue_count = overdue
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
