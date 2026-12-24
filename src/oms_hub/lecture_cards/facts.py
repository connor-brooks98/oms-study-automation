"""What Claude returns, and how strongly each fact asks for a card."""

import re
from collections.abc import Collection, Mapping, Sequence
from enum import IntEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from oms_hub.lecture_cards.source import quoted_in

# A fact counts as repeated when the professor comes back to it in this many places.
REPEATED_PLACES = 3


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Objective(Answer):
    id: str
    text: str


class Mark(Answer):
    kind: Literal["RED", "HIGHLIGHT", "BOLD", "UNDERLINE", "STAMP"]
    text: str


class Fact(Answer):
    id: str
    fact: str
    slides: list[int]
    objective: str | None
    direct: bool
    spoken: str | None
    mark: Mark | None
    repeated: list[str]
    not_needed: str | None
    queries: list[str]


class FactList(Answer):
    objectives: list[Objective]
    facts: list[Fact]
    conflicts: list[str]


class SearchAgain(Answer):
    id: str
    queries: list[str]


class Check(Answer):
    """Opus's look over Sonnet's list: corrected or missed facts, and new searches."""

    corrected: list[Fact]
    missed: list[Fact]
    search_again: list[SearchAgain]


class Choice(Answer):
    """An AnKing note, or a custom card when ``note`` is null."""

    facts: list[str]
    note: int | None
    front: str
    back: list[str]
    image_note: int | None
    image_slide: int | None = Field(description="Slide number, or null")
    clip: str | None = Field(description="Movement to show from the prelab video, or null")

    @property
    def blanks(self) -> int:
        """How many cards Anki makes from ``front``: one for each cloze number."""
        return len(set(re.findall(r"\{\{c([1-9])::", self.front)))


class Picks(Answer):
    choices: list[Choice]


class Strength(IntEnum):
    NONE = 0
    OBJECTIVE = 1
    MARKED = 2
    MARKED_AND_OBJECTIVE = 3
    SPOKEN = 4
    SPOKEN_AND_MARKED = 5


def strength(fact: Fact, heavy: Collection[str], *, broad: bool = False) -> Strength:
    """``broad`` also counts a fact that only belongs to an objective without answering it: in
    EPC and OPP, and for professors who write their exams from the objectives."""
    if fact.not_needed:
        return Strength.NONE
    direct = fact.direct and fact.objective is not None
    # A stamp is a picture that no check here can see, so it needs the objective too.
    counts_alone = fact.mark is not None and fact.mark.kind not in {*heavy, "STAMP"}
    marked = (fact.mark is not None and (direct or counts_alone)) or len(
        set(fact.repeated)
    ) >= REPEATED_PLACES
    if fact.spoken:
        return Strength.SPOKEN_AND_MARKED if marked else Strength.SPOKEN
    if marked:
        return Strength.MARKED_AND_OBJECTIVE if direct else Strength.MARKED
    if direct or (broad and fact.objective is not None):
        return Strength.OBJECTIVE
    return Strength.NONE


def checked(
    facts: Sequence[Fact],
    objectives: Collection[str],
    marked: Mapping[str, str],
    lecture: Sequence[str],
    slides: str,
    earlier: Mapping[str, Fact] | None = None,
) -> dict[str, Fact]:
    """The facts by id, without any cue or mark that is not really in the lecture.

    A cue that is only printed on the ``slides`` counts as a stamp. A correction that
    brings such a cue keeps the real one of the ``earlier`` fact.
    """
    kept: dict[str, Fact] = {}
    for fact in facts:
        mark = fact.mark
        if mark and mark.kind != "STAMP" and not quoted_in(mark.text, [marked.get(mark.kind, "")]):
            mark = None
        spoken = fact.spoken if quoted_in(fact.spoken or "", lecture) else None
        if fact.spoken and not spoken:
            if earlier and fact.id in earlier:
                spoken = earlier[fact.id].spoken
            if mark is None and quoted_in(fact.spoken, [slides]):
                mark = Mark(kind="STAMP", text=fact.spoken)
        kept[fact.id] = fact.model_copy(
            update={
                "objective": fact.objective if fact.objective in objectives else None,
                "mark": mark,
                "spoken": spoken,
                "queries": [text for text in fact.queries if text.strip()][:2] or [fact.fact],
            }
        )
    return kept
