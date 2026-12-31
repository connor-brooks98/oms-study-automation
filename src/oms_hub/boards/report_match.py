"""Match a TrueLearn report's missed topics to suspended AnKing cards.

Gemma on this computer picks the cards, or Sonnet when Settings says so
(``claude_picks``), with Gemma for any question that Sonnet could not answer.

A card is green only when Gemma, comparing the closest notes side by side, picks it
after thinking, at least ``MIN_VOTES`` of its quick passes pick it too, and the meaning
search scores it at least ``GREEN_SCORE``. From Sonnet, one sure pick replaces
Gemma's votes; the score still counts. One missed detail must not
bring in a whole subject, so at most ``CARDS_PER_MISS`` cards are green per question,
or the best match alone with up to ``CARDS_IN_BEST_NOTE``. A topic that names only a
subject gets no green at all.

Green cards are sent to Anki as soon as matching ends, with no approval. For the
questions left without one, the owner is shown the ``REVIEW_LIMIT`` best remaining
notes to add or skip.
"""

import json
import logging
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from oms_hub.boards.anki_sync import PREVIEW_CHARS, PullResult
from oms_hub.boards.card_search import CardCopyMissing, CardSearch, SearchCard, SearchNote
from oms_hub.boards.claude_picks import claude_picks
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.local_models import PICK_LIMIT, LocalModelError, LocalModels
from oms_hub.boards.models import AnkiQueueItemModel
from oms_hub.boards.report_models import (
    PICKERS,
    ReportMatchModel,
    ReportMissModel,
    TrueLearnReportModel,
)
from oms_hub.boards.service import BoardsConflict, BoardsInvalid, BoardsNotFound, BoardsService
from oms_hub.boards.truelearn_report import TrueLearnReport, is_broad, search_text
from oms_hub.lecture_cards.claude_cli import Claude

logger = logging.getLogger(__name__)

# From the December 2026 trials on made-up topics: on 92 that were not used for tuning,
# 88 of 90 green notes taught the tested point. Test any change on fresh topics.
GREEN_SCORE = 0.50
MIN_VOTES = 2
CARDS_PER_MISS = 2
# The best match is often one note with three cards. It may be green on its own.
CARDS_IN_BEST_NOTE = 3
# Gemma compares the closest eight notes, and two more if they score CLOSE_SCORE.
CLOSE_SCORE = 0.60
ALWAYS_LISTED = 8
REVIEW_LIMIT = 10
INTERRUPTED = "Matching was interrupted. Try again."


@dataclass(frozen=True)
class Candidate:
    note: SearchNote
    score: float
    # The picker's order of preference from 0, or None if it passed the note over.
    pick: int | None
    # How many of Gemma's quick passes picked it. A sure pick of Sonnet's has ``MIN_VOTES``.
    votes: int = 0
    checked: bool = True
    picker: str = "gemma"

    @property
    def agreed(self) -> bool:
        return self.pick is not None and self.votes >= MIN_VOTES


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
    skipped: bool

    @property
    def sent(self) -> bool:
        return any(card.state for card in self.cards)


@dataclass(frozen=True)
class MissOut:
    id: str
    number: int
    topic: str
    query: str
    national_average: float | None
    matched: bool
    matches: tuple[MatchOut, ...]
    picked_by: str | None = None

    def level(self, name: str) -> list[MatchOut]:
        return [match for match in self.matches if match.level == name]

    @property
    def covered(self) -> bool:
        """Whether this question's best note is in Anki or on its way."""
        return bool(self.level("green")) or any(match.sent for match in self.matches[:1])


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
    sent_note: str | None
    misses: tuple[MissOut, ...] = field(default=())

    @property
    def added(self) -> list[tuple[MissOut, MatchOut]]:
        """Each note once, under the first question whose own match it is."""
        sent = [(miss, match) for miss in self.misses for match in miss.matches if match.sent]
        sent.sort(key=lambda pair: pair[1].level != "green")
        first: dict[int, tuple[MissOut, MatchOut]] = {}
        for miss, match in sent:
            first.setdefault(match.note_id, (miss, match))
        return sorted(first.values(), key=lambda pair: pair[0].number)

    @property
    def pickers(self) -> list[tuple[str, int]]:
        """Which models picked, and for how many questions each."""
        named = Counter(miss.picked_by for miss in self.misses if miss.picked_by)
        return [(name.title(), named[name]) for name in reversed(PICKERS) if named[name]]

    @property
    def review(self) -> list[tuple[MissOut, MatchOut]]:
        """The best note for each question with no card yet, closest first, up to the limit."""
        best = []
        for miss in self.misses:
            if miss.covered or any(match.skipped for match in miss.matches):
                continue
            offered = miss.level("orange")
            if offered:
                best.append((miss, offered[0]))
        best.sort(key=lambda pair: -pair[1].score)
        return best[:REVIEW_LIMIT]


@dataclass(frozen=True)
class _Question:
    """A miss to match, with the closest notes and their scores."""

    miss_id: str
    query: str
    notes: list[tuple[SearchNote, float]]

    def text(self) -> tuple[str, list[tuple[str, str]]]:
        """All that a picker is told: the topic, and each note's text and extra."""
        return self.query, [(note.text, note.extra) for note, _ in self.notes]


def suspended_cards(note: SearchNote) -> list[SearchCard]:
    return [card for card in note.cards if card.suspended]


def choose(
    query: str, candidates: Sequence[Candidate], listed: dict[int, int] | None = None
) -> list[Choice]:
    """Give each candidate a level and the reason for it, the most likely first.

    ``listed`` maps notes already green under another question to its number.
    """
    listed = listed or {}
    picked = sorted((c for c in candidates if c.agreed), key=lambda c: c.pick or 0)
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
    rest = [c for c in candidates if not c.agreed and suspended_cards(c.note)]
    rest.sort(key=lambda c: (c.pick is None, -c.votes, c.pick or 0, -c.score))
    for candidate in rest:
        if candidate.pick is not None or candidate.votes:
            level, reason = "orange", f"{candidate.picker.title()} was not sure about this one"
        elif candidate.score < CLOSE_SCORE:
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
        send: Callable[[Sequence[str]], PullResult],
        submit: Callable[[Callable[[], None]], object] | None = None,
        claude: Claude | None = None,
    ) -> None:
        self._boards = boards
        self._database = boards.database
        self._search = search
        self._models = models
        self._send = send
        # None while Gemma does all the picking.
        self._claude = claude
        # One worker: two matches at once would start two copies of Gemma.
        self._submit = submit or ThreadPoolExecutor(1, "report-match").submit
        self._active: set[str] = set()
        self._lock = threading.Lock()

    @property
    def asks_sonnet(self) -> bool:
        return self._claude is not None

    def cards_refreshed_at(self) -> str | None:
        return self._search.refreshed_at()

    def cards_stale(self) -> bool:
        """Whether a nightly copy was missed."""
        return self._search.is_stale(self._boards.now())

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
                                skipped=match.skipped,
                            )
                            for match in matches.get(miss.id, [])
                        ),
                        picked_by=miss.picked_by,
                    )
                    for miss in misses
                ),
            )

    # -- queue ------------------------------------------------------------

    def skip(self, match_id: str) -> None:
        """The owner doesn't want this note; stop asking about its question."""
        with self._database.session() as session:
            match = session.get(ReportMatchModel, match_id)
            if match is None:
                raise BoardsNotFound(match_id)
            match.skipped = True

    def _send_greens(self, report_id: str) -> None:
        """Unsuspend every green card. What Anki misses stays approved in the queue."""
        note = "The green cards could not be sent. Check the Anki queue."
        try:
            cards = [
                card.card_id
                for miss in self.detail(report_id).misses
                for match in miss.level("green")
                for card in match.cards
                if card.state is None
            ]
            if not cards:
                return
            note = self._send(self.queue_cards(report_id, cards)).message()
        except Exception:
            logger.exception("Sending a report's green cards failed")
        with self._database.session() as session:
            self._report(session, report_id).sent_note = note[:300]

    def queue_cards(self, report_id: str, card_ids: Sequence[int]) -> list[str]:
        """Add the chosen cards to the Anki queue; returns the queue items to send.

        A card already waiting keeps its queue item, so a repeated or retried
        send can never add it twice. Cards already in Anki are left out.
        """
        wanted = list(dict.fromkeys(card_ids))
        with self._database.session() as session:
            self._report(session, report_id)
            notes = {
                card_id: match.note_id
                for match in session.scalars(
                    select(ReportMatchModel)
                    .join(ReportMissModel, ReportMissModel.id == ReportMatchModel.miss_id)
                    .where(ReportMissModel.report_id == report_id)
                )
                for card_id, _ in json.loads(match.cards)
            }
            if any(card_id not in notes for card_id in wanted):
                raise BoardsConflict("Some of those cards are no longer listed. Reload.")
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
        if error is None:
            self._send_greens(report_id)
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
        questions = [
            _Question(miss_id, query, notes)
            for (miss_id, query), notes in zip(work, offered, strict=True)
        ]
        left = self._ask_claude(report_id, questions) if self._claude else questions
        if left:
            self._ask_gemma(report_id, left)

    def _ask_claude(self, report_id: str, questions: list[_Question]) -> list[_Question]:
        """Store Sonnet's picks; returns the questions that Gemma must pick for instead."""
        assert self._claude is not None
        # The trial gave Sonnet the closest eight only.
        asked = [replace(question, notes=question.notes[:ALWAYS_LISTED]) for question in questions]
        answers = claude_picks(self._claude, [question.text() for question in asked])
        left = []
        with self._database.session() as session:
            for question, short, picks in zip(questions, asked, answers, strict=True):
                if picks is None:
                    left.append(question)
                    continue
                order = {card: pick for pick, card in enumerate((*picks.sure, *picks.unsure))}
                candidates = [
                    Candidate(
                        note,
                        score,
                        order.get(position),
                        MIN_VOTES if position in picks.sure else 0,
                        picker="sonnet",
                    )
                    for position, (note, score) in enumerate(short.notes)
                ]
                self._store(
                    session, report_id, question.miss_id, question.query, candidates, "sonnet"
                )
        return left

    def _ask_gemma(self, report_id: str, questions: list[_Question]) -> None:
        with self._models.judge_server():
            answers = self._models.pick_cards([question.text() for question in questions])
        with self._database.session() as session:
            for question, picks in zip(questions, answers, strict=True):
                order = {position: pick for pick, position in enumerate(picks.thought or ())}
                candidates = [
                    Candidate(
                        note,
                        score,
                        order.get(position),
                        picks.votes[position],
                        checked=picks.thought is not None,
                    )
                    for position, (note, score) in enumerate(question.notes)
                ]
                self._store(
                    session, report_id, question.miss_id, question.query, candidates, "gemma"
                )

    def _store(
        self,
        session: Session,
        report_id: str,
        miss_id: str,
        query: str,
        candidates: list[Candidate],
        picker: str,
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
        miss.picked_by = picker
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
            sent_note=report.sent_note,
            misses=detail,
        )
