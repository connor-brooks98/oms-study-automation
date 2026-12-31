"""Suggest related AnKing notes for misses with no exact QID match.

Read-only against Anki: only ``findNotes`` and ``notesInfo``. The owner reviews
the stored suggestions later; nothing here queues or unsuspends a card.
"""

import re
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from oms_hub.boards.anki_sync import AnkiError, AnkiUnavailable, SafeAnkiConnect, card_preview
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.models import (
    AnkingQidIndexModel,
    AnkiQueueItemModel,
    MissedQuestionModel,
    QuestionBlockModel,
    RelatedSuggestionModel,
)
from oms_hub.boards.service import UNDONE_BLOCK, BoardsConflict, BoardsNotFound, BoardsService

ANKING_TAG_QUERY = "tag:#AK_Step1_v12::*"
MAX_TERMS = 4
MAX_MISSES_PER_RUN = 25
NIGHTLY_RUNS = 8
WINDOW_DAYS = 14

_WORD = re.compile(r"[a-z]{4,}")
STOPWORDS = frozenset(
    "with from that this which what when there their into have been most more than then "
    "also does will about after before because patient patients presents following".split()
)


def search_terms(takeaway: str | None, block_topic: str | None) -> list[str]:
    """Up to four distinct lowercase words of 4+ letters, stopwords removed."""
    terms: dict[str, None] = {}
    for word in _WORD.findall(f"{takeaway or ''} {block_topic or ''}".lower()):
        if word not in STOPWORDS:
            terms.setdefault(word)
    return list(terms)[:MAX_TERMS]


def _candidates(service: BoardsService) -> list[tuple[str, list[str]]]:
    cutoff = to_utc_iso(service.now() - timedelta(days=WINDOW_DAYS))
    found: list[tuple[str, list[str]]] = []
    with service.database.session() as session:
        # Open suggestions wait for the owner; a new takeaway clears them and the stamp.
        suggested = select(RelatedSuggestionModel.missed_q_id).where(
            RelatedSuggestionModel.status == "suggested"
        )
        rows = session.execute(
            select(
                MissedQuestionModel.id, MissedQuestionModel.takeaway, QuestionBlockModel.block_topic
            )
            .join(QuestionBlockModel, QuestionBlockModel.id == MissedQuestionModel.block_id)
            .where(
                QuestionBlockModel.deleted_at.is_(None),
                MissedQuestionModel.provider.in_(("truelearn", "uworld")),
                MissedQuestionModel.created_at >= cutoff,
                MissedQuestionModel.related_searched_at.is_(None),
                MissedQuestionModel.id.not_in(suggested),
                ~select(AnkingQidIndexModel.note_id)
                .where(
                    AnkingQidIndexModel.provider == MissedQuestionModel.provider,
                    AnkingQidIndexModel.raw_qid == MissedQuestionModel.raw_qid,
                )
                .exists(),
            )
            .order_by(MissedQuestionModel.created_at, MissedQuestionModel.id)
        ).all()
        for miss_id, takeaway, topic in rows:
            terms = search_terms(takeaway, topic)
            if terms:
                found.append((miss_id, terms))
            if len(found) >= MAX_MISSES_PER_RUN:
                break
    return found


def _queued_notes(service: BoardsService) -> set[int]:
    with service.database.session() as session:
        return set(session.scalars(select(AnkiQueueItemModel.note_id)))


def _find(anki: SafeAnkiConnect, terms: list[str]) -> tuple[list[int], list[str]]:
    for size in range(len(terms), 0, -1):
        used = terms[:size]
        notes = anki.invoke("findNotes", query=f"{ANKING_TAG_QUERY} {' '.join(used)}")
        if notes:
            return sorted({int(note) for note in notes}), used
    return [], terms


def suggest_related(service: BoardsService, anki: SafeAnkiConnect, per_miss: int = 10) -> int:
    """Store related-note suggestions for unmatched recent misses; returns rows stored."""
    stored = 0
    queued = _queued_notes(service)
    try:
        for miss_id, terms in _candidates(service):
            try:
                stored += _suggest_for(service, anki, miss_id, terms, queued, per_miss)
            except AnkiError:
                continue  # one bad answer; leave this miss unsearched and move on
    except AnkiUnavailable:
        pass
    return stored


def suggest_all_related(service: BoardsService, anki: SafeAnkiConnect) -> int:
    """Nightly, while Anki is open anyway: every miss that waits, not just one run's worth."""
    stored = 0
    for _ in range(NIGHTLY_RUNS):
        if not _candidates(service):
            break
        stored += suggest_related(service, anki)
    return stored


def _suggest_for(
    service: BoardsService,
    anki: SafeAnkiConnect,
    miss_id: str,
    terms: list[str],
    queued: set[int],
    per_miss: int,
) -> int:
    note_ids, used = _find(anki, terms)
    decided = _decided_notes(service, miss_id)
    note_ids = [note for note in note_ids if note not in queued and note not in decided][:per_miss]
    previews: dict[int, str | None] = {}
    if note_ids:
        previews = {
            int(note["noteId"]): card_preview(note.get("fields", {}))
            for note in anki.invoke("notesInfo", notes=note_ids)
            if note
        }
    stamp = to_utc_iso(service.now())
    with service.database.session() as session:
        for note_id in note_ids:
            session.add(
                RelatedSuggestionModel(
                    id=str(uuid4()),
                    missed_q_id=miss_id,
                    note_id=note_id,
                    card_preview=previews.get(note_id),
                    search_text=" ".join(used)[:200],
                    status="suggested",
                    created_at=stamp,
                )
            )
        miss = session.get(MissedQuestionModel, miss_id)
        if miss is not None:
            miss.related_searched_at = stamp
    return len(note_ids)


def _decided_notes(service: BoardsService, miss_id: str) -> set[int]:
    """Notes not to offer again: any row for this miss, or a decision in the same block."""
    with service.database.session() as session:
        block_id = select(MissedQuestionModel.block_id).where(MissedQuestionModel.id == miss_id)
        return set(
            session.scalars(
                select(RelatedSuggestionModel.note_id)
                .join(
                    MissedQuestionModel,
                    MissedQuestionModel.id == RelatedSuggestionModel.missed_q_id,
                )
                .where(
                    (RelatedSuggestionModel.missed_q_id == miss_id)
                    | (
                        MissedQuestionModel.block_id.in_(block_id)
                        & (RelatedSuggestionModel.status != "suggested")
                    )
                )
            )
        )


@dataclass(frozen=True)
class RelatedCard:
    id: str
    note_id: int
    card_preview: str | None


def suggestions_for_block(service: BoardsService, block_id: str) -> dict[str, list[RelatedCard]]:
    """Open ("suggested") suggestions for a block's misses, grouped by missed id."""
    grouped: dict[str, list[RelatedCard]] = {}
    with service.database.session() as session:
        rows = session.execute(
            select(
                RelatedSuggestionModel.missed_q_id,
                RelatedSuggestionModel.id,
                RelatedSuggestionModel.note_id,
                RelatedSuggestionModel.card_preview,
            )
            .join(MissedQuestionModel, MissedQuestionModel.id == RelatedSuggestionModel.missed_q_id)
            .join(QuestionBlockModel, QuestionBlockModel.id == MissedQuestionModel.block_id)
            .where(
                MissedQuestionModel.block_id == block_id,
                QuestionBlockModel.deleted_at.is_(None),
                RelatedSuggestionModel.status == "suggested",
            )
            .order_by(RelatedSuggestionModel.created_at, RelatedSuggestionModel.note_id)
        ).all()
    for missed_id, suggestion_id, note_id, preview in rows:
        grouped.setdefault(missed_id, []).append(RelatedCard(suggestion_id, note_id, preview))
    return grouped


def _require_live(session: Session, suggestion: RelatedSuggestionModel) -> QuestionBlockModel:
    """Suggestions of an undone block are not reviewable, like any other edit on it."""
    block = session.scalar(
        select(QuestionBlockModel)
        .join(MissedQuestionModel, MissedQuestionModel.block_id == QuestionBlockModel.id)
        .where(MissedQuestionModel.id == suggestion.missed_q_id)
    )
    if block is None:
        raise BoardsNotFound(suggestion.id)
    if block.deleted_at is not None:
        raise BoardsConflict(UNDONE_BLOCK)
    return block


def _decide_siblings(
    session: Session, suggestion: RelatedSuggestionModel, block_id: str, status: str
) -> None:
    """The same note, still open under another miss of the block, gets the same decision."""
    siblings = session.scalars(
        select(RelatedSuggestionModel)
        .join(MissedQuestionModel, MissedQuestionModel.id == RelatedSuggestionModel.missed_q_id)
        .where(
            MissedQuestionModel.block_id == block_id,
            RelatedSuggestionModel.note_id == suggestion.note_id,
            RelatedSuggestionModel.status == "suggested",
            RelatedSuggestionModel.id != suggestion.id,
        )
    )
    for sibling in siblings:
        sibling.status = status


def queue_suggestion(service: BoardsService, suggestion_id: str) -> str:
    """Send a suggestion to the approval queue (once per note) and mark it queued.

    Returns the row's status afterwards: a dismissed suggestion stays dismissed.
    """
    with service.database.session() as session:
        suggestion = session.get(RelatedSuggestionModel, suggestion_id)
        if suggestion is None:
            raise BoardsNotFound(suggestion_id)
        block = _require_live(session, suggestion)
        if suggestion.status == "suggested":
            already = session.scalar(
                select(AnkiQueueItemModel.id).where(
                    AnkiQueueItemModel.note_id == suggestion.note_id
                )
            )
            if already is None:
                session.add(
                    AnkiQueueItemModel(
                        id=str(uuid4()),
                        missed_q_id=suggestion.missed_q_id,
                        note_id=suggestion.note_id,
                        status="pending_approval",
                        created_at=to_utc_iso(service.now()),
                    )
                )
            suggestion.status = "queued"
            _decide_siblings(session, suggestion, block.id, "queued")
        return suggestion.status


def dismiss_suggestion(service: BoardsService, suggestion_id: str) -> str:
    """Hide a suggestion; returns the row's status afterwards (a queued one stays queued)."""
    with service.database.session() as session:
        suggestion = session.get(RelatedSuggestionModel, suggestion_id)
        if suggestion is None:
            raise BoardsNotFound(suggestion_id)
        block = _require_live(session, suggestion)
        if suggestion.status == "suggested":
            suggestion.status = "dismissed"
            _decide_siblings(session, suggestion, block.id, "dismissed")
        return suggestion.status
