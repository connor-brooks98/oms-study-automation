"""The owner's choices on a proposed deck: what goes into Anki, and what the next deck can learn."""

import html
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from oms_hub.lecture_cards.anki_deck import image_tag

Reason = Literal["off_topic", "too_detailed", "duplicate", "badly_written", "wrong", "other"]
CardText = Annotated[str, StringConstraints(max_length=20_000)]
NewKey = Annotated[str, StringConstraints(pattern=r"^new:[a-z0-9]{1,30}$")]
CardKey = Annotated[str, StringConstraints(pattern=r"^(?:nid:\d+|custom:\d+|new:[a-z0-9]+)$")]
CLOZE = re.compile(r"\{\{c(\d+)::(.*?)\}\}", re.DOTALL)

_SAME = {"strong": "b", "em": "i"}
_KEPT = {"b", "i", "u", "sub", "sup", "div", "p", "ul", "ol", "li"}
_KEPT |= {"table", "thead", "tbody", "tr", "th", "td"}
_WIDTH = re.compile(r"(?:^|;)\s*width:\s*(\d{1,4})(?:\.\d+)?(px|%)")


class ChoiceProblem(ValueError):
    """These choices cannot go into Anki; the message says why."""


class Choice(BaseModel):
    """What the owner did to one card. ``text`` and ``extra`` are null where nothing changed."""

    off: bool = False
    reason: Reason | None = None
    note: Annotated[str, StringConstraints(max_length=300)] = ""
    text: CardText | None = None
    extra: CardText | None = None


class Draft(BaseModel):
    """The choices on a deck. A card that isn't listed goes in as proposed."""

    cards: dict[CardKey, Choice] = Field(default={}, max_length=500)
    # The cards that the owner wrote; their text is in ``cards``.
    added: list[NewKey] = Field(default=[], max_length=100)

    def cleaned(self) -> "Draft":
        return Draft(
            cards={
                key: choice.model_copy(
                    update={
                        "text": None if choice.text is None else clean(choice.text),
                        "extra": None if choice.extra is None else clean(choice.extra),
                    }
                )
                for key, choice in self.cards.items()
            },
            added=list(dict.fromkeys(self.added)),
        )


@dataclass(frozen=True)
class Proposed:
    """A card as the deck proposed it, in the words and HTML that Anki would get."""

    key: str
    text: str
    extra: str
    cards: int
    fact: str = ""
    note_id: int | None = None


@dataclass(frozen=True)
class CustomNote:
    text: str
    # Null: the back of AnKing note ``copy_of``, exactly as it is in Anki.
    extra: str | None
    cards: int
    copy_of: int | None = None


@dataclass(frozen=True)
class Feedback:
    card_key: str
    kind: str
    action: str
    fact: str
    text_before: str
    extra_before: str
    text_after: str | None
    extra_after: str | None
    reason: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class Decision:
    anking: list[int]
    customs: dict[str, CustomNote]
    feedback: list[Feedback]
    anking_shown: int
    anking_kept: int
    custom_shown: int
    custom_kept: int


def decide(proposed: Sequence[Proposed], draft: Draft) -> Decision:
    """Sort the cards. An edited AnKing note becomes a custom one, and the original stays out."""
    anking: list[int] = []
    customs: dict[str, CustomNote] = {}
    feedback: list[Feedback] = []
    kept = {True: 0, False: 0}
    for card in proposed:
        choice = draft.cards.get(card.key, Choice())
        is_anking = card.note_id is not None
        text = _changed(choice.text, card.text)
        extra = _changed(choice.extra, card.extra)
        edited = text is not None or extra is not None
        if choice.off or edited:
            feedback.append(
                Feedback(
                    card_key=card.key,
                    kind="anking" if is_anking else "custom",
                    action="rejected" if choice.off else "edited",
                    fact=card.fact,
                    text_before=card.text,
                    extra_before=card.extra,
                    text_after=text,
                    extra_after=extra,
                    reason=choice.reason if choice.off else None,
                    note=choice.note.strip() or None if choice.off else None,
                )
            )
        if choice.off:
            continue
        kept[is_anking] += 1
        if card.note_id is not None and not edited:
            anking.append(card.note_id)
        else:
            front = card.text if text is None else text
            customs[card.key] = CustomNote(
                text=front,
                extra=extra if extra is not None else None if is_anking else card.extra,
                cards=card.cards if text is None and not is_anking else cloze_count(front),
                copy_of=card.note_id,
            )
    for key in draft.added:
        choice = draft.cards.get(key, Choice())
        text, extra = choice.text or "", choice.extra or ""
        if choice.off or not (text or extra):
            continue
        customs[key] = CustomNote(text=text, extra=extra, cards=cloze_count(text))
        feedback.append(Feedback(key, "custom", "added", "", "", "", text, extra))
    shown = sum(card.note_id is not None for card in proposed)
    return Decision(
        anking=anking,
        customs=customs,
        feedback=feedback,
        anking_shown=shown,
        anking_kept=kept[True],
        custom_shown=len(proposed) - shown,
        custom_kept=kept[False],
    )


def check(decision: Decision) -> None:
    """Refuse what Anki would refuse, before anything is written."""
    if not decision.anking and not decision.customs:
        raise ChoiceProblem("Select at least one card first.")
    seen = set()
    for note in decision.customs.values():
        if not note.cards or len(re.findall(r"\{\{c\d+::", note.text)) != len(
            CLOZE.findall(note.text)
        ):
            raise ChoiceProblem(f"This card needs a working cloze: {_plain(note.text)}")
        text = unicodedata.normalize("NFC", note.text)
        if text in seen:
            raise ChoiceProblem(f"Two cards have the same front: {_plain(note.text)}")
        seen.add(text)


def cloze_count(text: str) -> int:
    """How many cards Anki makes from this front."""
    return len({number for number, _ in CLOZE.findall(text)})


def clean(text: str) -> str:
    """Card HTML with only simple formatting, lists, tables and pictures by file name."""
    cleaner = _Cleaner()
    cleaner.feed(text)
    cleaner.close()
    return "".join(cleaner.parts).strip()


def _changed(after: str | None, before: str) -> str | None:
    return None if after is None or clean(after) == clean(before) else after


def _plain(text: str) -> str:
    bare = html.unescape(re.sub(r"<[^>]*>", " ", CLOZE.sub(r"\2", text)))
    return " ".join(bare.split())[:80] or "(empty)"


class _Cleaner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = _SAME.get(tag, tag)
        if tag in {"script", "style"}:
            self._hidden += 1
        elif tag == "br":
            self.parts.append("<br>")
        elif tag == "img":
            self.parts.append(_picture({name: value or "" for name, value in attrs}))
        elif tag in _KEPT:
            self.parts.append(f"<{tag}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "img"}:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = _SAME.get(tag, tag)
        if tag in {"script", "style"}:
            self._hidden = max(0, self._hidden - 1)
        elif tag in _KEPT:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(html.escape(data.replace("\xa0", " "), quote=False))


def _picture(attrs: dict[str, str]) -> str:
    """Pictures live in Anki's one media folder, so anything with a path is not one."""
    source = attrs.get("src", "").strip()
    if not source or re.search(r"[/\\]|^\.|^data:", source):
        return ""
    width = _WIDTH.search(attrs.get("style", ""))
    if width:
        return image_tag(source, f"{width[1]}{width[2]}")
    given = attrs.get("width", "")
    return image_tag(source, f"{given}px" if re.fullmatch(r"\d{1,4}", given) else "")
