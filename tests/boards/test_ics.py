from __future__ import annotations

import time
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


def test_late_utc_event_on_last_window_day_is_kept() -> None:
    # 2027-04-22T03:30Z is Apr 21 23:30 Eastern, the last day of [Apr 1, Apr 22).
    data = _cal(_ev("UID:l1", "DTSTART:20270422T033000Z", "SUMMARY:Late"))
    events = parse_feed(data, date(2027, 4, 1), days=21)
    assert [e.event_date for e in events] == [date(2027, 4, 21)]


def test_start_boundary_uses_eastern_date() -> None:
    data = _cal(
        # Apr 1 00:30 Eastern is Apr 1 04:30Z: kept.
        _ev("UID:b1", "DTSTART:20270401T043000Z", "SUMMARY:On start"),
        # Mar 31 23:30 Eastern is Apr 1 03:30Z (Apr 1 in UTC): must be excluded.
        _ev("UID:b2", "DTSTART:20270401T033000Z", "SUMMARY:Before start"),
        # Apr 1 20:00 Eastern is Apr 2 00:00Z: kept on Apr 1.
        _ev("UID:b3", "DTSTART:20270402T000000Z", "SUMMARY:Evening"),
    )
    events = parse_feed(data, date(2027, 4, 1), days=21)
    assert [(e.title, e.event_date) for e in events] == [
        ("Evening", date(2027, 4, 1)),
        ("On start", date(2027, 4, 1)),
    ]


def test_recurrence_flood_component_is_skipped() -> None:
    data = _cal(
        _ev("UID:x1", "DTSTART:20270401T000000Z", "RRULE:FREQ=SECONDLY", "SUMMARY:Flood"),
        _ev("UID:x2", "DTSTART:20270401T000000Z", "RRULE:FREQ=MINUTELY", "SUMMARY:Flood2"),
        _ev("UID:ok", "DTSTART;VALUE=DATE:20270410", "SUMMARY:Normal"),
    )
    began = time.monotonic()
    events = parse_feed(data, date(2027, 4, 1))
    assert time.monotonic() - began < 2
    assert [e.title for e in events] == ["Normal"]


def test_all_day_daily_with_count_completes_quickly() -> None:
    data = _cal(
        _ev("UID:dc", "DTSTART;VALUE=DATE:20270101", "RRULE:FREQ=DAILY;COUNT=400", "SUMMARY:D")
    )
    began = time.monotonic()
    events = parse_feed(data, date(2027, 4, 1), days=21)
    assert time.monotonic() - began < 2
    assert len(events) == 21
    assert events[0].event_date == date(2027, 4, 1)
    assert events[-1].event_date == date(2027, 4, 21)


def test_all_day_daily_unbounded_completes_quickly() -> None:
    data = _cal(_ev("UID:du", "DTSTART;VALUE=DATE:20270101", "RRULE:FREQ=DAILY", "SUMMARY:D"))
    began = time.monotonic()
    events = parse_feed(data, date(2027, 4, 1), days=21)
    assert time.monotonic() - began < 2
    assert len(events) == 21


def test_too_many_events_raises() -> None:
    evs = [
        _ev(f"UID:m{i}", "DTSTART;VALUE=DATE:20270410", f"SUMMARY:E{i}") for i in range(2001)
    ]
    with pytest.raises(FeedInvalid, match="too many events"):
        parse_feed(_cal(*evs), date(2027, 4, 1))


def test_uidless_events_do_not_collide() -> None:
    data = _cal(
        _ev("DTSTART;VALUE=DATE:20270410", "SUMMARY:A"),
        _ev("DTSTART;VALUE=DATE:20270410", "SUMMARY:B"),
    )
    events = parse_feed(data, date(2027, 4, 1))
    assert [e.title for e in events] == ["A", "B"]
    assert len({e.external_id for e in events}) == 2


def test_cancelled_events_are_skipped() -> None:
    data = _cal(
        _ev("UID:c1", "DTSTART;VALUE=DATE:20270413", "SUMMARY:Renal exam", "STATUS:CANCELLED"),
        _ev("UID:c2", "DTSTART;VALUE=DATE:20270414", "SUMMARY:Lab", "STATUS:cancelled"),
        _ev("UID:c3", "DTSTART;VALUE=DATE:20270415", "SUMMARY:Cardio exam", "STATUS:CONFIRMED"),
        _ev(
            "UID:w1",
            "DTSTART;VALUE=DATE:20270412",
            "RRULE:FREQ=WEEKLY;COUNT=3",
            "SUMMARY:Small group",
        ),
        _ev(
            "UID:w1",
            "RECURRENCE-ID;VALUE=DATE:20270419",
            "DTSTART;VALUE=DATE:20270419",
            "SUMMARY:Small group",
            "STATUS:CANCELLED",
        ),
    )
    events = parse_feed(data, date(2027, 4, 10))
    assert [(e.title, e.event_date) for e in events] == [
        ("Small group", date(2027, 4, 12)),
        ("Cardio exam", date(2027, 4, 15)),
        ("Small group", date(2027, 4, 26)),
    ]


def _ids(data: bytes, start: date) -> list[str]:
    return [e.external_id for e in parse_feed(data, start)]


def test_rescheduled_event_keeps_its_id() -> None:
    before = _cal(_ev("UID:s1", "DTSTART:20270412T140000Z", "SUMMARY:Renal exam"))
    after = _cal(_ev("UID:s1", "DTSTART:20270415T140000Z", "SUMMARY:Renal exam"))
    assert _ids(before, date(2027, 4, 10)) == _ids(after, date(2027, 4, 10))


def test_rescheduled_multiday_event_keeps_one_id_per_day_of_the_event() -> None:
    before = _cal(
        _ev("UID:m1", "DTSTART;VALUE=DATE:20270420", "DTEND;VALUE=DATE:20270423", "SUMMARY:Block")
    )
    after = _cal(
        _ev("UID:m1", "DTSTART;VALUE=DATE:20270426", "DTEND;VALUE=DATE:20270429", "SUMMARY:Block")
    )
    ids = _ids(before, date(2027, 4, 15))
    assert len(set(ids)) == 3
    assert _ids(after, date(2027, 4, 15)) == ids
    # A window that starts mid-event still names each day by its place in the event.
    assert _ids(before, date(2027, 4, 21)) == ids[1:]


def test_moved_recurring_occurrence_keeps_its_id() -> None:
    weekly = _ev(
        "UID:r1",
        "DTSTART;VALUE=DATE:20270405",
        "DTEND;VALUE=DATE:20270406",
        "RRULE:FREQ=WEEKLY;COUNT=3",
        "SUMMARY:Lab",
    )
    moved = _ev(
        "UID:r1",
        "RECURRENCE-ID;VALUE=DATE:20270412",
        "DTSTART;VALUE=DATE:20270414",
        "DTEND;VALUE=DATE:20270415",
        "SUMMARY:Lab",
    )
    before = parse_feed(_cal(weekly), date(2027, 4, 1))
    after = parse_feed(_cal(weekly, moved), date(2027, 4, 1))
    assert len({e.external_id for e in before}) == 3
    assert [e.external_id for e in after] == [e.external_id for e in before]
    assert [e.event_date for e in after] == [date(2027, 4, 5), date(2027, 4, 14), date(2027, 4, 19)]
