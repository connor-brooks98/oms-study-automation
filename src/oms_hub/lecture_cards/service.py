"""Build a lecture's deck in the background and keep the result for its page."""

import html
import logging
import re
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from oms_hub.artifacts import ArtifactError, ArtifactRole, ArtifactService
from oms_hub.boards.card_search import CARDS_QUERY, CardCopyMissing, CardSearch, SearchNote
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.local_models import LocalModelError, LocalModels
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.ingestion.domain import StudyRevision, UploadKind
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.lecture_cards.claude_cli import Claude, ClaudeError
from oms_hub.lecture_cards.deck import Deck, Item, Limits, build
from oms_hub.lecture_cards.facts import (
    Check,
    Fact,
    FactList,
    Picks,
    Strength,
    checked,
    strength,
)
from oms_hub.lecture_cards.models import LectureDeckModel
from oms_hub.lecture_cards.prompts import (
    CHECK_SYSTEM,
    FACTS_MODEL,
    FACTS_SYSTEM,
    PICK_SYSTEM,
    REVIEW_MODEL,
    WRITE_SYSTEM,
)
from oms_hub.lecture_cards.source import Slides, contact_sheets, cue_snippets, read_slides
from oms_hub.repositories import CatalogRepository

logger = logging.getLogger(__name__)

# Professors also teach what AnKing files under Step 2, so lectures search their own copy.
LECTURE_COPY_NAME = "anking-lecture-search.db"
LECTURE_CARDS_QUERY = f"{CARDS_QUERY} OR tag:#AK_Step2_v12::*"
SHOWN_NOTES = 12
INTERRUPTED = "Building was interrupted. Try again."
# AnKing has nothing for these courses, so their decks are written from scratch.
CUSTOM_COURSES = re.compile(r"(?:EPC|OPP)\b", re.I)
WHY = {
    Strength.SPOKEN_AND_MARKED: "The professor stressed it out loud",
    Strength.SPOKEN: "The professor stressed it out loud",
    Strength.MARKED_AND_OBJECTIVE: "Stressed, and answers an objective",
    Strength.MARKED: "Marked on the slides or repeated",
    Strength.OBJECTIVE: "Answers an objective",
}
_ALLOWED_TAGS = re.compile(r"&lt;(/?(?:b|u|i|sub|sup)|br ?/?)&gt;")


class DeckNotReady(ValueError):
    """A deck cannot be built now; the message says why."""


class CardOut(BaseModel):
    text: str
    cards: int
    why: str
    facts: list[str]
    note_id: int | None = None
    back: list[str] = []
    image: str = ""
    clip: str = ""
    reason: str = ""

    @property
    def text_html(self) -> str:
        return card_html(self.text)

    @property
    def back_html(self) -> list[str]:
        return [card_html(line) for line in self.back]


class DeckOut(BaseModel):
    anking_cards: int
    custom_cards: int
    soft_limit: int
    hard_limit: int
    kept: list[CardOut]
    left: list[CardOut]
    no_card: list[str]
    objectives_without_card: list[str]
    conflicts: list[str]

    @property
    def notes(self) -> list[CardOut]:
        return [card for card in self.kept if card.note_id is not None]

    @property
    def customs(self) -> list[CardOut]:
        return [card for card in self.kept if card.note_id is None]


@dataclass(frozen=True)
class DeckState:
    status: str
    error: str | None
    started_at: str
    outdated: bool
    deck: DeckOut | None


@dataclass(frozen=True)
class _Lecture:
    course: str
    topic: str
    hours: int
    slides: Path
    pdf: Path
    transcripts: tuple[str, ...]
    recordings: tuple[str, ...]


def lecture_card_search(settings: Settings) -> CardSearch:
    return CardSearch(settings.data_dir / LECTURE_COPY_NAME, LECTURE_CARDS_QUERY)


def card_html(text: str) -> str:
    """Claude's or AnKing's text with only bold, underline, italics and line breaks kept."""
    return _ALLOWED_TAGS.sub(r"<\1>", html.escape(text, quote=False))


class LectureCardService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        search: CardSearch,
        models: LocalModels,
        claude: Claude,
        clock: Callable[[], datetime],
        submit: Callable[[Callable[[], None]], object],
    ) -> None:
        self._database = database
        self._artifacts = ArtifactService(database, settings)
        self._ingestion = IngestionRepository(database)
        self._catalog = CatalogRepository(database)
        self._search = search
        self._models = models
        self._claude = claude
        self._clock = clock
        self._submit = submit
        self._active: set[int] = set()
        self._lock = threading.Lock()

    # -- reading ------------------------------------------------------------

    def state(self, lecture_id: int) -> DeckState | None:
        with self._database.session() as session:
            row = session.get(LectureDeckModel, lecture_id)
            if row is None:
                return None
            status, error = row.status, row.error
            deck = DeckOut.model_validate_json(row.deck) if row.deck else None
            started_at, sources = row.started_at, row.sources
        if status == "building" and lecture_id not in self._active:
            status, error = "failed", INTERRUPTED
        return DeckState(
            status=status,
            error=error,
            started_at=started_at,
            outdated=sources != self._sources(lecture_id),
            deck=deck,
        )

    def problem(self, lecture_id: int) -> str | None:
        """Why this lecture's deck cannot be built yet, or None when it can."""
        slides, transcripts = self._revisions(lecture_id)
        if slides is None:
            return "Upload the slides first."
        if any(transcript is None for transcript in transcripts):
            return "Upload the transcript first."
        course = self._catalog.lecture_group(lecture_id)[0].subject
        if not CUSTOM_COURSES.match(course) and self._search.refreshed_at() is None:
            return "The searchable copy of your AnKing cards has not been built yet."
        return None

    # -- building -----------------------------------------------------------

    def start(self, lecture_id: int) -> None:
        problem = self.problem(lecture_id)
        if problem:
            raise DeckNotReady(problem)
        with self._lock:
            if lecture_id in self._active:
                return
            self._active.add(lecture_id)
        try:
            self._save(
                lecture_id,
                status="building",
                error=None,
                started_at=to_utc_iso(self._clock()),
                sources=self._sources(lecture_id),
            )
            self._submit(lambda: self._run(lecture_id))
        except BaseException:
            self._active.discard(lecture_id)
            raise

    def _run(self, lecture_id: int) -> None:
        try:
            deck = self._build(self._lecture(lecture_id))
            self._save(lecture_id, status="ready", error=None, deck=deck.model_dump_json())
        except (ClaudeError, LocalModelError, CardCopyMissing, ArtifactError) as error:
            self._save(lecture_id, status="failed", error=str(error)[:300])
        except Exception:
            logger.exception("Building the deck for lecture %s failed", lecture_id)
            self._save(lecture_id, status="failed", error="The deck could not be built. Try again.")
        finally:
            self._active.discard(lecture_id)

    def _build(self, lecture: _Lecture) -> DeckOut:
        all_custom = CUSTOM_COURSES.match(lecture.course) is not None
        slides = read_slides(lecture.slides)
        pictures = contact_sheets(lecture.pdf)
        material = _material(lecture, slides)
        spoken = [*lecture.transcripts, *lecture.recordings]
        found = self._claude.ask(FACTS_MODEL, FACTS_SYSTEM, material, FactList, pictures)
        goals = {goal.id: goal.text for goal in found.objectives}
        material += "\n\n<objectives>\n" + _lines(goals) + "\n</objectives>"
        facts = checked(found.facts, goals, slides.marked, spoken, slides.text)
        notes: dict[str, list[SearchNote]] = {}
        if not all_custom:
            self._search_for(facts, notes)

        check = self._claude.ask(
            REVIEW_MODEL,
            CHECK_SYSTEM,
            f"{material}\n\n{_fact_lines(facts, notes, slides.heavy, full=True)}",
            Check,
            pictures,
        )
        changed = checked(
            [*check.corrected, *check.missed], goals, slides.marked, spoken, slides.text, facts
        )
        facts |= changed
        again = {
            entry.id: facts[entry.id].model_copy(update={"queries": entry.queries[:2]})
            for entry in check.search_again
            if entry.id in facts and any(text.strip() for text in entry.queries)
        }
        if not all_custom:
            self._search_for({key: changed[key] for key in changed if key not in notes}, notes)
            self._search_for(again, notes)

        strengths = {key: strength(fact, slides.heavy) for key, fact in facts.items()}
        if not any(strengths.values()):
            raise ClaudeError("Claude found no stressed facts or objectives in this lecture.")
        picks = self._claude.ask(
            REVIEW_MODEL,
            WRITE_SYSTEM if all_custom else PICK_SYSTEM,
            f"{material}\n\n{_fact_lines(facts, notes, slides.heavy)}",
            Picks,
            pictures,
        )
        shown = {note.note_id: note for listed in notes.values() for note in listed}
        limits = Limits.for_hours(lecture.hours, all_custom=all_custom)
        deck = build(
            facts,
            strengths,
            picks.choices,
            {note_id: len(note.cards) for note_id, note in shown.items()},
            list(goals),
            limits,
        )
        return _shown_deck(deck, facts, goals, shown, limits, found.conflicts)

    def _search_for(self, facts: Mapping[str, Fact], notes: dict[str, list[SearchNote]]) -> None:
        """Add the notes closest to any wording of each fact to ``notes``, best first."""
        flat = [(key, text) for key, fact in facts.items() for text in fact.queries]
        if not flat:
            return
        with self._models.embedding_server():
            vectors = self._models.embed_queries([text for _, text in flat])
            found = self._search.nearest(vectors, self._models.embedding_name(), SHOWN_NOTES)
        best: dict[str, dict[int, tuple[float, SearchNote]]] = {}
        for (key, _), nearest in zip(flat, found, strict=True):
            for note, score in nearest:
                seen = best.setdefault(key, {})
                if note.note_id not in seen or score > seen[note.note_id][0]:
                    seen[note.note_id] = (score, note)
        for key, seen in best.items():
            ranked = sorted(seen.values(), key=lambda pair: -pair[0])[:SHOWN_NOTES]
            known = {note.note_id for note in notes.get(key, [])}
            notes.setdefault(key, []).extend(
                note for _, note in ranked if note.note_id not in known
            )

    # -- the lecture's files --------------------------------------------------

    def _revisions(
        self, lecture_id: int
    ) -> tuple[StudyRevision | None, list[StudyRevision | None]]:
        """The first hour's slides, and every hour's transcript."""

        def current(hour: int, kind: UploadKind) -> StudyRevision | None:
            revisions = self._ingestion.list_current_revisions(hour)
            return next((revision for revision in revisions if revision.kind is kind), None)

        hours = [hour.id for hour in self._catalog.lecture_group(lecture_id)]
        return (
            current(hours[0], UploadKind.SLIDES),
            [current(hour, UploadKind.TRANSCRIPTS) for hour in hours],
        )

    def _sources(self, lecture_id: int) -> str:
        slides, transcripts = self._revisions(lecture_id)
        return ",".join(str(item.id) if item else "-" for item in (slides, *transcripts))

    def _lecture(self, lecture_id: int) -> _Lecture:
        slides, transcripts = self._revisions(lecture_id)
        group = self._catalog.lecture_group(lecture_id)
        texts, recordings = [], []
        for transcript in transcripts:
            if slides is None or transcript is None:
                raise ClaudeError("The slides or transcript were removed. Upload them again.")
            cleaned = self._artifacts.resolve(transcript.id, ArtifactRole.CLEANED)
            texts.append(cleaned.path.read_text(encoding="utf-8"))
            raw = self._artifacts.resolve(transcript.id, ArtifactRole.RAW)
            if raw.text:
                recordings.append(raw.path.read_text(encoding="utf-8", errors="replace"))
        assert slides is not None
        original = self._artifacts.resolve(slides.id, ArtifactRole.ORIGINAL).path
        pdf = self._artifacts.resolve(slides.id, ArtifactRole.PDF).path
        return _Lecture(
            course=group[0].subject,
            topic=" / ".join(hour.topic for hour in group),
            hours=len(group),
            slides=original if original.suffix.casefold() == ".pptx" else pdf,
            pdf=pdf,
            transcripts=tuple(texts),
            recordings=tuple(recordings),
        )

    def _save(self, lecture_id: int, **values: str | None) -> None:
        with self._database.session() as session:
            row = session.get(LectureDeckModel, lecture_id)
            if row is None:
                row = LectureDeckModel(lecture_id=lecture_id)
                session.add(row)
            for name, value in values.items():
                setattr(row, name, value)


def _material(lecture: _Lecture, slides: Slides) -> str:
    heavy = ", ".join(sorted(slides.heavy)) or "none"
    excerpts = [cue for recording in lecture.recordings for cue in cue_snippets(recording)]
    return "\n\n".join(
        [
            f"Course: {lecture.course}. Lecture: {lecture.topic}.",
            f"Marks used too widely in these slides to mean much alone: {heavy}.",
            f"<slides>\n{slides.text}\n</slides>",
            *(f"<transcript>\n{text}\n</transcript>" for text in lecture.transcripts),
            # Cleaning a transcript can drop an aside such as "star this".
            "<recording_excerpts>\n" + "\n".join(excerpts) + "\n</recording_excerpts>",
        ]
    )


def _lines(goals: Mapping[str, str]) -> str:
    return "\n".join(f"{key}. {text}" for key, text in goals.items()) or "none"


def _fact_lines(
    facts: Mapping[str, Fact],
    notes: Mapping[str, Sequence[SearchNote]],
    heavy: Collection[str],
    *,
    full: bool = False,
) -> str:
    """The facts, strongest first, each with its notes. ``full`` adds every field, and the
    facts that earn no card, so that Claude can correct them."""
    graded = [(strength(fact, heavy), fact) for fact in facts.values()]
    graded.sort(key=lambda pair: -pair[0])
    parts = []
    for grade, fact in graded:
        if grade is Strength.NONE and not full:
            continue
        name = grade.name.lower().replace("_", " ")
        goal = fact.objective if fact.direct else None
        parts.append(
            f"Fact {fact.model_dump_json(exclude={'queries'})} ({name})"
            if full
            else f"Fact {fact.id} ({name}, objective {goal or 'none'}): {fact.fact}"
        )
        if grade is not Strength.NONE:
            parts += [
                f"- note {note.note_id} ({len(note.cards)} cards): {note.text}"
                for note in notes.get(fact.id, [])
            ]
    return "<facts>\n" + "\n".join(parts) + "\n</facts>"


def _shown_deck(
    deck: Deck,
    facts: Mapping[str, Fact],
    goals: Mapping[str, str],
    notes: Mapping[int, SearchNote],
    limits: Limits,
    conflicts: Sequence[str],
) -> DeckOut:
    def shown(item: Item, reason: str = "") -> CardOut:
        choice = item.choice
        image = ""
        if choice.note is None and choice.image_note in notes:
            image = f"Picture from AnKing note {choice.image_note}"
        elif choice.note is None and choice.image_slide:
            image = f"Figure from slide {choice.image_slide}"
        return CardOut(
            text=choice.front if choice.note is None else notes[choice.note].text,
            back=choice.back if choice.note is None else [],
            cards=item.cards,
            why=WHY[item.strength],
            facts=[facts[fact].fact for fact in item.facts],
            note_id=choice.note,
            image=image,
            clip=(choice.clip or "") if choice.note is None else "",
            reason=reason,
        )

    return DeckOut(
        anking_cards=sum(item.cards for item in deck.kept if not item.custom),
        custom_cards=sum(item.cards for item in deck.kept if item.custom),
        soft_limit=limits.soft,
        hard_limit=limits.hard,
        kept=[shown(item) for item in deck.kept],
        left=[shown(entry.item, entry.reason) for entry in deck.left],
        no_card=[facts[fact].fact for fact in deck.no_card],
        objectives_without_card=[goals[goal] for goal in deck.objectives_without_card],
        conflicts=list(conflicts),
    )
