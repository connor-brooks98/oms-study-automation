"""Match a TrueLearn report's missed topics to suspended AnKing cards, for approval.

A card is green only when Gemma, comparing the closest notes side by side, picks it
and the meaning search scores it at least ``GREEN_SCORE``. One missed detail must not
bring in a whole subject, so at most ``CARDS_PER_MISS`` cards are green per question,
or the best match alone with up to ``CARDS_IN_BEST_NOTE``. A topic that names only a
subject gets no green at all. Nothing is unsuspended here: chosen cards join the
Anki queue, and sending is the queue's job.
"""

import hashlib
import json
import logging
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from oms_hub.boards.anki_sync import PREVIEW_CHARS
from oms_hub.boards.card_search import CardCopyMissing, CardSearch, SearchCard, SearchNote
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.local_models import PICK_LIMIT, LocalModelError, LocalModels
from oms_hub.boards.models import AnkiQueueItemModel
from oms_hub.boards.practice_topics import PRACTICE_TOPICS
from oms_hub.boards.report_models import (
    MatchDecisionModel,
    ReportMatchModel,
    ReportMissModel,
    TrueLearnReportModel,
)
from oms_hub.boards.service import BoardsConflict, BoardsInvalid, BoardsNotFound, BoardsService
from oms_hub.boards.truelearn_report import TrueLearnReport, is_broad, search_text

logger = logging.getLogger(__name__)

# From the December 2026 trials on made-up topics: on 70 that were not used for tuning,
# 67 of 76 green notes taught the tested point. Test any change on fresh topics.
GREEN_SCORE = 0.53
CARDS_PER_MISS = 2
# The best match is often one note with three cards. It may be green on its own.
CARDS_IN_BEST_NOTE = 3
# Gemma compares the closest eight notes, and two more if they score CLOSE_SCORE.
CLOSE_SCORE = 0.60
ALWAYS_LISTED = 8
INTERRUPTED = "Matching was interrupted. Try again."


@dataclass(frozen=True)
class Candidate:
    note: SearchNote
    score: float
    # Gemma's order of preference from 0, or None if it passed the note over.
    pick: int | None
    checked: bool = True


@dataclass(frozen=True)
class Choice:
    candidate: Candidate
    level: str
    reason: str


@dataclass(frozen=True)
class CardOut:
    card_id: int
    label: str
    state: str | None


@dataclass(frozen=True)
class MatchOut:
    id: str
    note_id: int
    preview: str
    score: float
    level: str
    reason: str
    cards: tuple[CardOut, ...]
    decision: str | None = None


@dataclass(frozen=True)
class MissOut:
    id: str
    number: int
    topic: str
    query: str
    national_average: float | None
    matched: bool
    matches: tuple[MatchOut, ...]

    def level(self, name: str) -> list[MatchOut]:
        return [match for match in self.matches if match.level == name]


@dataclass(frozen=True)
class ReportOut:
    id: str
    title: str
    completed_on: str | None
    question_count: int
    miss_count: int
    status: str
    error: str | None
    created_at: str
    kind: str
    misses: tuple[MissOut, ...] = field(default=())


def suspended_cards(note: SearchNote) -> list[SearchCard]:
    return [card for card in note.cards if card.suspended]


def choose(
    query: str, candidates: Sequence[Candidate], listed: dict[int, int] | None = None
) -> list[Choice]:
    """Give each candidate a level and the reason for it: Gemma's picks first, then by score.

    ``listed`` maps notes already green under another question to its number.
    """
    listed = listed or {}
    picked = sorted((c for c in candidates if c.pick is not None), key=lambda c: c.pick or 0)
    used = 0
    limit = CARDS_IN_BEST_NOTE
    choices = []
    for candidate in picked:
        close = candidate.score >= GREEN_SCORE
        cards = len(suspended_cards(candidate.note))
        note_id = candidate.note.note_id
        if not cards:
            # Nothing to add; say so only for a real match.
            if close:
                choices.append(Choice(candidate, "green", "Already active in Anki"))
            continue
        if is_broad(query):
            level, reason = "orange", "The topic is broad, so this may not be what you missed"
        elif not close:
            level, reason = "orange", "The best card found, but a loose match"
        elif note_id in listed:
            level, reason = "orange", f"Already listed under question {listed[note_id]}"
        elif used + cards > limit:
            level, reason = "orange", "Over the card limit for one question"
            # The best note is too big to add for you, so a lesser one is not added instead.
            limit = limit if used else 0
        else:
            level, reason = "green", "Best match for this point"
            used += cards
            limit = CARDS_PER_MISS
        choices.append(Choice(candidate, level, reason))
    for candidate in candidates:
        if candidate.pick is not None or not suspended_cards(candidate.note):
            continue
        if candidate.score < CLOSE_SCORE:
            level, reason = "red", "Probably not what you missed"
        elif not candidate.checked:
            level, reason = "orange", "Close match that Gemma could not check"
        else:
            level, reason = "orange", "Close match, but may teach a different point"
        choices.append(Choice(candidate, level, reason))
    return choices


class ReportService:
    def __init__(
        self,
        boards: BoardsService,
        search: CardSearch,
        models: LocalModels,
        submit: Callable[[Callable[[], None]], object] | None = None,
    ) -> None:
        self._boards = boards
        self._database = boards.database
        self._search = search
        self._models = models
        # One worker: two matches at once would start two copies of Gemma.
        self._submit = submit or ThreadPoolExecutor(1, "report-match").submit
        self._active: set[str] = set()
        self._lock = threading.Lock()

    def cards_refreshed_at(self) -> str | None:
        return self._search.refreshed_at()

    # -- reports ----------------------------------------------------------

    def add(self, report: TrueLearnReport) -> str:
        """Store the misses and start matching. The same test again returns the first copy."""
        with self._database.session() as session:
            existing = session.scalar(
                select(TrueLearnReportModel.id).where(
                    TrueLearnReportModel.fingerprint == report.fingerprint
                )
            )
            if existing is not None:
                return existing
            report_id = str(uuid4())
            session.add(
                TrueLearnReportModel(
                    id=report_id,
                    fingerprint=report.fingerprint,
                    title=report.title,
                    completed_on=report.completed_on,
                    question_count=len(report.questions),
                    status="matching" if report.missed else "ready",
                    created_at=self._stamp(),
                )
            )
            session.flush()
            session.add_all(
                ReportMissModel(
                    id=str(uuid4()),
                    report_id=report_id,
                    number=miss.number,
                    topic=miss.topic,
                    national_average=miss.national_average,
                    query=search_text(miss.topic),
                )
                for miss in report.missed
            )
        if report.missed:
            self._start(report_id, None)
        return report_id

    def add_practice(self) -> str:
        """Match the made-up topics, for judging. The same list again returns the first copy."""
        fingerprint = hashlib.sha256("\n".join(("practice", *PRACTICE_TOPICS)).encode()).hexdigest()
        with self._database.session() as session:
            existing = session.scalar(
                select(TrueLearnReportModel.id).where(
                    TrueLearnReportModel.fingerprint == fingerprint
                )
            )
            if existing is not None:
                return existing
            report_id = str(uuid4())
            session.add(
                TrueLearnReportModel(
                    id=report_id,
                    fingerprint=fingerprint,
                    kind="practice",
                    title="Practice topics",
                    question_count=len(PRACTICE_TOPICS),
                    status="matching",
                    created_at=self._stamp(),
                )
            )
            session.flush()
            session.add_all(
                ReportMissModel(
                    id=str(uuid4()), report_id=report_id, number=number, topic=topic, query=topic
                )
                for number, topic in enumerate(PRACTICE_TOPICS, start=1)
            )
        self._start(report_id, None)
        return report_id

    def retry(self, report_id: str) -> None:
        """Match the questions that a failed or interrupted run left out."""
        with self._database.session() as session:
            self._report(session, report_id)
        self._start(report_id, None)

    def reword(self, miss_id: str, query: str) -> str:
        """Search again for one question with the owner's words; returns its report id."""
        query = " ".join(query.split())
        if not query:
            raise BoardsInvalid("Type a few words about what you missed.")
        with self._database.session() as session:
            miss = session.get(ReportMissModel, miss_id)
            if miss is None:
                raise BoardsNotFound(miss_id)
            report_id = miss.report_id
        self._start(report_id, (miss_id, query[:300]))
        return report_id

    def status(self, report_id: str) -> str:
        with self._database.session() as session:
            return self._status(self._report(session, report_id))[0]

    def list_reports(self) -> list[ReportOut]:
        with self._database.session() as session:
            rows = session.scalars(
                select(TrueLearnReportModel).order_by(TrueLearnReportModel.created_at.desc())
            ).all()
            return [self._out(row, self._misses(session, row.id)) for row in rows]

    def detail(self, report_id: str) -> ReportOut:
        with self._database.session() as session:
            report = self._report(session, report_id)
            misses = self._misses(session, report_id)
            matches: dict[str, list[ReportMatchModel]] = {}
            for match in session.scalars(
                select(ReportMatchModel)
                .where(ReportMatchModel.miss_id.in_([miss.id for miss in misses]))
                .order_by(ReportMatchModel.rank)
            ):
                matches.setdefault(match.miss_id, []).append(match)
            decisions = {
                (row.topic, row.note_id): row.decision
                for row in session.scalars(
                    select(MatchDecisionModel).where(MatchDecisionModel.kind == report.kind)
                )
            }
            by_card, by_note = self._queue_states(
                session, {match.note_id for rows in matches.values() for match in rows}
            )
            return self._out(
                report,
                misses,
                tuple(
                    MissOut(
                        id=miss.id,
                        number=miss.number,
                        topic=miss.topic,
                        query=miss.query,
                        national_average=miss.national_average,
                        matched=miss.matched_at is not None,
                        matches=tuple(
                            MatchOut(
                                id=match.id,
                                note_id=match.note_id,
                                preview=match.card_preview,
                                score=match.score,
                                level=match.level,
                                reason=match.reason,
                                cards=tuple(
                                    CardOut(
                                        card_id,
                                        label,
                                        by_card.get(card_id) or by_note.get(match.note_id),
                                    )
                                    for card_id, label in json.loads(match.cards)
                                ),
                                decision=decisions.get((miss.query, match.note_id)),
                            )
                            for match in matches.get(miss.id, [])
                        ),
                    )
                    for miss in misses
                ),
            )

    # -- decisions --------------------------------------------------------

    def decide(self, match_id: str, decision: str | None) -> None:
        """Save whether a note fits its topic; ``None`` takes the decision back."""
        with self._database.session() as session:
            match = session.get(ReportMatchModel, match_id)
            if match is None:
                raise BoardsNotFound(match_id)
            self._decide(session, match, decision)

    def _decide(self, session: Session, match: ReportMatchModel, decision: str | None) -> None:
        miss = session.get_one(ReportMissModel, match.miss_id)
        kind = self._report(session, miss.report_id).kind
        row = session.scalar(
            select(MatchDecisionModel).where(
                MatchDecisionModel.kind == kind,
                MatchDecisionModel.topic == miss.query,
                MatchDecisionModel.note_id == match.note_id,
            )
        )
        if decision is None:
            if row is not None:
                session.delete(row)
            return
        if row is None:
            row = MatchDecisionModel(
                id=str(uuid4()), kind=kind, topic=miss.query, note_id=match.note_id
            )
            session.add(row)
        row.decision = decision
        row.score, row.pick = match.score, match.pick
        row.card_preview = match.card_preview
        row.decided_at = self._stamp()
        session.flush()

    # -- queue ------------------------------------------------------------

    def queue_cards(self, report_id: str, card_ids: Sequence[int]) -> list[str]:
        """Add the chosen cards to the Anki queue; returns the queue items to send.

        A card already waiting keeps its queue item, so a repeated or retried
        send can never add it twice. Cards already in Anki are left out. Choosing
        a card also saves its note as a good match for the question.
        """
        wanted = list(dict.fromkeys(card_ids))
        with self._database.session() as session:
            if self._report(session, report_id).kind == "practice":
                raise BoardsConflict("Practice topics never send cards to Anki.")
            matches = session.scalars(
                select(ReportMatchModel)
                .join(ReportMissModel, ReportMissModel.id == ReportMatchModel.miss_id)
                .where(ReportMissModel.report_id == report_id)
                .order_by(ReportMissModel.number, ReportMatchModel.rank)
            ).all()
            by_card: dict[int, list[ReportMatchModel]] = {}
            for match in matches:
                for card_id, _ in json.loads(match.cards):
                    by_card.setdefault(card_id, []).append(match)
            notes = {card_id: rows[0].note_id for card_id, rows in by_card.items()}
            if any(card_id not in notes for card_id in wanted):
                raise BoardsConflict("Some of those cards are no longer listed. Reload.")
            for card_id in wanted:
                # A card under two questions does not say which one it was chosen for.
                if len(by_card[card_id]) == 1:
                    self._decide(session, by_card[card_id][0], "good")
            stamp = self._stamp()
            items = []
            for card_id in wanted:
                rows = session.scalars(
                    select(AnkiQueueItemModel).where(
                        AnkiQueueItemModel.note_id == notes[card_id],
                        AnkiQueueItemModel.card_id.is_(None)
                        | (AnkiQueueItemModel.card_id == card_id),
                    )
                ).all()
                waiting = [row for row in rows if row.status in {"pending_approval", "approved"}]
                if waiting:
                    items.append(waiting[0].id)
                    continue
                if any(row.status in {"synced", "already_active"} for row in rows):
                    continue
                item = AnkiQueueItemModel(
                    id=str(uuid4()),
                    note_id=notes[card_id],
                    card_id=card_id,
                    status="pending_approval",
                    created_at=stamp,
                )
                session.add(item)
                session.flush()
                items.append(item.id)
        return items

    # -- matching ---------------------------------------------------------

    def _start(self, report_id: str, reworded: tuple[str, str] | None) -> None:
        with self._lock:
            if report_id in self._active:
                raise BoardsInvalid("This report is still being matched.")
            self._active.add(report_id)
        try:
            with self._database.session() as session:
                report = self._report(session, report_id)
                report.status, report.error = "matching", None
            self._submit(lambda: self._run(report_id, reworded))
        except BaseException:
            self._finish(report_id)
            raise

    def _finish(self, report_id: str) -> None:
        with self._lock:
            self._active.discard(report_id)

    def _run(self, report_id: str, reworded: tuple[str, str] | None) -> None:
        error: str | None = None
        try:
            self._match(report_id, reworded)
        except (LocalModelError, CardCopyMissing) as problem:
            error = str(problem)
        except Exception:
            logger.exception("Matching a TrueLearn report failed")
            error = "Matching failed. The Hub's log has the details."
        try:
            with self._database.session() as session:
                report = self._report(session, report_id)
                unmatched = any(
                    miss.matched_at is None for miss in self._misses(session, report_id)
                )
                report.status = "failed" if error and unmatched else "ready"
                report.error = error
        finally:
            self._finish(report_id)

    def _match(self, report_id: str, reworded: tuple[str, str] | None) -> None:
        with self._database.session() as session:
            misses = self._misses(session, report_id)
            if reworded:
                work = [(miss.id, reworded[1]) for miss in misses if miss.id == reworded[0]]
            else:
                work = [(miss.id, miss.query) for miss in misses if miss.matched_at is None]
        if not work:
            return
        queries = [query for _, query in work]
        # One server at a time, so the two models are never in memory together.
        with self._models.embedding_server():
            vectors = self._models.embed_queries(queries)
            found = self._search.nearest(vectors, self._models.embedding_name(), PICK_LIMIT)
        offered = [
            [
                (note, score)
                for rank, (note, score) in enumerate(notes)
                if rank < ALWAYS_LISTED or score >= CLOSE_SCORE
            ]
            for notes in found
        ]
        with self._models.judge_server():
            answers = self._models.pick_cards(
                [
                    (query, [(note.text, note.extra) for note, _ in notes])
                    for query, notes in zip(queries, offered, strict=True)
                ]
            )
        with self._database.session() as session:
            for (miss_id, query), notes, picks in zip(work, offered, answers, strict=True):
                order = {position: pick for pick, position in enumerate(picks or [])}
                candidates = [
                    Candidate(note, score, order.get(position), checked=picks is not None)
                    for position, (note, score) in enumerate(notes)
                ]
                self._store(session, report_id, miss_id, query, candidates)

    def _store(
        self,
        session: Session,
        report_id: str,
        miss_id: str,
        query: str,
        candidates: list[Candidate],
    ) -> None:
        listed = {
            note_id: number
            for note_id, number in session.execute(
                select(ReportMatchModel.note_id, ReportMissModel.number)
                .join(ReportMissModel, ReportMissModel.id == ReportMatchModel.miss_id)
                .where(
                    ReportMissModel.report_id == report_id,
                    ReportMissModel.id != miss_id,
                    ReportMatchModel.level == "green",
                )
            )
        }
        session.execute(delete(ReportMatchModel).where(ReportMatchModel.miss_id == miss_id))
        for rank, choice in enumerate(choose(query, candidates, listed)):
            note = choice.candidate.note
            session.add(
                ReportMatchModel(
                    id=str(uuid4()),
                    miss_id=miss_id,
                    note_id=note.note_id,
                    rank=rank,
                    score=choice.candidate.score,
                    pick=choice.candidate.pick,
                    level=choice.level,
                    reason=choice.reason,
                    card_preview=note.text[: PREVIEW_CHARS * 2],
                    cards=json.dumps(
                        [[card.card_id, card.label] for card in suspended_cards(note)]
                    ),
                )
            )
        miss = session.get_one(ReportMissModel, miss_id)
        miss.query = query
        miss.matched_at = self._stamp()
        session.flush()

    # -- helpers ----------------------------------------------------------

    def _stamp(self) -> str:
        return to_utc_iso(self._boards.now())

    @staticmethod
    def _report(session: Session, report_id: str) -> TrueLearnReportModel:
        report = session.get(TrueLearnReportModel, report_id)
        if report is None:
            raise BoardsNotFound(report_id)
        return report

    @staticmethod
    def _misses(session: Session, report_id: str) -> Sequence[ReportMissModel]:
        return session.scalars(
            select(ReportMissModel)
            .where(ReportMissModel.report_id == report_id)
            .order_by(ReportMissModel.number)
        ).all()

    @staticmethod
    def _queue_states(
        session: Session, note_ids: set[int]
    ) -> tuple[dict[int, str], dict[int, str]]:
        """Queue status by card, and by note for items that cover every card on the note."""
        by_card: dict[int, str] = {}
        by_note: dict[int, str] = {}
        for item in session.scalars(
            select(AnkiQueueItemModel)
            .where(AnkiQueueItemModel.note_id.in_(note_ids), AnkiQueueItemModel.status != "skipped")
            .order_by(AnkiQueueItemModel.created_at)
        ):
            if item.card_id is None:
                by_note[item.note_id] = item.status
            else:
                by_card[item.card_id] = item.status
        return by_card, by_note

    def _status(self, report: TrueLearnReportModel) -> tuple[str, str | None]:
        """A report left ``matching`` by a restart is shown as failed, so it can be retried."""
        if report.status == "matching" and report.id not in self._active:
            return "failed", INTERRUPTED
        return report.status, report.error

    def _out(
        self,
        report: TrueLearnReportModel,
        misses: Sequence[ReportMissModel],
        detail: tuple[MissOut, ...] = (),
    ) -> ReportOut:
        status, error = self._status(report)
        return ReportOut(
            id=report.id,
            title=report.title,
            completed_on=report.completed_on,
            question_count=report.question_count,
            miss_count=len(misses),
            status=status,
            error=error,
            created_at=report.created_at,
            kind=report.kind,
            misses=detail,
        )
