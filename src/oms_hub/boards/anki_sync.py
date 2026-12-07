"""Local AnkiConnect commands: ``oms-hub boards anki-export`` and ``anki-pull``.

The Hub and Anki share the Mac mini, so these call ``BoardsService`` in-process
and talk to AnkiConnect on loopback only. They can read notes and cards and
unsuspend cards; nothing else. Review history, intervals and FSRS state are
never touched.
"""

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

import httpx

from oms_hub.boards.schemas import AnkingIndexRow
from oms_hub.boards.service import BoardsService

ANKI_CONNECT_URL = "http://127.0.0.1:8765"
ALLOWED_ACTIONS = frozenset(
    {"version", "findNotes", "notesInfo", "findCards", "areSuspended", "unsuspend"}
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

_QID = re.compile(r"^[A-Za-z0-9-]{1,32}$")
_HTML_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


class AnkiUnavailable(RuntimeError):
    """Anki is closed or AnkiConnect is not answering."""


class AnkiError(RuntimeError):
    """AnkiConnect answered with an error."""


class SafeAnkiConnect:
    """AnkiConnect limited to read actions and ``unsuspend``."""

    def __init__(self, url: str = ANKI_CONNECT_URL, client: httpx.Client | None = None) -> None:
        self._url = url
        self._client = client or httpx.Client(timeout=30.0)

    def invoke(self, action: str, **params: Any) -> Any:
        if action not in ALLOWED_ACTIONS:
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

    @property
    def exit_code(self) -> int:
        return 1 if self.interrupted else 0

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
        for item_id, note_id in service.approved_queue_items():
            try:
                cards = [int(card) for card in anki.invoke("findCards", query=f"nid:{note_id}")]
                if not cards:
                    result.failed.append((item_id, "This note is no longer in Anki."))
                    continue
                suspended = anki.invoke("areSuspended", cards=cards)
                if not isinstance(suspended, list) or len(suspended) != len(cards):
                    raise AnkiError("areSuspended did not answer for every card")
                to_unsuspend = [
                    card
                    for card, is_suspended in zip(cards, suspended, strict=True)
                    if is_suspended
                ]
                if to_unsuspend:
                    anki.invoke("unsuspend", cards=to_unsuspend)
                    result.synced.append(item_id)
                else:
                    result.already_active.append(item_id)
            except AnkiError as error:
                result.failed.append((item_id, str(error)))
    except AnkiUnavailable as error:
        result.interrupted = str(error)
    finally:
        service.record_pull_result(
            result.synced, result.already_active, result.failed, result.overdue_count
        )
    return result
