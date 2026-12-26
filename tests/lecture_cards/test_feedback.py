"""Owner, Dec 24 2026: the cards they reject help "do better for the next round"."""

import pytest

from oms_hub.domain import LectureKey
from oms_hub.lecture_cards import feedback
from oms_hub.lecture_cards.feedback import past_choices
from oms_hub.lecture_cards.models import LectureCardFeedbackModel
from tests.lecture_cards.test_service import _build, hub  # noqa: F401
from tests.v2.test_combined_lectures import _app

RENAL = LectureKey("Renal", 1, 1, "Kidney")
CARDIO = LectureKey("Cardio", 1, 1, "Heart")
OPP = LectureKey("OPP", 1, 1, "Lumbar")


@pytest.fixture
def app(tmp_path):
    app, _, ids = _app(tmp_path, RENAL, CARDIO, OPP)
    return app.state.database, ids


def _save(database, lecture_id, key, action="rejected", **values):
    values = {
        "decided_at": "2027-01-05T10:00:00Z",
        "kind": "custom",
        "fact": "",
        "text_before": f"front {key}",
        "extra_before": "",
        **values,
    }
    with database.session() as session:
        session.add(
            LectureCardFeedbackModel(
                lecture_id=lecture_id, deck_version="v", card_key=key, action=action, **values
            )
        )


def test_nothing_is_said_before_the_first_review(app):
    database, ids = app
    assert past_choices(database, ids[0]) == ""


def test_each_choice_is_shown_with_what_it_teaches(app):
    database, ids = app
    _save(database, ids[0], "nid:5", kind="anking", reason="too_detailed", note="only the name")
    _save(database, ids[0], "custom:1")
    _save(
        database,
        ids[0],
        "custom:2",
        "edited",
        text_before="<b>MI</b> causes<br>{{c1::pain}}",
        extra_before="Why",
        text_after="<b>MI</b> gives {{c1::chest pain}}",
    )
    _save(database, ids[0], "new:a", "added", text_before="", text_after="Mine {{c1::x}}")

    assert past_choices(database, ids[1]).splitlines() == [
        "<past_choices>",
        "Reasons given for rejected cards so far: too detailed 1.",
        "- Rejected (Renal, AnKing card, too detailed, only the name): front nid:5",
        "- Rejected (Renal, own card, no reason given): front custom:1",
        "- Changed (Renal, own card): <b>MI</b> causes {{c1::pain}} | back: Why"
        " => <b>MI</b> gives {{c1::chest pain}} | back: Why",
        "- Added by the student (Renal): Mine {{c1::x}}",
        "</past_choices>",
    ]


def test_this_lecture_then_its_course_then_the_newest_come_first(app, monkeypatch):
    database, ids = app
    monkeypatch.setitem(feedback.LIMITS, "rejected", 2)
    _save(database, ids[0], "custom:1", decided_at="2027-01-01T10:00:00Z")
    _save(database, ids[1], "custom:2", decided_at="2027-01-02T10:00:00Z")
    _save(database, ids[1], "custom:3", decided_at="2027-01-03T10:00:00Z")

    text = past_choices(database, ids[0])

    assert "(this same lecture, own card, no reason given): front custom:1" in text
    assert "custom:3" in text and "custom:2" not in text


def test_opp_and_epc_learn_only_from_each_other(app):
    database, ids = app
    _save(database, ids[0], "custom:1")
    assert past_choices(database, ids[2]) == ""
    _save(database, ids[2], "custom:2")
    assert "custom:1" not in past_choices(database, ids[2])
    assert "custom:2" not in past_choices(database, ids[0])


def test_long_cards_and_pictures_are_shortened(app):
    database, ids = app
    _save(database, ids[0], "custom:1", text_before='<img src="a.jpg"> ' + "x" * 900)
    text = past_choices(database, ids[0])
    assert "[picture] xxx" in text and "a.jpg" not in text and len(text) < 600


def test_the_next_build_is_told_only_when_it_chooses_cards(hub):  # noqa: F811
    app, ids, claude, _ = hub
    _build(hub)
    assert "past_choices" not in "".join(claude.systems)
    _save(app.state.database, ids[0], "nid:1", kind="anking", reason="off_topic")
    claude.asked.clear()
    claude.systems.clear()

    _build(hub)

    told = ["<past_choices>" in prompt for _, prompt, _ in claude.asked]
    assert told == ["<past_choices>" in system for system in claude.systems] == [False, False, True]
