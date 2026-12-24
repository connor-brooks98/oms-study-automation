"""Which lectures School Scout should look for on Panopto right now.

Owner, December 24, 2026: "start to check panopto 40 min after the lecture time is finished
every 20 min for the video and transcript". A cron job runs this first and starts the
assistant only when a lecture is due, so a quiet check costs nothing.
"""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

import icalendar
import recurring_ical_events

from oms_hub.boards.clock import EASTERN

WAIT = timedelta(minutes=40)
# A transcript that never came the same day is looked for once each morning, this many days.
LATER_DAYS = 7
# The day's first check, at 9:10, comes before any lecture of that day is due.
MORNING = (time(9, 0), time(9, 30))

# The school's course names, and the tracker's.
COURSES = {
    "repro/gu": "repro",
    "repro": "repro",
    "integ": "integ",
    "endo": "endo",
    "gastro": "gastro",
    "beh med": "behavioral",
    "epc iv": "epc",
    "opp iv": "opp",
    "fmhc iii": "fmhc",
}
# "1K. Repro/GU: Review of Reproductive Anatomy | Lecturer". The dot is sometimes a colon, or
# missing, so the course name has to be a known one.
_TITLE = re.compile(r"\s*(\d+)[A-Za-z]{0,3}\s*[.:\s]\s*([^:|]+?)\s*:")


@dataclass(frozen=True)
class ClassTime:
    subject: str
    number: int
    start: datetime
    end: datetime


def class_times(calendar: bytes, now: datetime) -> list[ClassTime]:
    """The numbered lectures of today and the days that are still looked for."""
    first = (now.astimezone(EASTERN) - timedelta(days=LATER_DAYS)).date()
    last = now.astimezone(EASTERN).date() + timedelta(days=1)
    cal = icalendar.Calendar.from_ical(calendar)
    found = []
    for event in recurring_ical_events.of(cal).between(first, last):
        title = _TITLE.match(str(event.get("SUMMARY", "")))
        subject = COURSES.get(" ".join(title[2].casefold().split())) if title else None
        start, end = event.get("DTSTART"), event.get("DTEND")
        if title is None or subject is None or start is None or end is None:
            continue
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if isinstance(start.dt, datetime) and isinstance(end.dt, datetime):
            found.append(ClassTime(subject, int(title[1]), _local(start.dt), _local(end.dt)))
    return found


def _local(value: datetime) -> datetime:
    return (value if value.tzinfo else value.replace(tzinfo=EASTERN)).astimezone(EASTERN)


def due(
    times: Iterable[ClassTime], lectures: Iterable[Mapping[str, Any]], now: datetime
) -> list[dict[str, Any]]:
    """Lectures without a transcript whose recording may be up. ``lectures`` as list_lectures."""
    now = now.astimezone(EASTERN)
    morning = MORNING[0] <= now.time() < MORNING[1]
    wanted = {
        (str(row["subject"]).casefold(), row["lecture"]): row
        for row in lectures
        if row["transcript"] == "missing"
    }
    # A lecture given in several sessions counts from its last one so far.
    latest: dict[tuple[str, int], ClassTime] = {}
    for given in times:
        key = (given.subject, given.number)
        if given.end + WAIT <= now and (key not in latest or given.end > latest[key].end):
            latest[key] = given
    found = []
    for key, given in sorted(latest.items(), key=lambda pair: pair[1].start):
        days = (now.date() - given.start.date()).days
        if key not in wanted or days > LATER_DAYS or (days and not morning):
            continue
        row = wanted[key]
        found.append(
            {
                "lecture_id": row["lecture_id"],
                "subject": row["subject"],
                "lecture": row["lecture"],
                "title": row["title"],
                "lecturer": row["lecturer"],
                "given": f"{given.start:%Y-%m-%d %H:%M} to {given.end:%H:%M}",
                # Say so once, the morning after, and once more when the looking stops.
                "tell_connor_if_missing": days in (1, LATER_DAYS),
            }
        )
    return found


def report(rows: list[dict[str, Any]]) -> str:
    """What the cron job prints. Its last line keeps the assistant asleep when nothing is due."""
    if not rows:
        return json.dumps({"wakeAgent": False})
    return "\n".join(["Lectures to look for on Panopto now:", *map(json.dumps, rows)])
