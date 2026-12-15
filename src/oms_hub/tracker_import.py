import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from oms_hub.repositories import CatalogRepository, LectureInput

_SECTION = re.compile(r"^(?P<subject>.+?)\s+(?P<exam>\d+)\s*$")
_SKIP_SHEETS = {
    "Instructions!",
    "GRADES",
    "EXAM SHEET EXAMPLE",
    "EXAM DATES",
}
_ALIASES = {
    "HEME": "Heme/Lymph",
    "HEME / LYMPH": "Heme/Lymph",
    "HEME/LYMPH": "Heme/Lymph",
    "NEURO": "Neuro",
    "MSK": "MSK",
    "CARDIO": "Cardio",
    "RENAL": "Renal",
    "RESP": "Resp",
    "OPP": "OPP",
    "EPC": "EPC",
    "FMHC": "FMHC",
    "BEHAVIORAL HEALTH": "Behavioral",
}
_DEFAULT_COLUMNS: tuple[int, int | None] = (1, 2)  # title, lecturer: pre-2027 layout


@dataclass(frozen=True, slots=True)
class TrackerImportResult:
    imported: int
    updated: int
    issues: int
    source_sha256: str


@dataclass(frozen=True, slots=True)
class TrackerParseIssue:
    sheet: str
    row_number: int
    message: str
    raw_values: str


@dataclass(frozen=True, slots=True)
class ParsedTracker:
    lectures: tuple[LectureInput, ...]
    issues: tuple[TrackerParseIssue, ...]
    source_sha256: str
    source_name: str


def _normalized_subject(value: str) -> str:
    key = re.sub(r"\s+", " ", value.strip().upper())
    key = re.sub(r"\s*-\s*EXAM$", "", key)
    return _ALIASES.get(key, value.strip().title())


def _cell(row: tuple[Any, ...], index: int | None) -> str:
    if index is None or index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()


def _lecture_number(value: Any) -> int | None:
    """Return the lecture number, accepting 3, 3.0 and "3" alike."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _header_columns(row: tuple[Any, ...]) -> tuple[int, int | None]:
    """Find the title and lecturer columns from a section's ``#`` row.

    The 2027 tracker has no Lecturer column; its title cell reads
    ``Title | Lecturer`` and column C is "Watched?".
    """
    headers = [_cell(row, index).lower() for index in range(len(row))]
    title = next(
        (i for i, text in enumerate(headers) if text.startswith("lecture title")),
        1,
    )
    lecturer = next(
        (i for i, text in enumerate(headers) if text == "lecturer"),
        None,
    )
    return title, lecturer


def _split_title(title: str) -> tuple[str, str]:
    if " | " not in title:
        return title, ""
    topic, lecturer = (part.strip() for part in title.rsplit(" | ", 1))
    return topic, lecturer


def _exam_dates(sheet: Any) -> dict[tuple[str, int], str]:
    result: dict[tuple[str, int], str] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        raw_date, raw_exam = row[0], row[1]
        if not raw_date or not raw_exam:
            continue
        value = raw_date.date() if isinstance(raw_date, datetime) else raw_date
        if not isinstance(value, date):
            continue
        for part in str(raw_exam).split("/"):
            match = _SECTION.match(part.strip())
            if match:
                subject = _normalized_subject(match.group("subject"))
                result[(subject, int(match.group("exam")))] = value.isoformat()
    return result


def parse_tracker(path: Path) -> ParsedTracker:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        exam_dates = (
            _exam_dates(workbook["EXAM DATES"])
            if "EXAM DATES" in workbook.sheetnames
            else {}
        )
        issues: list[TrackerParseIssue] = []
        lectures: list[LectureInput] = []

        for sheet in workbook.worksheets:
            if sheet.title in _SKIP_SHEETS:
                continue
            subject: str | None = None
            exam_number: int | None = None
            title_column, lecturer_column = _DEFAULT_COLUMNS
            for row_number, row in enumerate(
                sheet.iter_rows(values_only=True),
                start=1,
            ):
                first = _cell(row, 0)
                second = _cell(row, 1)
                section = _SECTION.match(first) if not second else None
                if section:
                    subject = _normalized_subject(section.group("subject"))
                    exam_number = int(section.group("exam"))
                    title_column, lecturer_column = _DEFAULT_COLUMNS
                    continue
                if first == "#":
                    title_column, lecturer_column = _header_columns(row)
                    continue
                if not first or subject is None or exam_number is None:
                    continue
                lecture_number = _lecture_number(row[0])
                if lecture_number is None:
                    issues.append(
                        TrackerParseIssue(
                            sheet.title,
                            row_number,
                            "ambiguous lecture number",
                            json.dumps(row[:3], default=str),
                        )
                    )
                    continue
                title = _cell(row, title_column)
                if not title:
                    issues.append(
                        TrackerParseIssue(
                            sheet.title,
                            row_number,
                            "missing lecture title",
                            json.dumps(row[:3], default=str),
                        )
                    )
                    continue
                if lecturer_column is None:
                    title, lecturer = _split_title(title)
                else:
                    lecturer = _cell(row, lecturer_column)
                if lecturer.upper() == "TBD":
                    lecturer = ""
                lectures.append(
                    LectureInput(
                        subject=subject,
                        exam_number=exam_number,
                        lecture_number=lecture_number,
                        topic=title,
                        lecturer=lecturer,
                        exam_date=exam_dates.get((subject, exam_number)),
                    )
                )

        return ParsedTracker(
            lectures=tuple(lectures),
            issues=tuple(issues),
            source_sha256=digest,
            source_name=path.name,
        )
    finally:
        workbook.close()


class TrackerImporter:
    def __init__(self, repository: CatalogRepository):
        self.repository = repository

    def import_once(self, path: Path) -> TrackerImportResult:
        parsed = parse_tracker(path)
        if self.repository.has_import_hash(parsed.source_sha256):
            raise ValueError("tracker workbook has already been imported")

        imported, updated = self.repository.commit_tracker_import(
            list(parsed.lectures),
            [
                (
                    issue.sheet,
                    issue.row_number,
                    issue.message,
                    issue.raw_values,
                )
                for issue in parsed.issues
            ],
            parsed.source_sha256,
            parsed.source_name,
        )
        return TrackerImportResult(
            imported=imported,
            updated=updated,
            issues=len(parsed.issues),
            source_sha256=parsed.source_sha256,
        )
