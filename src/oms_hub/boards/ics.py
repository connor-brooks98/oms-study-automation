"""Parse the owner's OMS-2 school calendar ICS feed into dated, classified events.

Read-only by design: only SUMMARY, UID, RECURRENCE-ID and the dates are read.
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


def _event_dates(component: Any, start: date, end: date) -> list[date]:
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
    return [d for d in dates if start <= d < end]


def _external_id(uid: str, recurrence_id: str, event_date: date, title: str) -> str:
    if uid:
        key = f"{uid}|{recurrence_id}|{event_date}"
    else:
        # Without a UID, the title keeps same-day events apart.
        key = "|".join(["", "", event_date.isoformat(), title])
    digest = hashlib.sha256(key.encode()).hexdigest()
    return "ics:" + digest[:40]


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
            rec_text = str(rec.dt) if rec is not None else ""
            for event_date in _event_dates(component, start, end):
                ext = _external_id(uid, rec_text, event_date, title)
                found[ext] = CalendarEvent(ext, title, event_date, classify(title))
                if len(found) > MAX_EVENTS:
                    raise FeedInvalid("too many events")
    except FeedInvalid:
        raise
    except Exception as exc:
        raise FeedInvalid(f"calendar feed could not be parsed ({type(exc).__name__})") from None
    return sorted(found.values(), key=lambda e: (e.event_date, e.title))
