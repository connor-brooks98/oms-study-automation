"""Parse the owner's OMS-2 school calendar ICS feed into dated, classified events.

Read-only by design: only SUMMARY, UID, STATUS, the recurrence fields and the dates are read.
Descriptions, locations and attendees are never touched. Titles are untrusted
text and are kept as plain, length-capped strings.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

MAX_FEED_BYTES = 5_000_000
MAX_TITLE_CHARS = 120
MAX_EVENTS = 2000
EASTERN = ZoneInfo("America/New_York")

_EXAM_RE = re.compile(r"\b(?:exam|quiz|osce)\b", re.IGNORECASE)
_HEAVY_RE = re.compile(r"\b(?:lab|mandatory)\b", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")


class FeedInvalid(ValueError):
    """The bytes are not a usable VCALENDAR feed."""


@dataclass(frozen=True)
class CalendarEvent:
    external_id: str
    title: str
    event_date: date
    capacity_flag: str


def classify(title: str) -> str:
    if _EXAM_RE.search(title):
        return "exam"
    if _HEAVY_RE.search(title):
        return "heavy"
    return "normal"


def _clean_title(raw: object) -> str:
    text = _SPACE_RE.sub(" ", str(raw) if raw is not None else "").strip()
    return text[:MAX_TITLE_CHARS].strip() or "(untitled)"


def _eastern_date(value: date | datetime) -> date:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=EASTERN)
        return value.astimezone(EASTERN).date()
    return value


def _event_days(component: Any, start: date, end: date) -> list[tuple[int, date]]:
    """Each date the event covers inside the window, with its place in the event (0, 1, …)."""
    dtstart = component.get("DTSTART")
    if dtstart is None:
        return []
    first = dtstart.dt
    if isinstance(first, datetime):
        dates = [_eastern_date(first)]
    else:
        last = first + timedelta(days=1)
        dtend = component.get("DTEND")
        if dtend is not None and not isinstance(dtend.dt, datetime) and dtend.dt > first:
            last = dtend.dt
        dates = [first + timedelta(days=i) for i in range((last - first).days)]
    return [(index, d) for index, d in enumerate(dates) if start <= d < end]


def _external_id(uid: str, occurrence: str, day_index: int, event_date: date, title: str) -> str:
    """A stable name for one day of one occurrence.

    With a UID, the name leaves out the date, so an event the school reschedules
    keeps its name and the owner's Keep or Dismiss still applies. ``occurrence``
    is the original start of a recurring occurrence (its RECURRENCE-ID), which a
    moved occurrence keeps; ``day_index`` tells the days of a multi-day event apart.
    """
    if uid:
        key = f"{uid}|{occurrence}|{day_index}"
    else:
        # Without a UID, the date and title keep same-day events apart.
        key = "|".join(["", "", event_date.isoformat(), title])
    digest = hashlib.sha256(key.encode()).hexdigest()
    return "ics:" + digest[:40]


def _recurring_uids(cal: Any) -> set[str]:
    """UIDs with a rule, extra dates or a moved occurrence in the feed itself.

    The expansion library gives every occurrence a RECURRENCE-ID, single events
    included; for a single event that is its own start, which moves when the
    event is rescheduled, so it is ignored.
    """
    return {
        str(c.get("UID", ""))
        for c in cal.walk("VEVENT")
        if c.get("RRULE") is not None
        or c.get("RDATE") is not None
        or c.get("RECURRENCE-ID") is not None
    }


def _is_flood(component: Any) -> bool:
    rules = component.get("RRULE")
    if rules is None:
        return False
    for rule in rules if isinstance(rules, list) else [rules]:
        freqs = rule.get("FREQ", []) if hasattr(rule, "get") else []
        if any(str(f).upper() in ("SECONDLY", "MINUTELY") for f in freqs):
            return True
    return False


def _drop_flood_components(cal: Any) -> None:
    """Skip events recurring every second or minute; no school event does."""
    cal.subcomponents = [c for c in cal.subcomponents if not _is_flood(c)]


def parse_feed(data: bytes, start: date, days: int = 21) -> list[CalendarEvent]:
    """Return events whose date falls in the half-open window [start, start + days)."""
    end = start + timedelta(days=days)
    try:
        cal = icalendar.Calendar.from_ical(data)
        if not isinstance(cal, icalendar.Calendar) or cal.name != "VCALENDAR":
            raise FeedInvalid("not a VCALENDAR")
        _drop_flood_components(cal)
        recurring = _recurring_uids(cal)
        # Plain dates are read as UTC midnight, so widen by a day on each side;
        # the per-date filter below trims the extras.
        components = recurring_ical_events.of(cal).between(
            start - timedelta(days=1), end + timedelta(days=1)
        )
        if len(components) > MAX_EVENTS:
            raise FeedInvalid("too many events")
        found: dict[str, CalendarEvent] = {}
        for component in components:
            if str(component.get("STATUS", "")).strip().upper() == "CANCELLED":
                continue
            title = _clean_title(component.get("SUMMARY"))
            uid = str(component.get("UID", ""))
            rec = component.get("RECURRENCE-ID")
            occurrence = str(rec.dt) if rec is not None and uid in recurring else ""
            for day_index, event_date in _event_days(component, start, end):
                ext = _external_id(uid, occurrence, day_index, event_date, title)
                found[ext] = CalendarEvent(ext, title, event_date, classify(title))
                if len(found) > MAX_EVENTS:
                    raise FeedInvalid("too many events")
    except FeedInvalid:
        raise
    except Exception as exc:
        raise FeedInvalid(f"calendar feed could not be parsed ({type(exc).__name__})") from None
    return sorted(found.values(), key=lambda e: (e.event_date, e.title))
