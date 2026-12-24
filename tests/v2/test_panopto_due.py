"""Owner, Dec 24 2026: "an 8:00am lecture runs from 8-8:50, it should start checking at 9:30,
then again at 9:50 and so on"."""

import json
from datetime import datetime

import pytest

from oms_hub.boards.clock import EASTERN
from oms_hub.panopto_due import class_times, due, report

EVENTS = [
    ("1K. Repro/GU: Review of Reproductive Anatomy | A Person", "20270105T080000", "085000"),
    ("1H. EPC IV: Introduction to EPC IV | A Person", "20270105T130000", "135000"),
    ("Lunch: with 3. Integ friends", "20270105T080000", "085000"),
    ("17. FMHC III: TeamStepps | A Person", "20270223T160000", "170000"),
    ("17. FMHC III: TeamStepps | A Person", "20270225T160000", "170000"),
]


def _calendar(events=EVENTS):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//EN"]
    for number, (title, start, end) in enumerate(events):
        lines += [
            "BEGIN:VEVENT",
            f"UID:{number}",
            f"SUMMARY:{title}",
            f"DTSTART;TZID=America/New_York:{start}",
            f"DTEND;TZID=America/New_York:{start[:9]}{end}",
            "END:VEVENT",
        ]
    return "\r\n".join([*lines, "END:VCALENDAR", ""]).encode()


def _row(lecture_id, subject, number, transcript="missing"):
    return {
        "lecture_id": lecture_id,
        "subject": subject,
        "lecture": number,
        "title": "T",
        "lecturer": "L",
        "transcript": transcript,
    }


ROWS = [_row(1, "Repro", 1), _row(232, "EPC", 1), _row(145, "FMHC", 17), _row(24, "Integ", 3)]


def _due(clock, rows=ROWS):
    now = datetime.fromisoformat(clock).replace(tzinfo=EASTERN)
    return due(class_times(_calendar(), now), rows, now)


def _ids(clock, rows=ROWS):
    return [row["lecture_id"] for row in _due(clock, rows)]


@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        ("2027-01-05 09:10", []),
        ("2027-01-05 09:30", [1]),
        ("2027-01-05 09:50", [1]),
        ("2027-01-05 14:10", [1]),
        ("2027-01-05 14:30", [1, 232]),
        ("2027-01-05 20:50", [1, 232]),
    ],
)
def test_a_lecture_is_due_forty_minutes_after_it_ends(clock, expected):
    assert _ids(clock) == expected


@pytest.mark.parametrize("state", ["filed", "in progress", "needs Connor", "removed by Connor"])
def test_a_lecture_that_is_not_missing_its_transcript_is_left_alone(state):
    assert _ids("2027-01-05 09:30", [_row(1, "Repro", 1, state)]) == []


def test_later_days_check_once_in_the_morning_for_a_week():
    assert _ids("2027-01-06 09:10") == [1, 232]
    assert _ids("2027-01-06 09:30") == []
    assert _ids("2027-01-12 09:10") == [1, 232]
    assert _ids("2027-01-13 09:10") == []


def test_connor_hears_the_morning_after_and_when_the_looking_stops():
    def told(clock):
        return [row["tell_connor_if_missing"] for row in _due(clock)]

    assert told("2027-01-05 20:50") == [False, False]
    assert told("2027-01-06 09:10") == [True, True]
    assert told("2027-01-07 09:10") == [False, False]
    assert told("2027-01-12 09:10") == [True, True]


def test_a_lecture_in_several_sessions_counts_from_the_latest_one():
    assert _due("2027-02-25 17:50")[0]["given"] == "2027-02-25 16:00 to 17:00"
    assert _ids("2027-02-25 17:30") == []


def test_nothing_due_keeps_the_assistant_asleep():
    assert json.loads(report([]).splitlines()[-1]) == {"wakeAgent": False}
    assert "wakeAgent" not in report(_due("2027-01-05 09:30"))
