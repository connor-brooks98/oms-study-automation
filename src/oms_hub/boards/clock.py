"""Time for the Level 1 Hub: stored in UTC, reasoned about in America/New_York."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
_UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> datetime:
    return datetime.now(UTC)


def to_utc_iso(moment: datetime) -> str:
    """``YYYY-MM-DDTHH:MM:SSZ``; a naive datetime is refused rather than guessed."""
    if moment.tzinfo is None:
        raise ValueError("timestamp must carry a time zone")
    return moment.astimezone(UTC).strftime(_UTC_FORMAT)


def parse_utc_iso(value: str) -> datetime:
    return datetime.strptime(value, _UTC_FORMAT).replace(tzinfo=UTC)


def eastern_date(utc_iso: str) -> date:
    return parse_utc_iso(utc_iso).astimezone(EASTERN).date()
