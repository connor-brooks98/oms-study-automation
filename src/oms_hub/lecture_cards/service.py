"""Build a lecture's deck in the background and keep the result for its page."""

import hashlib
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
from oms_hub.boards.anki_sync import AnkiError, AnkiUnavailable, SafeAnkiConnect, wait_for_anki
from oms_hub.boards.card_search import CARDS_QUERY, CardCopyMissing, CardSearch, SearchNote
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.local_models import LocalModelError, LocalModels
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.domain import LectureKey
from oms_hub.ingestion.domain import StudyRevision, UploadKind
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.lecture_cards.anki_deck import (
    WRITTEN_COURSES,
    NewNote,
    Receipt,
    Target,
    add_deck,
    course_key,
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
from oms_hub.lecture_cards.models import LectureDeckModel
from oms_hub.lecture_cards.note_ids import add_to_list, list_file, nid_search
from oms_hub.lecture_cards.prompts import (
    CHECK_SYSTEM,
    FACTS_MODEL,
    FACTS_SYSTEM,
    OBJECTIVE_CARDS,
    OBJECTIVE_FACTS,
    PICK_SYSTEM,
    REVIEW_MODEL,
    WRITE_SYSTEM,
    WRITTEN_FACTS,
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
VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".mkv", ".webm"}
INTERRUPTED = "Building was interrupted. Try again."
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

    def media_path(self, lecture_id: int, file: str) -> Path | None:
        """A picture or GIF on this lecture's deck; any other name gives None."""
        state = self.state(lecture_id)
        if state is None or state.deck is None or file not in state.deck.files:
            return None
        path = self._media_folder(lecture_id) / file
        return path if path.is_file() else None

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

    def start_adding(self, lecture_id: int, version: str, deck_name: str, tag: str) -> None:
        """The owner approved this deck: put it into Anki.

        ``version``, ``deck_name`` and ``tag`` are what the page showed, so nothing newer slips in.
        """
        state = self.state(lecture_id)
        if state is None or state.deck is None or not state.deck.kept:
            raise DeckNotReady("Build the deck first.")
        if state.status == "building":
            raise DeckNotReady("The deck is still being worked on.")
        if state.deck.anki is not None and state.deck.anki.done:
            raise DeckNotReady("This deck is already in Anki.")
        if version != state.started_at:
            raise DeckNotReady("The deck changed. Reload the page and look at it again.")
        self._begin(lecture_id, lambda chosen: self._run_adding(chosen, deck_name, tag))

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
                started_at=to_utc_iso(self._clock()),
                **values,
            )
            self._submit(lambda: run(lecture_id))
        except BaseException:
            self._active.discard(lecture_id)
            raise

    def _run(self, lecture_id: int) -> None:
        try:
            lecture = self._lecture(lecture_id)
            deck = self._with_note_ids(lecture_id, self._build(lecture))
            deck = self._with_pictures(lecture_id, deck, lecture.pdf)
            deck = self._with_clips(lecture_id, deck)
            self._save(lecture_id, status="ready", error=None, deck=deck.model_dump_json())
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
        try:
            state = self.state(lecture_id)
            assert state is not None and state.deck is not None
            deck = state.deck
            if self._wait(self._anki) is None:
                raise AnkiUnavailable("Anki didn't open on this computer. Nothing was added.")
            where = self._target(lecture_id)
            if (where.deck, where.anking_tag) != (deck_name, tag):
                raise AnkiError(
                    "Anki has its own deck or tag for this lecture. Nothing was added. "
                    "Look at the names below and approve again."
                )
            receipt = deck.anki or Receipt(deck=where.deck, anking_tag=where.anking_tag)
            notes = [self._new_note(lecture_id, deck, card) for card in deck.customs]
            anking = [card.note_id for card in deck.notes if card.note_id is not None]
            add_deck(self._anki, where, notes, anking, receipt)
            if not receipt.done:
                error = "Not everything was added. See what is missing below, then try again."
        except (AnkiError, AnkiUnavailable) as problem:
            error = str(problem)[:300]
        except Exception:
            logger.exception("Adding the deck for lecture %s to Anki failed", lecture_id)
            error = "The deck could not be added to Anki. Try again."
        try:
            if receipt is not None and (receipt.added or receipt.tagged or receipt.failed):
                receipt.synced = self._sync()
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

    def _new_note(self, lecture_id: int, deck: DeckOut, card: CardOut) -> NewNote:
        folder = self._media_folder(lecture_id)
        clip = deck.clip(card.clip) if card.clip else None
        own_picture = card.picture if card.picture and not card.picture_in_anki else ""
        return NewNote(
            text=card.text_html,
            back="<br>".join(card.back_html),
            cards=card.cards,
            files=tuple(folder / name for name in (own_picture, clip.file if clip else "") if name),
            in_anki=(card.picture_in_anki,) if card.picture_in_anki else (),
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
                    anki_open = self._wait(self._anki) is not None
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

    def _drop_old_media(self, lecture_id: int, deck: DeckOut) -> None:
        for old in self._media_folder(lecture_id).glob("*"):
            if old.name not in deck.files:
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

    def _build(self, lecture: _Lecture) -> DeckOut:
        all_custom = CUSTOM_COURSES.match(lecture.course) is not None
        objectives_first = not all_custom and bool(OBJECTIVE_LECTURERS.search(lecture.lecturers))
        broad = all_custom or objectives_first
        rules = WRITTEN_FACTS if all_custom else OBJECTIVE_FACTS if objectives_first else ""
        pick_system = WRITE_SYSTEM if all_custom else PICK_SYSTEM
        if objectives_first:
            pick_system += OBJECTIVE_CARDS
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
            f"{material}\n\n{_fact_lines(facts, notes, slides.heavy, broad=broad)}",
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
