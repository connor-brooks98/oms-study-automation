"""The owner's deck limits (card rules v7, approved December 23, 2026).

Facts the professor stressed out loud come first, then marked ones, then those that
answer an objective. A deck stops at ``SOFT_CARDS``, custom cards included. It goes on
to ``HARD_CARDS`` only for something said out loud, or for an objective with no card.
In EPC and OPP every stressed fact and objective may use the room up to their hard limit.
Some professors write their exams from the objectives. For them, facts under an objective
come first, with room up to the hard limit and as many custom cards as they need.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from oms_hub.lecture_cards.facts import Choice, Fact, Strength

SOFT_CARDS = 60
HARD_CARDS = 75
# EPC and OPP, where every card is custom: more room, but only when it is needed.
HARD_CARDS_ALL_CUSTOM = 80
CUSTOM_CARDS = 10
# Reached only by cards for facts the professor said out loud.
CUSTOM_CARDS_SPOKEN = 15


@dataclass(frozen=True)
class Limits:
    soft: int = SOFT_CARDS
    hard: int = HARD_CARDS
    customs: int = CUSTOM_CARDS
    customs_spoken: int = CUSTOM_CARDS_SPOKEN
    # The weakest facts that may go past ``soft``.
    past_soft: Strength = Strength.SPOKEN
    objectives_first: bool = False

    @classmethod
    def for_hours(
        cls, hours: int, *, all_custom: bool = False, objectives_first: bool = False
    ) -> "Limits":
        """A combined lecture gets the same room for each of its hours."""
        soft = SOFT_CARDS * hours
        if not all_custom:
            return cls(soft, HARD_CARDS * hours, objectives_first=objectives_first)
        hard = HARD_CARDS_ALL_CUSTOM * hours
        return cls(soft, hard, hard, hard, past_soft=Strength.OBJECTIVE)


@dataclass(frozen=True)
class Item:
    choice: Choice
    facts: tuple[str, ...]
    cards: int
    strength: Strength
    objectives: frozenset[str]
    # Whether a fact on it belongs to an objective, even without answering it by itself.
    under_objective: bool = False

    @property
    def custom(self) -> bool:
        return self.choice.note is None

    @property
    def spoken(self) -> bool:
        return self.strength >= Strength.SPOKEN


@dataclass(frozen=True)
class Left:
    item: Item
    reason: str


@dataclass(frozen=True)
class Deck:
    kept: tuple[Item, ...]
    left: tuple[Left, ...]
    # Stressed facts with neither a note nor a custom card, strongest first. When objectives
    # come first, also every fact under one.
    no_card: tuple[str, ...]
    objectives_without_card: tuple[str, ...]


def build(
    facts: Mapping[str, Fact],
    strengths: Mapping[str, Strength],
    choices: Sequence[Choice],
    cards_in_note: Mapping[int, int],
    objectives: Collection[str],
    limits: Limits,
) -> Deck:
    """``choices`` are best first. ``cards_in_note`` holds only the notes Claude was shown."""
    items = _items(facts, strengths, choices, cards_in_note)

    def first(item: Item) -> bool:
        return limits.objectives_first and item.under_objective

    items.sort(key=lambda item: (not first(item), -item.strength))
    kept: list[Item] = []
    left: list[Left] = []
    used = customs = 0
    for item in items:
        most_customs = limits.customs_spoken if item.spoken else limits.customs
        if item.custom and not first(item) and customs >= most_customs:
            left.append(Left(item, "Over the custom card limit"))
        elif used + item.cards > (
            limits.hard if first(item) or item.strength >= limits.past_soft else limits.soft
        ):
            left.append(Left(item, "The deck was full"))
        else:
            kept.append(item)
            used += item.cards
            customs += item.cards if item.custom else 0
    bare = []
    for objective in objectives:
        if any(objective in item.objectives for item in kept):
            continue
        # Its best AnKing note, or else one custom card, even past the custom limit.
        options = [
            entry
            for entry in sorted(left, key=lambda entry: entry.item.custom)
            if objective in entry.item.objectives and used + entry.item.cards <= limits.hard
        ]
        if options:
            left.remove(options[0])
            kept.append(options[0].item)
            used += options[0].item.cards
        else:
            bare.append(objective)
    offered = {fact for item in items for fact in item.facts}
    weakest = Strength.OBJECTIVE if limits.objectives_first else Strength.MARKED
    missing = [fact for fact in facts if strengths[fact] >= weakest and fact not in offered]
    return Deck(
        kept=tuple(kept),
        left=tuple(left),
        no_card=tuple(sorted(missing, key=lambda fact: -strengths[fact])),
        objectives_without_card=tuple(bare),
    )


def _items(
    facts: Mapping[str, Fact],
    strengths: Mapping[str, Strength],
    choices: Sequence[Choice],
    cards_in_note: Mapping[int, int],
) -> list[Item]:
    items = []
    notes: set[int] = set()
    for choice in choices:
        # Facts that Claude made up, or that need no card, cannot bring one in.
        ids = tuple(
            fact
            for fact in dict.fromkeys(choice.facts)
            if strengths.get(fact, Strength.NONE) is not Strength.NONE
        )
        if choice.note is None:
            cards = choice.blanks
        else:
            cards = 0 if choice.note in notes else cards_in_note.get(choice.note, 0)
        if not ids or not cards:
            continue
        if choice.note is not None:
            notes.add(choice.note)
        items.append(
            Item(
                choice=choice,
                facts=ids,
                cards=cards,
                strength=max(strengths[fact] for fact in ids),
                objectives=frozenset(
                    goal
                    for fact in ids
                    if facts[fact].direct and (goal := facts[fact].objective) is not None
                ),
                under_objective=any(facts[fact].objective is not None for fact in ids),
            )
        )
    return items
