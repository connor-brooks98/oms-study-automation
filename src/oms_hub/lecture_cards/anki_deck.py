"""Put a deck that the owner approved into Anki.

Custom cards become new notes in the lecture's own deck. AnKing notes only get a tag: the
owner's lecture scheduler add-on moves and unsuspends the cards of one tag. The class's
``LMU_OMS_II`` lecture tags already hold last year's larger picks, so this deck's notes get
``Picks`` below the lecture's tag, where the scheduler finds just them. Nothing is ever
overwritten, deleted or published to AnkiHub.
"""

import base64
import html
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from pydantic import BaseModel

from oms_hub.boards.anki_sync import ALLOWED_ACTIONS, AnkiError, SafeAnkiConnect
from oms_hub.domain import LectureKey
from oms_hub.naming import combined_topic

DECK_ROOT = "LMU_OMS_II"
NOTE_TYPE = "AnKingOverhaul (OMS_II_Extra/JCBrooks) (OMS II Fall 2026 / jcbrooks)"
ANKING_TAG_ROOT = "AnkiHub_Optional::LMU_OMS_II"
PICKS = "Picks"
CUSTOM_TAG_ROOT = "AnkiHub_Subdeck::LMU_OMS_II"
# EPC and OPP customs carry the name of the owner's AnkiHub deck instead, as in the fall.
WRITTEN_TAG_ROOT = "AnkiHub_Subdeck::OMS_II_Fall_2026"
WRITTEN_COURSES = re.compile(r"(?:EPC|OPP)\b", re.I)
# The tracker's course names, as the owner's decks and tags spell them.
COURSES = {
    "behavioral": "BehMed",
    "endo": "Endocrine",
    "epc": "EPC_IV",
    "gastro": "GI",
    "integ": "Integumentary",
    "opp": "OPP_IV",
    "resp": "Respiratory",
}
# Custom cards carry one short tag per class, such as C_heme. A class that is not here keeps
# its own name.
CLASS_TAGS = {
    "behmed": "C_BehMed",
    "cardio": "C_cardio",
    "clin_neuro": "C_neuro",
    "clinneuro": "C_neuro",
    "endocrine": "C_endo",
    "epc": "C_EPC",
    "gi": "C_GI",
    "heme": "C_heme",
    "heme_lymph": "C_heme",
    "hemelymph": "C_heme",
    "integumentary": "C_integ",
    "msk": "C_MSK",
    "neuro": "C_neuro",
    "opp": "C_OPP",
    "renal": "C_renal",
    "repro": "C_repro",
    "respiratory": "C_resp",
}
PICTURE_TYPES = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
_IMAGE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))""", re.I)


class DeckAnkiConnect(SafeAnkiConnect):
    """Also adds decks, notes, tags and media. It has no way to change or delete a note."""

    allowed = ALLOWED_ACTIONS | {
        "addNote",
        "addTags",
        "createDeck",
        "deckNames",
        "getTags",
        "modelFieldNames",
        "modelNames",
        "modelStyling",
        "retrieveMediaFile",
        "storeMediaFile",
    }


@dataclass(frozen=True)
class Target:
    """Where a lecture's deck goes. Shown to the owner before the approval."""

    deck: str
    custom_tags: tuple[str, str]
    anking_tag: str


@dataclass(frozen=True)
class NewNote:
    text: str
    back: str
    cards: int
    # The pictures and GIFs on the card that Anki doesn't have yet.
    files: tuple[Path, ...] = ()


class Receipt(BaseModel):
    """What was put into Anki, also when it stopped half way."""

    deck: str
    anking_tag: str
    added: dict[str, int] = {}
    tagged: int = 0
    failed: list[str] = []
    synced: bool = False
    done: bool = False


def course_key(subject: str) -> str:
    name = _segment(subject)
    if WRITTEN_COURSES.match(subject) and " " in subject.strip():
        return name.upper()
    return COURSES.get(name.casefold(), name)


def class_tag(course: str) -> str:
    """One tag per class. EPC and OPP keep theirs from one semester to the next."""
    name = re.sub(r"_[IVX]+$", "", course)
    return CLASS_TAGS.get(name.casefold(), f"C_{name}")


def target(
    hours: Sequence[LectureKey],
    decks: Sequence[str] = (),
    tags: Sequence[str] = (),
    in_use: Callable[[str], bool] = lambda tag: True,
) -> Target:
    """``decks`` and ``tags`` are the ones in Anki. A lecture keeps its own, whatever the title.

    Anki goes on listing a tag after a rename took it off every note; ``in_use`` tells.
    """
    first = hours[0]
    course = course_key(first.subject)
    numbers = [f"{hour.lecture_number:02d}" for hour in hours]
    joined = "_and_".join(numbers)
    title = _segment(combined_topic([hour.topic for hour in hours]))
    exam = f"{course}::Exam_{first.exam_number}"
    leaf = f"Lecture_{joined}_{title}".rstrip("_")
    same = (
        r"Lec(?:ture)?_"
        + "_and_".join(f"0*{int(number)}" for number in numbers)
        + r"(?!\d|_and_\d)[^:]*(?::(?!:)[^:]*)*"
    )

    def existing(root: str, names: Sequence[str]) -> list[str]:
        pattern = re.compile(rf"{re.escape(f'{root}::{exam}')}::{same}", re.I)
        return sorted(name for name in names if pattern.fullmatch(name))

    found = existing(DECK_ROOT, decks)
    deck = f"{DECK_ROOT}::{exam}::{leaf}"
    if found and deck not in found:
        if len(found) > 1:
            raise AnkiError(f"Anki has more than one deck for this lecture: {', '.join(found)}.")
        deck = found[0]
    lecture_tag = f"{ANKING_TAG_ROOT}::{exam}::Lec_{joined}_{title}".rstrip("_")
    tagged = existing(ANKING_TAG_ROOT, tags)
    if tagged and lecture_tag not in tagged:
        if len(tagged) > 1:
            tagged = [tag for tag in tagged if in_use(tag)] or tagged
        if len(tagged) > 1:
            raise AnkiError(f"Anki has more than one tag for this lecture: {', '.join(tagged)}.")
        lecture_tag = tagged[0]
    root = WRITTEN_TAG_ROOT if WRITTEN_COURSES.match(first.subject) else CUSTOM_TAG_ROOT
    return Target(
        deck=deck,
        custom_tags=(
            f"{root}::{deck.removeprefix(f'{DECK_ROOT}::')}".replace(" ", "_"),
            class_tag(course),
        ),
        anking_tag=f"{lecture_tag}::{PICKS}",
    )


def note_picture(anki: SafeAnkiConnect, note_id: int) -> tuple[str, bytes] | None:
    """The first picture on the back of an AnKing note: Anki's file name, and the file."""
    [note] = anki.invoke("notesInfo", notes=[note_id]) or [{}]
    extra = str((note or {}).get("fields", {}).get("Extra", {}).get("value", ""))
    for source in image_names(extra):
        for name in dict.fromkeys((source, unquote(source))):
            data = media_file(anki, name)
            if data:
                return name, data
    return None


def media_file(anki: SafeAnkiConnect, name: str) -> bytes | None:
    """A picture from Anki's media folder."""
    if re.search(r"[/\\]", name) or Path(name).suffix.casefold() not in PICTURE_TYPES:
        return None
    data = anki.invoke("retrieveMediaFile", filename=name)
    return base64.b64decode(data) if data else None


def image_names(field: str) -> list[str]:
    """The files that the pictures in a note's field point to."""
    return [html.unescape(next(filter(None, match.groups()))) for match in _IMAGE.finditer(field)]


def image_tag(name: str, width: str = "") -> str:
    size = f"width:{width};" if width else ""
    return f'<img src="{_attribute(name)}" style="{size}max-width:100%;height:auto;">'


def _attribute(name: str) -> str:
    return html.escape(name, quote=False).replace('"', "&quot;")


def add_deck(
    anki: SafeAnkiConnect,
    where: Target,
    notes: Sequence[NewNote],
    anking: Sequence[int],
    receipt: Receipt,
) -> None:
    """Add what is missing, writing each step to ``receipt``. Safe to run again."""
    if NOTE_TYPE not in anki.invoke("modelNames"):
        raise AnkiError(f"Anki has no note type named {NOTE_TYPE}.")
    if not {"Text", "Extra"} <= set(anki.invoke("modelFieldNames", modelName=NOTE_TYPE)):
        raise AnkiError("Your custom note type has no Text or Extra field.")
    _find_added(anki, where, notes, anking, receipt)
    receipt.failed = []

    waiting = [note for note in notes if note.text not in receipt.added]
    if waiting and where.deck not in anki.invoke("deckNames"):
        anki.invoke("createDeck", deck=where.deck)
    for note in waiting:
        back = note.back
        for file in note.files:
            stored = anki.invoke(
                "storeMediaFile",
                filename=file.name,
                data=base64.b64encode(file.read_bytes()).decode(),
                deleteExisting=False,
            )
            # Anki renames a file whose name is taken by a different one.
            back = back.replace(f'src="{_attribute(file.name)}"', f'src="{_attribute(stored)}"')
        try:
            note_id = anki.invoke(
                "addNote",
                note={
                    "deckName": where.deck,
                    "modelName": NOTE_TYPE,
                    "fields": {"Text": note.text, "Extra": back},
                    "tags": list(where.custom_tags),
                    "options": {"allowDuplicate": False},
                },
            )
            if not note_id:
                raise AnkiError("Anki did not add it")
            receipt.added[note.text] = int(note_id)
        except AnkiError as error:
            receipt.failed.append(f"{note.text} ({error})")

    if anking:
        listed = anki.invoke("notesInfo", notes=list(anking))
        there = [int(note["noteId"]) for note in listed if note]
        receipt.failed += [
            f"AnKing note {note_id} (no longer in Anki)"
            for note_id in anking
            if note_id not in there
        ]
        if there:
            anki.invoke("addTags", notes=there, tags=where.anking_tag)
    _check(anki, where, notes, anking, receipt)


def _find_added(
    anki: SafeAnkiConnect,
    where: Target,
    notes: Sequence[NewNote],
    anking: Sequence[int],
    receipt: Receipt,
) -> None:
    """Note what an earlier try added, and stop if Anki holds another deck of this lecture."""
    wanted = {unicodedata.normalize("NFC", note.text): note.text for note in notes}
    known = set(receipt.added.values())
    others = 0
    ids = anki.invoke("findNotes", query=_tag_query(where.custom_tags[0]))
    for note in anki.invoke("notesInfo", notes=ids) if ids else []:
        text = unicodedata.normalize("NFC", str(note["fields"]["Text"]["value"]))
        if text in wanted:
            receipt.added[wanted[text]] = int(note["noteId"])
        elif int(note["noteId"]) not in known:
            others += 1
    tagged = set(anki.invoke("findNotes", query=_tag_query(where.anking_tag))) - set(anking)
    if others or tagged:
        raise AnkiError(
            f"Anki already has another deck for this lecture ({others} custom notes and "
            f"{len(tagged)} tagged AnKing notes that are not in this one). Study Hub never "
            "deletes from Anki, so remove those there first if you want this deck."
        )


def _check(
    anki: SafeAnkiConnect,
    where: Target,
    notes: Sequence[NewNote],
    anking: Sequence[int],
    receipt: Receipt,
) -> None:
    """Read everything back from Anki, rather than trust its answers."""
    ids = list(receipt.added.values())
    stored = {
        int(note["noteId"]): note
        for note in (anki.invoke("notesInfo", notes=ids) if ids else [])
        if note
    }
    placed = set(anki.invoke("findCards", query=f'"deck:{_escaped(where.deck)}"'))
    for wanted in notes:
        if wanted.text not in receipt.added:
            continue
        note = stored.get(receipt.added[wanted.text])
        if note is None:
            receipt.failed.append(f"{wanted.text} (not found in Anki afterwards)")
            del receipt.added[wanted.text]
        elif len(note["cards"]) != wanted.cards or not set(note["cards"]) <= placed:
            receipt.failed.append(f"{wanted.text} (its cards are not all in the lecture's deck)")
    tagged = set(anki.invoke("findNotes", query=_tag_query(where.anking_tag)))
    receipt.tagged = len(tagged & set(anking))
    receipt.done = len(receipt.added) == len(notes) and tagged >= set(anking) and not receipt.failed


def tag_in_use(anki: SafeAnkiConnect, tag: str) -> bool:
    return bool(anki.invoke("findNotes", query=_tag_query(tag)))


def _tag_query(tag: str) -> str:
    return f'"tag:{_escaped(tag)}"'


def _escaped(name: str) -> str:
    """Anki reads ``_`` and ``*`` in a search as wildcards."""
    return re.sub(r'([\\"*_])', r"\\\1", name)


def _segment(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return "_".join(re.findall(r"[A-Za-z0-9]+", plain.replace("&", " and ").replace("'", "")))
