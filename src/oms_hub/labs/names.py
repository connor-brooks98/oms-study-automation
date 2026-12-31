"""Which lab a downloaded PowerPoint belongs to, read from its file name."""

import re

from oms_hub.naming import sanitize_filename

_LAB = re.compile(r"\blab(?:oratory)?[\s#:.\-–]*0*(\d{1,2})(?!\d)", re.IGNORECASE)
_COPY = re.compile(r"\s*\(\d+\)$")
# The term the school adds to its files: "F26", "SP 27", "Spring 2027".
_TERM = re.compile(r"(?:^|[\s\-–]+)(?:F|FA|S|SP|Fall|Spring)\s?(?:20)?\d{2}$", re.IGNORECASE)
# "Clinical Prep 1 (Head and Neck)- Lab.pptx": the ending says nothing new.
_LAB_ENDING = re.compile(r"\s*[\-–]\s*Lab(?:\s*\d{1,2})?$", re.IGNORECASE)
_EDGES = " -–:.,"


def read_lab_name(filename: str) -> tuple[int | None, str]:
    """``LAB 9_ Clinical Prep 1 F26 (2).pptx`` is lab 9, "Clinical Prep 1"."""
    stem = re.sub(r"\.[A-Za-z]{3,4}$", "", filename.replace("\\", "/").rsplit("/", 1)[-1])
    # A browser saves the school's ":" as "_".
    text = " ".join(stem.replace("_", " ").split())
    text = _TERM.sub("", _COPY.sub("", text))
    match = _LAB.search(text)
    if match is None:
        return None, text.strip(_EDGES)[:200]
    after = _LAB_ENDING.sub("", text[match.end() :]).strip(_EDGES)
    before = text[: match.start()].strip(_EDGES)
    return int(match.group(1)), (after or before)[:200]


def lab_name(number: int | None, title: str) -> str:
    """The name of the lab's folder and files, in the style of the lecture folders."""
    topic = sanitize_filename(title)
    if number is None:
        return topic
    return f"Lab {number:02d} - {topic}" if topic else f"Lab {number:02d}"
