from __future__ import annotations

from datetime import date

import pytest

from oms_hub.boards.ics import CalendarEvent, FeedInvalid, classify, parse_feed


def _cal(*events: str) -> bytes:
    body = "\r\n".join(events)
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n" + body + "\r\nEND:VCALENDAR\r\n"
    ).encode()


def _ev(*lines: str) -> str:
    return "BEGIN:VEVENT\r\n" + "\r\n".join(lines) + "\r\nEND:VEVENT"


def test_timed_event_uses_eastern_date() -> None:
    data = _cal(_ev("UID:a1", "DTSTART:20270413T030000Z", "DTEND:20270413T040000Z", "SUMMARY:Late"))
    events = parse_feed(data, date(2027, 4, 10))
    assert [e.event_date for e in events] == [date(2027, 4, 12)]


def test_weekly_recurrence_expands_inside_window_only() -> None:
    data = _cal(
        _ev(
            "UID:w1",
            "DTSTART;TZID=America/New_York:20270401T100000",
            "DTEND;TZID=America/New_York:20270401T110000",
            "RRULE:FREQ=WEEKLY;COUNT=10",
            "SUMMARY:Weekly",
        )
    )
    events = parse_feed(data, date(2027, 4, 13))
    assert [e.event_date for e in events] == [
        date(2027, 4, 15),
        date(2027, 4, 22),
        date(2027, 4, 29),
    ]
    assert len({e.external_id for e in events}) == 3


def test_multiday_all_day_event_gives_one_per_date() -> None:
    data = _cal(
        _ev("UID:m1", "DTSTART;VALUE=DATE:20270420", "DTEND;VALUE=DATE:20270423", "SUMMARY:Block")
    )
    events = parse_feed(data, date(2027, 4, 15))
    assert [e.event_date for e in events] == [
        date(2027, 4, 20),
        date(2027, 4, 21),
        date(2027, 4, 22),
    ]
    assert len({e.external_id for e in events}) == 3


def test_window_is_half_open() -> None:
    data = _cal(
        _ev("UID:h1", "DTSTART;VALUE=DATE:20270401", "DTEND;VALUE=DATE:20270402", "SUMMARY:Start"),
        _ev("UID:h2", "DTSTART;VALUE=DATE:20270422", "DTEND;VALUE=DATE:20270423", "SUMMARY:End"),
    )
    events = parse_feed(data, date(2027, 4, 1), days=21)
    assert [e.title for e in events] == ["Start"]


@pytest.mark.parametrize(
    ("title", "flag"),
    [
        ("Cardio Exam 2", "exam"),
        ("OSCE practice", "exam"),
        ("Weekly QUIZ", "exam"),
        ("Anatomy lab", "heavy"),
        ("Mandatory town hall", "heavy"),
        ("Examination review", "normal"),
        ("Lunch", "normal"),
    ],
)
def test_classify_keywords(title: str, flag: str) -> None:
    assert classify(title) == flag


def test_hostile_title_is_cut_not_trusted() -> None:
    title = "<script>" + "x" * 4992
    data = _cal(_ev("UID:s1", "DTSTART;VALUE=DATE:20270420", f"SUMMARY:{title}"))
    events = parse_feed(data, date(2027, 4, 20))
    assert len(events) == 1
    assert len(events[0].title) == 120
    assert events[0].title == title[:120]


def test_whitespace_collapsed_and_missing_summary() -> None:
    data = _cal(
        _ev("UID:t1", "DTSTART;VALUE=DATE:20270420", "SUMMARY:a   b\\n c"),
        _ev("UID:t2", "DTSTART;VALUE=DATE:20270421"),
    )
    events = parse_feed(data, date(2027, 4, 20))
    assert [e.title for e in events] == ["a b c", "(untitled)"]


def test_description_is_never_read() -> None:
    data = _cal(
        _ev(
            "UID:d1",
            "DTSTART;VALUE=DATE:20270420",
            "SUMMARY:Plain",
            "DESCRIPTION:SECRET",
            "LOCATION:SECRET",
            "ATTENDEE:mailto:SECRET@example.com",
        )
    )
    events = parse_feed(data, date(2027, 4, 20))
    assert len(events) == 1
    assert "SECRET" not in repr(events[0])
    assert isinstance(events[0], CalendarEvent)


def test_floating_event_is_eastern() -> None:
    data = _cal(_ev("UID:f1", "DTSTART:20270413T233000", "SUMMARY:Float"))
    events = parse_feed(data, date(2027, 4, 13))
    assert [e.event_date for e in events] == [date(2027, 4, 13)]


def test_results_sorted_by_date_then_title() -> None:
    data = _cal(
        _ev("UID:o1", "DTSTART;VALUE=DATE:20270421", "SUMMARY:B"),
        _ev("UID:o2", "DTSTART;VALUE=DATE:20270420", "SUMMARY:Z"),
        _ev("UID:o3", "DTSTART;VALUE=DATE:20270420", "SUMMARY:A"),
    )
    events = parse_feed(data, date(2027, 4, 20))
    assert [e.title for e in events] == ["A", "Z", "B"]


@pytest.mark.parametrize("junk", [b"<html>", b"", b"BEGIN:VCALENDAR\r\nBROKEN"])
def test_garbage_raises_feed_invalid(junk: bytes) -> None:
    with pytest.raises(FeedInvalid):
        parse_feed(junk, date(2027, 4, 1))
    assert issubclass(FeedInvalid, ValueError)
