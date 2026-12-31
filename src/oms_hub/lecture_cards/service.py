"""Build a lecture's deck in the background and keep the result for its page."""

import hashlib
import html
import logging
import re
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from io import BytesIO
from pathlib import Path

from PIL import Image
from pydantic import BaseModel
from sqlalchemy import delete

from oms_hub.artifacts import ArtifactError, ArtifactRole, ArtifactService
from oms_hub.boards.anki_sync import (
    AnkiError,
    AnkiUnavailable,
    SafeAnkiConnect,
    wait_for_anki,
    wait_for_anki_worker,
)
from oms_hub.boards.card_search import CARDS_QUERY, CardCopyMissing, CardSearch, SearchNote
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.local_models import LocalModelError, LocalModels
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.domain import LectureKey
from oms_hub.ingestion.domain import StudyRevision, UploadKind
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.lecture_cards.anki_deck import (
    NOTE_TYPE,
    WRITTEN_COURSES,
    NewNote,
    Receipt,
    Target,
    add_deck,
    course_key,
    image_names,
    image_tag,
    media_file,
    note_picture,
    tag_in_use,
    target,
)
from oms_hub.lecture_cards.claude_cli import Claude, ClaudeError
from oms_hub.lecture_cards.clips import Clip, ClipError, make_clips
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
from oms_hub.lecture_cards.feedback import past_choices
from oms_hub.lecture_cards.models import (
    LectureCardDraftModel,
    LectureCardFeedbackModel,
    LectureCardReviewModel,
    LectureDeckModel,
)
from oms_hub.lecture_cards.note_ids import add_to_list, list_file, nid_search
from oms_hub.lecture_cards.prompts import (
    CHECK_SYSTEM,
    FACTS_MODEL,
    FACTS_SYSTEM,
    OBJECTIVE_CARDS,
    OBJECTIVE_FACTS,
    PAST_CHOICES,
    PICK_SYSTEM,
    REVIEW_MODEL,
    WRITE_SYSTEM,
    WRITTEN_FACTS,
)
from oms_hub.lecture_cards.review import (
    ChoiceProblem,
    CustomNote,
    Decision,
    Draft,
    Proposed,
    check,
    clean,
    decide,
)
from oms_hub.lecture_cards.source import (
    Slides,
    contact_sheets,
    cue_snippets,
    read_slides,
    slide_picture,
)
from oms_hub.lecture_groups import lecture_key
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import lecture_folder

logger = logging.getLogger(__name__)

# Professors also teach what AnKing files under Step 2, so lectures search their own copy.
LECTURE_COPY_NAME = "anking-lecture-search.db"
LECTURE_CARDS_QUERY = f"{CARDS_QUERY} OR tag:#AK_Step2_v12::*"
SHOWN_NOTES = 12
UPLOADS = {"GIF": ".gif", "JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".mkv", ".webm"}
INTERRUPTED = "Building was interrupted. Try again."
DID_NOT_OPEN = (
    "Anki didn't open on this computer. Nothing was added, and your choices are saved. Try again."
)
STOPPED_ANSWERING = (
    "Anki stopped answering. Some cards may not have been added, and your choices are saved. "
    "Try again: it adds only what is missing."
)
# AnKing has nothing for these courses, so their decks are written from scratch.
CUSTOM_COURSES = WRITTEN_COURSES
# Professors whose exam questions come straight from their objectives, according to the owner.
OBJECTIVE_LECTURERS = re.compile(r"\bZeller\b", re.IGNORECASE)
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
    image_note: int | None = None
    image_slide: int | None = None
    # The picture's file in the lecture's media folder, and its name if Anki has it already.
    picture: str = ""
    picture_in_anki: str = ""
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
    # What became of each clip the cards ask for, once a prelab video has been looked at.
    clips: list[Clip] = []
    clips_error: str = ""
    # Every AnKing note the search found, before Claude chose, and the list they were added to.
    note_ids: list[int] = []
    note_ids_file: str = ""
    note_ids_error: str = ""
    # What was put into Anki after the owner approved the deck.
    anki: Receipt | None = None

    @property
    def nid_search(self) -> str:
        return nid_search(self.note_ids)

    @property
    def files(self) -> set[str]:
        """The names of the pictures and GIFs that belong to this deck."""
        return {
            *(clip.file for clip in self.clips if clip.file),
            *(card.picture for card in self.kept if card.picture),
        }

    @property
    def clips_wanted(self) -> list[str]:
        return list(dict.fromkeys(card.clip for card in self.kept if card.clip))

    def clip(self, wanted: str) -> Clip | None:
        return next((clip for clip in self.clips if clip.clip == wanted), None)

    @property
    def notes(self) -> list[CardOut]:
        return [card for card in self.kept if card.note_id is not None]

    @property
    def customs(self) -> list[CardOut]:
        return [card for card in self.kept if card.note_id is None]

    def proposed(self) -> list[Proposed]:
        """The cards for the owner to go through. AnKing's text here has no clozes."""
        return [
            Proposed(
                key=f"custom:{index}" if card.note_id is None else f"nid:{card.note_id}",
                text=card.text_html,
                extra=self._back(card),
                cards=card.cards,
                fact="; ".join(card.facts),
                note_id=card.note_id,
            )
            for index, card in enumerate(self.kept)
        ]

    def _back(self, card: CardOut) -> str:
        clip = self.clip(card.clip) if card.clip else None
        names = (card.picture_in_anki or card.picture, clip.file if clip else "")
        pictures = [image_tag(name) for name in names if name]
        return "<br><br>".join(filter(None, ["<br>".join(card.back_html), *pictures]))


class AnkingNote(BaseModel):
    """A note's fields as Anki has them. The page reads them where no script can run."""

    text: str
    extra: str
    note_type: str


class AnkingCards(BaseModel):
    """What the page needs from Anki to show cards as Anki does."""

    notes: dict[str, AnkingNote]
    # Each note type's CSS, and the note type that custom cards get.
    styles: dict[str, str]
    custom_type: str
    # Where the deck goes; ``None`` if Anki has more than one such deck or tag.
    where: Target | None


@dataclass(frozen=True)
class DeckState:
    status: str
    error: str | None
    started_at: str
    outdated: bool
    deck: DeckOut | None


@dataclass(frozen=True)
class DeckOverview:
    line: str
    button: str


@dataclass(frozen=True)
class _Lecture:
    course: str
    topic: str
    lecturers: str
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
        anki: SafeAnkiConnect,
        wait: Callable[[SafeAnkiConnect], int | None] = wait_for_anki,
        wait_job: Callable[[SafeAnkiConnect], int | None] = wait_for_anki_worker,
    ) -> None:
        self._database = database
        self._settings = settings
        self._artifacts = ArtifactService(database, settings)
        self._ingestion = IngestionRepository(database)
        self._catalog = CatalogRepository(database)
        self._search = search
        self._models = models
        self._claude = claude
        self._clock = clock
        self._submit = submit
        self._anki = anki
        self._wait = wait
        self._wait_job = wait_job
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

    def overview(self, lecture_id: int) -> DeckOverview:
        """The deck in a line, with the button to its page, for the lecture's own page."""
        state = self.state(lecture_id)
        if state is not None and state.status == "building":
            return DeckOverview("Study Hub is working on this deck.", "Open Anki deck")
        if state is None or state.deck is None:
            problem = self.problem(lecture_id)
            if problem:
                return DeckOverview(f"No deck yet. {problem}", "Open Anki deck")
            return DeckOverview("No deck yet. Study Hub can build one now.", "Build Anki deck")
        receipt = state.deck.anki
        if receipt is not None and receipt.done:
            notes = len(receipt.added) + receipt.tagged
            return DeckOverview(f"{notes} notes are in Anki.", "Open Anki deck")
        if receipt is not None:
            return DeckOverview("Only part of this deck is in Anki.", "Finish Anki deck")
        cards = state.deck.anking_cards + state.deck.custom_cards
        return DeckOverview(f"{cards} cards are ready for you to go through.", "Review Anki cards")

    def problem(self, lecture_id: int, *, without_video: bool = False) -> str | None:
        """Why this lecture's deck cannot be built yet, or None when it can.

        ``without_video`` is the owner saying that an EPC or OPP lecture has no prelab video.
        """
        slides, transcripts = self._revisions(lecture_id)
        if slides is None:
            return "Upload the slides first."
        if any(transcript is None for transcript in transcripts):
            return "Upload the transcript first."
        course = self._catalog.lecture_group(lecture_id)[0].subject
        if CUSTOM_COURSES.match(course):
            if not without_video and not self.videos(lecture_id):
                return f"Save the prelab video in {self.video_folder(lecture_id)} first."
        elif self._search.refreshed_at() is None:
            return "The searchable copy of your AnKing cards has not been built yet."
        return None

    def cards_stale(self, lecture_id: int) -> bool:
        """Whether a deck built now would use an AnKing copy that missed its nightly refresh."""
        course = self._catalog.lecture_group(lecture_id)[0].subject
        return not CUSTOM_COURSES.match(course) and self._search.is_stale(self._clock())

    def video_folder(self, lecture_id: int) -> Path:
        """The lecture's own iCloud folder, where its prelab video is saved."""
        keys = [lecture_key(hour) for hour in self._catalog.lecture_group(lecture_id)]
        return lecture_folder(self._settings, keys[0], keys)

    def videos(self, lecture_id: int) -> list[Path]:
        try:
            return sorted(
                path
                for path in self.video_folder(lecture_id).iterdir()
                if path.suffix.casefold() in VIDEO_SUFFIXES and not path.name.startswith(".")
            )
        except OSError:
            return []

    def media(self, lecture_id: int, file: str) -> bytes | None:
        """A picture or GIF on one of this lecture's cards, from the Hub or else from Anki."""
        state = self.state(lecture_id)
        if state is None or state.deck is None:
            return None
        copies = {card.picture_in_anki: card.picture for card in state.deck.kept}
        path = self._own_file(lecture_id, copies.get(file) or file)
        if path is not None:
            return path.read_bytes()
        try:
            return media_file(self._anki, file)
        except (AnkiError, AnkiUnavailable):
            return None

    def _own_file(self, lecture_id: int, name: str) -> Path | None:
        path = self._media_folder(lecture_id) / name
        return path if path.name == name and path.is_file() else None

    def add_picture(self, lecture_id: int, data: bytes) -> str:
        """Keep a picture that the owner put on a card, and return its file name."""
        self._open_deck(lecture_id)
        try:
            with Image.open(BytesIO(data)) as image:
                suffix = UPLOADS.get(image.format or "")
                image.verify()
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
            raise ChoiceProblem("That file isn't a picture.") from error
        if suffix is None:
            raise ChoiceProblem("Use a PNG, JPEG, GIF or WebP picture.")
        name = f"{self._media_name(lecture_id)}_{_short_hash(data)}{suffix}"
        folder = self._media_folder(lecture_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
        return name

    # -- the owner's choices --------------------------------------------------

    def draft(self, lecture_id: int) -> Draft:
        with self._database.session() as session:
            row = session.get(LectureCardDraftModel, lecture_id)
            return Draft.model_validate_json(row.draft) if row else Draft()

    def save_draft(self, lecture_id: int, version: str, draft: Draft) -> None:
        """Keep the choices made so far on the deck that the page showed."""
        state = self._open_deck(lecture_id, version)
        assert state.deck is not None
        draft = draft.cleaned()
        self._check_added(state.deck, decide(state.deck.proposed(), draft))
        with self._database.session() as session:
            session.merge(
                LectureCardDraftModel(
                    lecture_id=lecture_id,
                    saved_at=to_utc_iso(self._clock()),
                    draft=draft.model_dump_json(exclude_defaults=True),
                )
            )

    def in_anki(self, lecture_id: int, deck: DeckOut) -> set[str]:
        """The keys of the cards that an earlier try already added, so can't change any more."""
        if deck.anki is None:
            return set()
        decision = decide(deck.proposed(), self.draft(lecture_id))
        keys = {key for key, note in decision.customs.items() if note.text in deck.anki.added}
        if deck.anki.tagged:
            keys |= {f"nid:{note_id}" for note_id in decision.anking}
        return keys

    def anking_cards(self, lecture_id: int) -> AnkingCards:
        """What Anki has for the deck's AnKing notes, and how it draws cards. Opens Anki."""
        state = self.state(lecture_id)
        if state is None or state.deck is None:
            raise DeckNotReady("Build the deck first.")
        if self._wait(self._anki) is None:
            raise AnkiUnavailable("Anki didn't open on this computer.")
        notes = self._anking_fields(
            [card.note_id for card in state.deck.notes if card.note_id is not None]
        )
        styles = {}
        for name in {NOTE_TYPE, *(note.note_type for note in notes.values())}:
            try:
                styles[name] = str(self._anki.invoke("modelStyling", modelName=name)["css"])
            except AnkiError:
                logger.info("Anki has no style for one of the note types")
        try:
            where = self._target(lecture_id)
        except AnkiError:
            where = None  # adding the deck says what is wrong
        return AnkingCards(
            notes={f"nid:{note_id}": note for note_id, note in notes.items()},
            styles=styles,
            custom_type=NOTE_TYPE,
            where=where,
        )

    def keep_anki_open(self) -> bool:
        """The owner is working on a deck. The request itself keeps an idle Anki from closing."""
        return self._wait(self._anki) is not None

    def _anking_fields(self, note_ids: Sequence[int]) -> dict[int, AnkingNote]:
        """The notes that Anki still has and that have a front to cloze."""
        found = self._anki.invoke("notesInfo", notes=list(note_ids)) if note_ids else []
        return {
            int(note["noteId"]): AnkingNote(
                text=str(note["fields"]["Text"]["value"]),
                extra=str(note["fields"].get("Extra", {}).get("value", "")),
                note_type=str(note.get("modelName", "")),
            )
            for note in found
            if note and "Text" in note["fields"]
        }

    def _open_deck(self, lecture_id: int, version: str | None = None) -> DeckState:
        """The deck, if the owner can still choose from it."""
        state = self.state(lecture_id)
        if state is None or state.deck is None or not state.deck.kept:
            raise DeckNotReady("Build the deck first.")
        if state.status == "building":
            raise DeckNotReady("The deck is still being worked on.")
        if state.deck.anki is not None and state.deck.anki.done:
            raise DeckNotReady("This deck is already in Anki.")
        if version is not None and version != state.started_at:
            raise DeckNotReady("The deck changed. Reload the page and look at it again.")
        return state

    @staticmethod
    def _check_added(deck: DeckOut, decision: Decision) -> None:
        """The Hub can't take back a note, so one that is in Anki stays in the deck as it is."""
        if deck.anki is None:
            return
        texts = {note.text for note in decision.customs.values()}
        if not deck.anki.added.keys() <= texts:
            raise ChoiceProblem("A card that is already in Anki can't be changed here.")

    def _keep_review(
        self, lecture_id: int, deck: DeckOut, version: str, draft: Draft, *, anki_open: bool
    ) -> None:
        """Save what the owner changed, for the next deck to learn from.

        Without Anki the AnKing notes are saved as the plain text that the Hub has, because a new
        deck drops the draft. The next try that finds Anki open replaces them.
        """
        proposed = deck.proposed()
        touched = [card.note_id for card in proposed if card.note_id and card.key in draft.cards]
        fields = self._anking_fields(touched) if anki_open else {}
        decision = decide(
            [
                replace(card, text=clean(note.text), extra=clean(note.extra))
                if card.note_id and (note := fields.get(card.note_id))
                else card
                for card in proposed
            ],
            draft,
        )
        now = to_utc_iso(self._clock())
        with self._database.session() as session:
            session.execute(
                delete(LectureCardFeedbackModel).where(
                    LectureCardFeedbackModel.lecture_id == lecture_id,
                    LectureCardFeedbackModel.deck_version == version,
                )
            )
            session.merge(
                LectureCardReviewModel(
                    lecture_id=lecture_id,
                    deck_version=version,
                    decided_at=now,
                    anking_shown=decision.anking_shown,
                    anking_kept=decision.anking_kept,
                    custom_shown=decision.custom_shown,
                    custom_kept=decision.custom_kept,
                )
            )
            session.add_all(
                LectureCardFeedbackModel(
                    lecture_id=lecture_id, deck_version=version, decided_at=now, **asdict(row)
                )
                for row in decision.feedback
            )

    def anki_target(self, lecture_id: int) -> Target:
        """Where the deck would go, as far as Anki can say now."""
        try:
            return self._target(lecture_id)
        except AnkiUnavailable:
            return target(self._hours(lecture_id))

    def _target(self, lecture_id: int) -> Target:
        decks, tags = self._anki.invoke("deckNames"), self._anki.invoke("getTags")
        return target(self._hours(lecture_id), decks, tags, lambda tag: tag_in_use(self._anki, tag))

    def _hours(self, lecture_id: int) -> list[LectureKey]:
        return [lecture_key(hour) for hour in self._catalog.lecture_group(lecture_id)]

    # -- building -----------------------------------------------------------

    def start(self, lecture_id: int, *, without_video: bool = False) -> None:
        problem = self.problem(lecture_id, without_video=without_video)
        if problem:
            raise DeckNotReady(problem)
        self._begin(lecture_id, self._run, sources=self._sources(lecture_id))

    def start_clips(self, lecture_id: int) -> None:
        """Cut the GIFs for a deck that was built before its prelab video arrived."""
        state = self.state(lecture_id)
        if state is None or state.deck is None or not state.deck.clips_wanted:
            raise DeckNotReady("No card in this deck asks for a GIF.")
        if state.deck.anki is not None:
            raise DeckNotReady("This deck is already in Anki.")
        if not self.videos(lecture_id):
            raise DeckNotReady("Save the prelab video in the lecture's folder first.")
        self._begin(lecture_id, self._run_clips)

    def start_adding(
        self,
        lecture_id: int,
        version: str,
        deck_name: str,
        tag: str,
        draft: Draft | None = None,
    ) -> None:
        """The owner approved this deck, with these choices: put it into Anki.

        ``version``, ``deck_name`` and ``tag`` are what the page showed, so nothing newer slips in.
        """
        state = self._open_deck(lecture_id, version)
        assert state.deck is not None
        if draft is not None:
            self.save_draft(lecture_id, version, draft)
        draft = self.draft(lecture_id)
        check(decide(state.deck.proposed(), draft))
        # The version stays, so another try after a problem is still about this same deck.
        self._begin(
            lecture_id,
            lambda chosen: self._run_adding(chosen, deck_name, tag),
            started_at=state.started_at,
        )

    def _begin(self, lecture_id: int, run: Callable[[int], None], **values: str) -> None:
        with self._lock:
            if lecture_id in self._active:
                return
            self._active.add(lecture_id)
        try:
            self._save(
                lecture_id,
                status="building",
                error=None,
                **{"started_at": to_utc_iso(self._clock()), **values},
            )
            self._submit(lambda: run(lecture_id))
        except BaseException:
            self._active.discard(lecture_id)
            raise

    def _run(self, lecture_id: int) -> None:
        try:
            lecture = self._lecture(lecture_id)
            deck = self._with_note_ids(
                lecture_id, self._build(lecture, past_choices(self._database, lecture_id))
            )
            deck = self._with_pictures(lecture_id, deck, lecture.pdf)
            deck = self._with_clips(lecture_id, deck)
            self._save(lecture_id, status="ready", error=None, deck=deck.model_dump_json())
            self._drop_draft(lecture_id)
            self._drop_old_media(lecture_id, deck)
        except (ClaudeError, LocalModelError, CardCopyMissing, ArtifactError) as error:
            self._save(lecture_id, status="failed", error=str(error)[:300])
        except Exception:
            logger.exception("Building the deck for lecture %s failed", lecture_id)
            self._save(lecture_id, status="failed", error="The deck could not be built. Try again.")
        finally:
            self._active.discard(lecture_id)

    def _run_clips(self, lecture_id: int) -> None:
        try:
            state = self.state(lecture_id)
            assert state is not None and state.deck is not None
            deck = self._with_clips(lecture_id, state.deck)
            self._save(lecture_id, status="ready", error=None, deck=deck.model_dump_json())
            self._drop_old_media(lecture_id, deck)
        except Exception:
            logger.exception("Cutting the GIFs for lecture %s failed", lecture_id)
            self._save(lecture_id, status="failed", error="The GIFs could not be made. Try again.")
        finally:
            self._active.discard(lecture_id)

    def _run_adding(self, lecture_id: int, deck_name: str, tag: str) -> None:
        error: str | None = None
        receipt = None
        anki_open = False
        try:
            state = self.state(lecture_id)
            assert state is not None and state.deck is not None
            deck = state.deck
            draft = self.draft(lecture_id)
            # First as plain text, so that the review is kept whatever Anki does next.
            self._keep_review(lecture_id, deck, state.started_at, draft, anki_open=False)
            if self._wait_job(self._anki) is None:
                raise AnkiUnavailable("Anki did not open")
            anki_open = True
            self._keep_review(lecture_id, deck, state.started_at, draft, anki_open=True)
            where = self._target(lecture_id)
            if (where.deck, where.anking_tag) != (deck_name, tag):
                raise AnkiError(
                    "Anki has its own deck or tag for this lecture. Nothing was added. "
                    "Look at the names below and approve again."
                )
            receipt = deck.anki or Receipt(deck=where.deck, anking_tag=where.anking_tag)
            decision = decide(deck.proposed(), draft)
            customs = list(decision.customs.values())
            backs = self._anking_fields(
                [note.copy_of for note in customs if note.extra is None and note.copy_of]
            )
            notes = [self._new_note(lecture_id, note, backs) for note in customs]
            add_deck(self._anki, where, notes, decision.anking, receipt)
            if not receipt.done:
                error = "Not everything was added. See what is missing below, then try again."
        except AnkiUnavailable:
            logger.warning("Anki was not there for lecture %s", lecture_id, exc_info=True)
            error = STOPPED_ANSWERING if anki_open else DID_NOT_OPEN
            anki_open = False
        except AnkiError as problem:
            error = str(problem)[:300]
        except Exception:
            logger.exception("Adding the deck for lecture %s to Anki failed", lecture_id)
            error = "The deck could not be added to Anki. Try again."
        try:
            if receipt is not None and (receipt.added or receipt.tagged or receipt.failed):
                receipt.synced = anki_open and self._sync()
                deck = deck.model_copy(update={"anki": receipt})
                self._save(lecture_id, deck=deck.model_dump_json())
            self._save(lecture_id, status="failed" if error else "ready", error=error)
        finally:
            self._active.discard(lecture_id)

    def _sync(self) -> bool:
        """Start an AnkiWeb sync, so the owner's other computer gets the cards."""
        try:
            self._anki.invoke("sync")
        except (AnkiError, AnkiUnavailable):
            logger.warning("Anki did not start an AnkiWeb sync", exc_info=True)
            return False
        return True

    def _new_note(
        self, lecture_id: int, note: CustomNote, backs: Mapping[int, AnkingNote]
    ) -> NewNote:
        back = note.extra
        if back is None:
            assert note.copy_of is not None
            if note.copy_of not in backs:
                raise AnkiError(
                    f"AnKing note {note.copy_of}, which you edited, is no longer in Anki. "
                    "Nothing was added. Unselect that card, then try again."
                )
            back = backs[note.copy_of].extra
        names = dict.fromkeys(image_names(note.text) + image_names(back))
        files = [self._own_file(lecture_id, name) for name in names]
        return NewNote(
            text=note.text,
            back=back,
            cards=note.cards,
            files=tuple(file for file in files if file is not None),
        )

    def _with_note_ids(self, lecture_id: int, deck: DeckOut) -> DeckOut:
        """The deck, after its notes went into the owner's list. A problem there costs nothing."""
        folder = self._settings.note_id_folder
        if folder is None or not deck.note_ids:
            return deck
        hours = self._catalog.lecture_group(lecture_id)
        names = [hours[0].subject, course_key(hours[0].subject)]
        path = list_file(folder, names, hours[0].exam_number)
        try:
            if not folder.is_dir():
                raise FileNotFoundError(folder)
            add_to_list(path, [hour.lecture_number for hour in hours], deck.note_ids)
        except (OSError, UnicodeError):
            logger.warning("The note IDs could not be saved in %s", path, exc_info=True)
            return deck.model_copy(update={"note_ids_error": f"Not saved in {path}."})
        return deck.model_copy(update={"note_ids_file": str(path)})

    def _with_pictures(self, lecture_id: int, deck: DeckOut, pdf: Path) -> DeckOut:
        """The deck with the picture that each custom card asks for, where there is one."""
        folder = self._media_folder(lecture_id)
        anki_open: bool | None = None
        kept = []
        for card in deck.kept:
            found: tuple[str, bytes] | None = None
            changes: dict[str, str] = {}
            if card.image_note is not None:
                if anki_open is None:
                    anki_open = self._wait_job(self._anki) is not None
                try:
                    found = note_picture(self._anki, card.image_note) if anki_open else None
                except (AnkiError, AnkiUnavailable):
                    logger.warning("No picture from note %s", card.image_note, exc_info=True)
                if found:
                    suffix = Path(found[0]).suffix.casefold()
                    changes = {
                        "image": f"Picture from AnKing note {card.image_note}",
                        "picture": f"anking_{_short_hash(found[1])}{suffix}",
                        "picture_in_anki": found[0],
                    }
                elif card.image_slide is None:
                    changes = {"image": f"No picture found in AnKing note {card.image_note}"}
            if found is None and card.image_slide is not None:
                data = slide_picture(pdf, card.image_slide)
                if data:
                    name = f"{self._media_name(lecture_id)}_s{card.image_slide:02d}"
                    changes = {
                        "image": f"Slide {card.image_slide}",
                        "picture": f"{name}_{_short_hash(data)}.jpg",
                    }
                    found = ("", data)
            if found:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / changes["picture"]).write_bytes(found[1])
            kept.append(card.model_copy(update=changes))
        return deck.model_copy(update={"kept": kept})

    def _drop_draft(self, lecture_id: int) -> None:
        with self._database.session() as session:
            row = session.get(LectureCardDraftModel, lecture_id)
            if row is not None:
                session.delete(row)

    def _drop_old_media(self, lecture_id: int, deck: DeckOut) -> None:
        used = set(deck.files)
        for choice in self.draft(lecture_id).cards.values():
            used.update(image_names(f"{choice.text or ''}{choice.extra or ''}"))
        for old in self._media_folder(lecture_id).glob("*"):
            if old.name not in used:
                old.unlink()

    def _media_name(self, lecture_id: int) -> str:
        lecture = self._catalog.lecture_group(lecture_id)[0]
        course = "_".join(re.findall(r"[a-z0-9]+", lecture.subject.casefold()))
        return f"lmu_{course}_exam{lecture.exam_number}_lec{lecture.lecture_number:02d}"

    def _with_clips(self, lecture_id: int, deck: DeckOut) -> DeckOut:
        """The deck with its GIFs. A video that cannot be used never costs the deck itself."""
        videos = self.videos(lecture_id)
        if not deck.clips_wanted or not videos:
            return deck
        name = self._media_name(lecture_id)
        folder = self._media_folder(lecture_id)
        found: dict[str, Clip] = {}
        problem = ""
        for video in videos:
            left = [text for text in deck.clips_wanted if text not in found or not found[text].file]
            try:
                made = make_clips(video, left, self._claude, folder, name)
            except (ClaudeError, ClipError) as error:
                problem = f"{video.name}: {error}"
                continue
            found |= {clip.clip: clip for clip in made}
        if not found:
            return deck.model_copy(update={"clips_error": problem})
        return deck.model_copy(update={"clips": list(found.values()), "clips_error": problem})

    def _media_folder(self, lecture_id: int) -> Path:
        return self._settings.data_dir / "lecture-clips" / str(lecture_id)

    def _build(self, lecture: _Lecture, past: str = "") -> DeckOut:
        all_custom = CUSTOM_COURSES.match(lecture.course) is not None
        objectives_first = not all_custom and bool(OBJECTIVE_LECTURERS.search(lecture.lecturers))
        broad = all_custom or objectives_first
        rules = WRITTEN_FACTS if all_custom else OBJECTIVE_FACTS if objectives_first else ""
        pick_system = WRITE_SYSTEM if all_custom else PICK_SYSTEM
        if objectives_first:
            pick_system += OBJECTIVE_CARDS
        if past:
            pick_system += PAST_CHOICES
        slides = read_slides(lecture.slides)
        pictures = contact_sheets(lecture.pdf)
        material = _material(lecture, slides)
        spoken = [*lecture.transcripts, *lecture.recordings]
        found = self._claude.ask(FACTS_MODEL, FACTS_SYSTEM + rules, material, FactList, pictures)
        goals = {goal.id: goal.text for goal in found.objectives}
        material += "\n\n<objectives>\n" + _lines(goals) + "\n</objectives>"
        facts = checked(found.facts, goals, slides.marked, spoken, slides.text)
        notes: dict[str, list[SearchNote]] = {}
        if not all_custom:
            self._search_for(facts, notes)

        listed = _fact_lines(facts, notes, slides.heavy, full=True, broad=broad)
        check = self._claude.ask(
            REVIEW_MODEL,
            CHECK_SYSTEM + rules,
            f"{material}\n\n{listed}",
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

        strengths = {key: strength(fact, slides.heavy, broad=broad) for key, fact in facts.items()}
        if not any(strengths.values()):
            raise ClaudeError("Claude found no stressed facts or objectives in this lecture.")
        picks = self._claude.ask(
            REVIEW_MODEL,
            pick_system,
            "\n\n".join(
                filter(
                    None, [material, past, _fact_lines(facts, notes, slides.heavy, broad=broad)]
                )
            ),
            Picks,
            pictures,
        )
        shown = {note.note_id: note for listed in notes.values() for note in listed}
        limits = Limits.for_hours(
            lecture.hours, all_custom=all_custom, objectives_first=objectives_first
        )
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
            lecturers=", ".join(hour.lecturer for hour in group),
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
    broad: bool = False,
) -> str:
    """The facts, strongest first, each with its notes. ``full`` adds every field, and the
    facts that earn no card, so that Claude can correct them."""
    graded = [(strength(fact, heavy, broad=broad), fact) for fact in facts.values()]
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
        custom = choice.note is None
        return CardOut(
            text=choice.front if choice.note is None else notes[choice.note].text,
            back=choice.back if choice.note is None else [],
            cards=item.cards,
            why=WHY[item.strength],
            facts=[facts[fact].fact for fact in item.facts],
            note_id=choice.note,
            image_note=choice.image_note if custom and choice.image_note in notes else None,
            image_slide=choice.image_slide if custom else None,
            clip=(choice.clip or "") if custom else "",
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
        note_ids=list(notes),
    )


def _short_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8]
