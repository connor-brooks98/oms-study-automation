import re
from collections.abc import Sequence
from dataclasses import dataclass

from oms_hub.domain import LectureKey

_SEPARATOR = re.compile(r'[:|"]+')
_JOINER = re.compile(r"[/\\]+")
_REMOVE = re.compile(r"[<>?*]+")
_SPACE = re.compile(r"\s+")
_WINDOWS_RESERVED = re.compile(
    r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ArtifactNames:
    folder: str
    transcript: str


def sanitize_filename(value: str) -> str:
    cleaned = _SEPARATOR.sub(" - ", value)
    cleaned = _JOINER.sub("-", cleaned)
    cleaned = _REMOVE.sub("", cleaned)
    cleaned = _SPACE.sub(" ", cleaned).strip(" .-")
    return f"_{cleaned}" if _WINDOWS_RESERVED.match(cleaned) else cleaned


def _number(value: int) -> str:
    return f"{value:02d}" if value < 100 else f"{value:03d}"


def display_title(key: LectureKey) -> str:
    return f"Lecture {_number(key.lecture_number)}: {key.topic.strip()}"


def artifact_names(key: LectureKey) -> ArtifactNames:
    """Names in the owner's OMS-II layout, one folder per lecture.

    ``Renal/Exam 1/Lecture 01 - Topic/`` holds the cleaned ``Lecture 01 - Topic.pdf``
    and ``Renal - Lecture 01 - Topic - Transcript.txt``.
    """
    number = _number(key.lecture_number)
    topic = sanitize_filename(key.topic)
    stem = f"Lecture {number} - {topic}" if topic else f"Lecture {number}"
    return ArtifactNames(
        folder=stem,
        transcript=f"{sanitize_filename(key.subject)} - {stem} - Transcript.txt",
    )


def _join(parts: Sequence[str]) -> str:
    """``A``, ``A & B``, ``A, B & C``."""
    if len(parts) < 2:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " & " + parts[-1]


def combined_topic(topics: Sequence[str]) -> str:
    """One title for a lecture given over several hours.

    Shared leading words are written once: "Chronic Kidney Disease I" and
    "Chronic Kidney Disease II" become "Chronic Kidney Disease I & II".
    """
    words = [topic.split() for topic in topics]
    if len({tuple(item) for item in words}) == 1:
        return " ".join(words[0])
    shared = 0
    while all(len(item) > shared for item in words) and len({item[shared] for item in words}) == 1:
        shared += 1
    remainders = [" ".join(item[shared:]) for item in words]
    if shared and all(remainders):
        return " ".join(words[0][:shared]) + " " + _join(remainders)
    return _join([" ".join(item) for item in words])


def _group_numbers(keys: Sequence[LectureKey]) -> str:
    return _join([_number(key.lecture_number) for key in keys])


def group_folder_name(keys: Sequence[LectureKey]) -> str:
    """``Lecture 22 & 23 - Chronic Kidney Disease I & II``, as the owner named them."""
    topic = sanitize_filename(combined_topic([key.topic for key in keys]))
    numbers = _group_numbers(keys)
    return f"Lecture {numbers} - {topic}" if topic else f"Lecture {numbers}"


def group_display_title(keys: Sequence[LectureKey]) -> str:
    if len(keys) == 1:
        return display_title(keys[0])
    return f"Lectures {_group_numbers(keys)}: {combined_topic([key.topic for key in keys])}"
