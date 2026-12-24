from oms_hub.lecture_cards.deck import Limits, build
from oms_hub.lecture_cards.facts import Choice, Fact, Mark, Strength, checked, strength


def fact(name="f1", **changes):
    values = {
        "id": name,
        "fact": f"fact {name}",
        "slides": [1],
        "objective": None,
        "direct": False,
        "spoken": None,
        "mark": None,
        "repeated": [],
        "not_needed": None,
        "queries": ["Cardio / a", "Cardio / b"],
    }
    return Fact(**values | changes)


def choice(name, note=None):
    return Choice(
        facts=[name],
        note=note,
        front="" if note else f"{{{{c1::{name}}}}}",
        back=[],
        image_note=None,
        image_slide=None,
        clip=None,
    )


SPOKEN = {"spoken": "I would star this"}
MARKED = {"mark": Mark(kind="RED", text="beta")}
DIRECT = {"objective": "1", "direct": True}


def deck(facts, choices, cards=None, objectives=(), limits=None):
    by_id = {one.id: one for one in facts}
    return build(
        by_id,
        {name: strength(one, ()) for name, one in by_id.items()},
        choices,
        cards or {},
        objectives,
        limits or Limits(),
    )


def names(items):
    return [item.facts[0] for item in items]


def test_strength_follows_the_owners_order():
    assert strength(fact(**SPOKEN, **MARKED), ()) is Strength.SPOKEN_AND_MARKED
    assert strength(fact(**SPOKEN), ()) is Strength.SPOKEN
    assert strength(fact(**MARKED, **DIRECT), ()) is Strength.MARKED_AND_OBJECTIVE
    assert strength(fact(**MARKED), ()) is Strength.MARKED
    assert strength(fact(repeated=["slide 1", "slide 4", "slide 9"]), ()) is Strength.MARKED
    assert strength(fact(**DIRECT), ()) is Strength.OBJECTIVE
    assert strength(fact(objective="1"), ()) is Strength.NONE


def test_a_mark_used_everywhere_counts_only_with_an_objective():
    assert strength(fact(**MARKED), {"RED"}) is Strength.NONE
    assert strength(fact(**MARKED, **DIRECT), {"RED"}) is Strength.MARKED_AND_OBJECTIVE
    assert strength(fact(mark=Mark(kind="STAMP", text="IMPORTANT")), ()) is Strength.NONE


def test_a_fact_that_is_not_needed_gets_no_card():
    assert strength(fact(**SPOKEN, **DIRECT, not_needed="this is FYI"), ()) is Strength.NONE


def test_cues_and_marks_that_are_not_in_the_lecture_are_dropped():
    real = fact("f1", spoken="I would star this", mark=Mark(kind="RED", text="Beta blockers"))
    made_up = fact("f2", spoken="on the exam", mark=Mark(kind="BOLD", text="Beta blockers"))
    found = checked(
        [real, made_up, fact("f3", objective="9", direct=True)],
        {"1"},
        {"RED": "beta-blockers | other"},
        ["So, I would star THIS."],
        "",
    )
    assert (found["f1"].spoken, found["f1"].mark) == (real.spoken, real.mark)
    assert (found["f2"].spoken, found["f2"].mark) == (None, None)
    assert found["f3"].objective is None


def test_a_cue_only_printed_on_a_slide_is_a_stamp():
    said = fact("f1", **SPOKEN)
    printed = fact("f1", spoken="Know this for the practical")
    slides = "## Slide 1\nKnow this for the practical"

    def check(one, earlier=None):
        return checked([one], {}, {}, ["I would star this"], slides, earlier)["f1"]

    assert (check(printed).spoken, check(printed).mark.kind) == (None, "STAMP")
    assert check(printed, {"f1": said}).spoken == said.spoken
    assert check(fact("f1"), {"f1": said}).spoken is None


def test_only_spoken_facts_pass_sixty_and_nothing_passes_seventy_five():
    facts = [fact(f"m{n}", **MARKED) for n in range(70)]
    facts += [fact(f"s{n}", **SPOKEN) for n in range(80)]
    notes = {number: 1 for number in range(150)}
    result = deck(facts, [choice(one.id, note) for note, one in enumerate(facts)], notes)
    assert len(result.kept) == 75
    assert all(item.spoken for item in result.kept)

    marked_only = deck(facts[:70], [choice(f"m{n}", n) for n in range(70)], notes)
    assert len(marked_only.kept) == 60
    assert {left.reason for left in marked_only.left} == {"The deck was full"}


def test_a_note_too_big_for_the_room_left_is_passed_over():
    facts = [fact("a", **MARKED), fact("b", **MARKED), fact("c", **MARKED)]
    picks = [choice("a", 1), choice("b", 2), choice("c", 3)]
    result = deck(facts, picks, {1: 58, 2: 3, 3: 2})
    assert names(result.kept) == ["a", "c"]


def test_ten_custom_cards_and_up_to_fifteen_for_spoken_facts():
    marked = [fact(f"m{n}", **MARKED) for n in range(20)]
    assert len(deck(marked, [choice(one.id) for one in marked]).kept) == 10
    spoken = [fact(f"s{n}", **SPOKEN) for n in range(12)]
    result = deck(marked + spoken, [choice(one.id) for one in marked + spoken])
    assert names(result.kept) == [f"s{n}" for n in range(12)]
    more = [fact(f"s{n}", **SPOKEN) for n in range(20)]
    assert len(deck(more, [choice(one.id) for one in more]).kept) == 15


def test_an_objective_without_a_card_gets_its_note_or_one_custom_card():
    marked = [fact(f"m{n}", **MARKED) for n in range(60)]
    goals = [
        fact("noted", objective="1", direct=True),
        fact("drafted", objective="2", direct=True),
        fact("nothing", objective="3", direct=True),
    ]
    picks = [choice(f"m{n}") for n in range(10)]
    picks += [choice(f"m{n}", n) for n in range(10, 60)]
    picks += [choice("noted"), choice("noted", 100), choice("drafted")]
    cards = {number: 1 for number in range(10, 60)} | {100: 2}
    result = deck(marked + goals, picks, cards, ["1", "2", "3"])
    assert names(result.kept[60:]) == ["noted", "drafted"]
    assert result.kept[60].choice.note == 100
    assert result.objectives_without_card == ("3",)


def test_a_rescued_objective_still_stops_at_seventy_five():
    facts = [fact("s", **SPOKEN), fact("goal", objective="1", direct=True)]
    result = deck(facts, [choice("s", 1), choice("goal", 2)], {1: 74, 2: 2}, ["1"])
    assert names(result.kept) == ["s"]
    assert result.objectives_without_card == ("1",)


def test_invented_and_repeated_notes_are_ignored():
    facts = [fact("a", **MARKED), fact("b", **SPOKEN), fact("plain")]
    picks = [choice("a", 1), choice("a", 1), choice("a", 999), choice("zzz", 2), choice("plain", 2)]
    result = deck(facts, picks, {1: 1, 2: 1})
    assert [item.choice.note for item in result.kept] == [1]
    assert result.no_card == ("b",)


def test_a_double_lecture_has_room_for_both_hours():
    assert Limits.for_hours(2) == Limits(soft=120, hard=150)


def test_an_all_custom_deck_has_only_the_deck_limits():
    limits = Limits.for_hours(1, all_custom=True)
    spoken = [fact(f"s{n}", **SPOKEN) for n in range(90)]
    result = deck(spoken, [choice(one.id) for one in spoken], limits=limits)
    assert len(result.kept) == 80
    goals = [fact(f"g{n}", **DIRECT) for n in range(70)]
    assert len(deck(goals, [choice(one.id) for one in goals], limits=limits).kept) == 70


def test_a_fact_under_an_objective_can_count():
    loose = fact(objective="1", **MARKED)
    assert strength(loose, {"RED"}) is Strength.NONE
    assert strength(loose, {"RED"}, broad=True) is Strength.OBJECTIVE
    assert strength(fact(), (), broad=True) is Strength.NONE
    not_needed = fact(objective="1", not_needed="FYI")
    assert strength(not_needed, (), broad=True) is Strength.NONE


def test_a_custom_card_counts_once_for_each_cloze_number():
    def written(front):
        return choice("a").model_copy(update={"front": front})

    facts = [fact("a", **MARKED)]
    rule = written("Needs {{c1::2}} major or {{c1::5}} minor")
    pair = written("{{c1::Flexion}} engages {{c2::T1}}")
    assert deck(facts, [rule]).kept[0].cards == 1
    assert deck(facts, [pair]).kept[0].cards == 2
    assert deck(facts, [written("No blank at all")]).kept == ()


def test_objectives_first_puts_them_ahead_and_gives_them_the_custom_cards():
    limits = Limits.for_hours(1, objectives_first=True)
    spoken = [fact(f"s{n}", **SPOKEN) for n in range(20)]
    goals = [fact(f"g{n}", objective="1") for n in range(70)]
    facts = {one.id: one for one in spoken + goals}
    strengths = {name: strength(one, (), broad=True) for name, one in facts.items()}

    def kept(*some):
        return names(build(facts, strengths, [choice(o.id) for o in some], {}, [], limits).kept)

    assert kept(*spoken, *goals[:20]) == [f"g{n}" for n in range(20)]
    assert kept(*spoken, *goals[:5]) == [f"g{n}" for n in range(5)] + [f"s{n}" for n in range(10)]
    assert len(kept(*goals)) == 70
    assert build(facts, strengths, [], {}, [], limits).no_card[-1] == "g69"
    assert "g69" not in build(facts, strengths, [], {}, [], Limits()).no_card
