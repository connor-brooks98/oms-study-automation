"""Read the topics of missed questions from a TrueLearn PDF test report.

The report has no question IDs; each question's topic is what identifies it.
Question stems and answers are TrueLearn's copyrighted content: they are never
returned from here, stored or logged.
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, NamedTuple

import pymupdf

MAX_REPORT_BYTES = 10 * 1024 * 1024
MAX_PAGES = 60
# Words closer than this belong to the same cell line; columns are further apart.
_WORD_GAP = 4.0
_SAME_LINE = 2.0
# The last part of a topic names the kind of question, not the subject.
_TASKS = frozenset({"diagnose", "other", "treat", "treatment", "manage", "management", "mechanism"})
_DATE = re.compile(r"Completion Date:\s*([A-Z][a-z]{2} \d{1,2}, \d{4})")
_ANSWERED = re.compile(r"Questions Answered\s+(\d+)\s*/\s*(\d+)")


class ReportUnreadable(ValueError):
    """The file is not a TrueLearn report this parser can read completely."""


class _Word(NamedTuple):
    page: int
    x0: float
    y0: float
    x1: float
    text: str


@dataclass(frozen=True)
class ReportQuestion:
    number: int
    result: Literal["correct", "incorrect", "unanswered"]
    national_average: float | None
    topic: str


@dataclass(frozen=True)
class TrueLearnReport:
    title: str
    completed_on: str | None
    questions: tuple[ReportQuestion, ...]

    @property
    def missed(self) -> tuple[ReportQuestion, ...]:
        return tuple(question for question in self.questions if question.result == "incorrect")

    @property
    def fingerprint(self) -> str:
        """The same for every download of one test, whatever its "Report generated" time."""
        rows = "\n".join(f"{q.number}|{q.result}|{q.topic}" for q in self.questions)
        body = f"{self.title}\n{self.completed_on or ''}\n{rows}"
        return hashlib.sha256(body.encode()).hexdigest()


def search_text(topic: str) -> str:
    """The topic without its question type: ``A / B / Diagnose`` → ``A / B``."""
    parts = [part.strip() for part in topic.split(" / ") if part.strip()]
    if len(parts) > 2 or (len(parts) == 2 and parts[-1].casefold() in _TASKS):
        parts = parts[:-1]
    return " / ".join(parts)


def is_broad(query: str) -> bool:
    """A lone subject such as ``Atherosclerosis`` says nothing about what was missed."""
    return " / " not in query


def parse_report(data: bytes) -> TrueLearnReport:
    if not data.startswith(b"%PDF-"):
        raise ReportUnreadable("That file is not a PDF.")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as document:  # type: ignore[no-untyped-call]
            if document.needs_pass:
                raise ReportUnreadable("That PDF is password protected.")
            if document.page_count > MAX_PAGES:
                raise ReportUnreadable(f"That PDF has more than {MAX_PAGES} pages.")
            pages = [page.get_text() for page in document]
            words = [
                _Word(number, word[0], word[1], word[2], word[4])
                for number, page in enumerate(document)
                for word in page.get_text("words")
            ]
    except ReportUnreadable:
        raise
    except (RuntimeError, ValueError) as error:
        raise ReportUnreadable("That PDF could not be opened.") from error
    text = "\n".join(pages)
    questions = _questions(words)
    _check_complete(text, questions)
    completed = _DATE.search(text)
    return TrueLearnReport(
        title=_title(words),
        completed_on=_iso_date(completed.group(1)) if completed else None,
        questions=questions,
    )


def _iso_date(value: str) -> str | None:
    try:
        return datetime.strptime(value, "%b %d, %Y").date().isoformat()
    except ValueError:
        return None


def _title(words: list[_Word]) -> str:
    """Everything above the "Exam Period" or "COMLEX" line on the first page."""
    first = [word for word in words if word.page == 0]
    ends = [word.y0 for word in first if word.text in {"Exam", "COMLEX", "Completion"}]
    top = [word for word in first if ends and word.y0 < min(ends) - _SAME_LINE]
    return _joined(top)[:200] or "TrueLearn test"


@dataclass(frozen=True)
class _Header:
    page: int
    top: float
    bottom: float
    centers: dict[str, float]


def _header(words: list[_Word], page: int) -> _Header | None:
    """The question table's heading row on this page, if it has one."""
    on_page = [word for word in words if word.page == page]
    for hash_mark in (word for word in on_page if word.text == "#"):
        row = [word for word in on_page if abs(word.y0 - hash_mark.y0) < _SAME_LINE]
        names = {word.text: (word.x0 + word.x1) / 2 for word in row}
        if {"Stem", "Natl.", "Result", "Selected", "Category", "Topic"} <= names.keys():
            below = [
                word.y0
                for word in on_page
                if word.text in {"Avg.", "Answer(s)", "Final)"}
                and 0 <= word.y0 - hash_mark.y0 < 40
            ]
            return _Header(
                page, hash_mark.y0, max([hash_mark.y0, *below]) + _SAME_LINE, names
            )
    return None


def _column_left(starts: list[_Word], low: float, high: float) -> float:
    """Where a column's cells begin: the commonest line start between two heading centers."""
    counts = Counter(round(word.x0, 1) for word in starts if low < word.x0 < high)
    if not counts:
        raise ReportUnreadable("The question table in that PDF could not be read.")
    return counts.most_common(1)[0][0]


def _line_starts(words: list[_Word]) -> list[_Word]:
    starts = []
    ordered = sorted(words, key=lambda word: (word.page, round(word.y0, 1), word.x0))
    for index, word in enumerate(ordered):
        before = ordered[index - 1] if index else None
        if (
            before is None
            or before.page != word.page
            or abs(before.y0 - word.y0) > _SAME_LINE
            or word.x0 - before.x1 > _WORD_GAP
        ):
            starts.append(word)
    return starts


def _questions(words: list[_Word]) -> tuple[ReportQuestion, ...]:
    headers = {
        header.page: header
        for page in sorted({word.page for word in words})
        if (header := _header(words, page)) is not None
    }
    if not headers:
        raise ReportUnreadable(
            "No question table found. Use TrueLearn's downloaded PDF report of a finished test."
        )
    first = headers[min(headers)]
    # Later pages may or may not repeat the headings; everything after them is table.
    body = [
        word
        for word in words
        if word.page >= first.page
        and (word.page not in headers or word.y0 > headers[word.page].bottom)
    ]
    centers = first.centers
    starts = _line_starts(body)
    average = _column_left(starts, centers["Stem"], centers["Natl."])
    result = _column_left(starts, centers["Natl."], centers["Result"])
    selected = _column_left(starts, centers["Result"], centers["Selected"])
    topic = _column_left(starts, centers["Category"], centers["Topic"])

    def in_column(word: _Word, left: float, right: float) -> bool:
        return left - 1 <= word.x0 < right - 1

    results = [
        word
        for word in body
        if in_column(word, result, selected)
        and word.text.casefold() in {"correct", "incorrect", "unanswered", "omitted"}
    ]
    anchors: list[tuple[_Word, _Word]] = []
    for word in results:
        numbers = [
            other
            for other in body
            if other.page == word.page
            and abs(other.y0 - word.y0) < _SAME_LINE
            and other.x0 < centers["Stem"]
            and other.text.isdigit()
        ]
        if numbers:
            anchors.append((min(numbers, key=lambda item: item.x0), word))
    anchors.sort(key=lambda pair: (pair[1].page, pair[1].y0))

    questions = []
    for index, (number, outcome) in enumerate(anchors):
        start = (outcome.page, outcome.y0 - _SAME_LINE)
        end = (
            (anchors[index + 1][1].page, anchors[index + 1][1].y0 - _SAME_LINE)
            if index + 1 < len(anchors)
            else (10**6, 0.0)
        )
        row = [word for word in body if start <= (word.page, word.y0) < end]
        averages = [
            word.text.rstrip("%")
            for word in row
            if in_column(word, average, result) and re.fullmatch(r"\d+(\.\d+)?%", word.text)
        ]
        outcome_text = outcome.text.casefold()
        questions.append(
            ReportQuestion(
                number=int(number.text),
                result="correct"
                if outcome_text == "correct"
                else "incorrect"
                if outcome_text == "incorrect"
                else "unanswered",
                national_average=float(averages[0]) if averages else None,
                topic=_joined([word for word in row if word.x0 >= topic - 1])[:300],
            )
        )
    return tuple(questions)


def _joined(words: list[_Word]) -> str:
    """Words in reading order; a line broken after a hyphen is joined without a space."""
    text = ""
    line: tuple[int, float] | None = None
    for word in sorted(words, key=lambda item: (item.page, round(item.y0), item.x0)):
        here = (word.page, word.y0)
        new_line = line is not None and (
            here[0] != line[0] or abs(here[1] - line[1]) > _SAME_LINE
        )
        glue = "" if not text or (new_line and re.search(r"\w-$", text)) else " "
        text += glue + word.text
        line = here
    return text.strip()


def _check_complete(text: str, questions: tuple[ReportQuestion, ...]) -> None:
    """Refuse a partial read rather than quietly dropping misses."""
    numbers = [question.number for question in questions]
    if not questions or numbers != list(range(1, len(numbers) + 1)):
        raise ReportUnreadable("Some questions in that report could not be read.")
    if any(not question.topic for question in questions):
        raise ReportUnreadable("Some topics in that report could not be read.")
    stated = _ANSWERED.search(text)
    if stated and int(stated.group(2)) != len(questions):
        raise ReportUnreadable(
            f"The report lists {stated.group(2)} questions, but only {len(questions)} "
            "could be read."
        )
