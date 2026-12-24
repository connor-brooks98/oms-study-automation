"""The owner's running lists of the AnKing notes that the search found for each lecture.

One Markdown file per exam in the owner's Obsidian vault, in the layout of the fall lists:
``Lecture 40:``, a line ``nid:1,2,3`` that Anki can search as it is, and a blank line.
Only one lecture's ``nid:`` line is ever changed, and IDs are only added to it.
"""

import os
import re
import uuid
from collections.abc import Sequence
from pathlib import Path

_HEADING = re.compile(r"\W*lectures?\s+(\d+(?:(?:\s|&|,|\band\b)+\d+)*)\W*", re.I)


def nid_search(note_ids: Sequence[int]) -> str:
    return "nid:" + ",".join(map(str, note_ids))


def list_file(folder: Path, courses: Sequence[str], exam: int) -> Path:
    """The exam's list, whatever the owner named it, or where a new one goes.

    ``courses`` are the names the course folder may have; the last one names a new folder.
    """
    course = next((name for name in courses if (folder / name).is_dir()), courses[-1])
    home = folder / course / f"Exam {exam}"
    found = sorted(path for path in home.glob("*.md") if "smart search" in path.name.casefold())
    return found[0] if found else home / f"{course} Exam {exam} Anki Smart Search.md"


def add_to_list(path: Path, lectures: Sequence[int], note_ids: Sequence[int]) -> None:
    text = path.read_bytes().decode("utf-8") if path.is_file() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".write-{uuid.uuid4().hex}.tmp"
    try:
        temporary.write_bytes(with_note_ids(text, lectures, note_ids).encode())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def with_note_ids(text: str, lectures: Sequence[int], note_ids: Sequence[int]) -> str:
    """``text`` with the lecture's IDs added; lectures stay in order."""
    lines = text.splitlines(keepends=True)
    end = "\r\n" if "\r\n" in text else "\n"
    later = len(lines)
    for place, line in enumerate(lines):
        heading = _HEADING.fullmatch(line.strip())
        if heading is None:
            continue
        numbers = [int(number) for number in re.findall(r"\d+", heading[1])]
        if numbers == list(lectures):
            return "".join(_filled(lines, place + 1, note_ids, end))
        if numbers[0] > lectures[0]:
            later = min(later, place)
    entry = f"Lecture {' & '.join(map(str, lectures))}:{end}{nid_search(note_ids)}{end}{end}"
    before = "".join(lines[:later])
    if before and not before.endswith("\n"):
        before += end
    if before and before.splitlines()[-1].strip():
        before += end
    return before + entry + "".join(lines[later:])


def _filled(lines: list[str], start: int, note_ids: Sequence[int], end: str) -> list[str]:
    place = next((n for n in range(start, len(lines)) if lines[n].strip()), len(lines))
    if place < len(lines) and lines[place].strip().casefold().startswith("nid:"):
        old = lines[place].rstrip()
        listed = set(re.findall(r"\d+", old))
        new = [str(note_id) for note_id in note_ids if str(note_id) not in listed]
        if new:
            lines[place] = ",".join([old.rstrip(","), *new]) + end
        return lines
    if not lines[start - 1].endswith("\n"):
        lines[start - 1] += end
    return [*lines[:start], nid_search(note_ids) + end, *lines[start:]]
