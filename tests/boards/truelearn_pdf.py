"""Synthetic TrueLearn-style reports: the real layout, with invented text in place of stems."""

import textwrap

import pymupdf

COLUMNS = {"number": 45.0, "stem": 60.0, "avg": 182.8, "result": 218.2, "answer": 258.9}
CATEGORY, TOPIC = 337.6, 427.2
HEADINGS = (
    (45.0, 0, "#"),
    (105.2, 0, "Stem"),
    (185.4, 0, "Natl."),
    (186.1, 1, "Avg."),
    (219.9, 0, "Result"),
    (274.3, 0, "Selected"),
    (270.9, 1, "Answer(s)"),
    (262.7, 2, "(First -> Final)"),
    (357.7, 0, "Category"),
    (476.5, 0, "Topic"),
)
CATEGORY_TEXT = "Application of Knowledge for Osteopathic Medical Practice"
STEM_TEXT = "SECRET STEM about a 1 year history 3- month course..."


def report_pdf(
    rows: list[tuple[str, str]],
    *,
    title: str = "Cardio path quiz",
    generated: str = "Dec 23, 2026, 10:25 AM",
    total: int | None = None,
    repeat_headings: bool = True,
) -> bytes:
    """``rows`` holds ``(result, topic)``; numbering starts at 1."""
    document = pymupdf.open()
    page = document.new_page(width=595.28, height=841.89)

    def write(x: float, y: float, text: str, size: float = 8) -> None:
        page.insert_text((x, y), text, fontsize=size, fontname="helv")

    write(40, 55, title, 18)
    write(40, 80, "Exam Period Sep 18, 2026 to Jul 31, 2027", 10)
    write(40, 92, "COMLEX Level 1", 10)
    write(40, 104, "Completion Date: Sep 23, 2026", 10)
    write(40, 116, f"Report generated: {generated}", 10)
    write(222, 143, "Questions Answered")
    count = total if total is not None else len(rows)
    write(222, 163, f"{count}/{count}", 16)

    def headings(top: float) -> float:
        for x, line, text in HEADINGS:
            write(x, top + line * 11.7, text, 10)
        return top + 38

    y = headings(230)
    for number, (result, topic) in enumerate(rows, start=1):
        cells = [
            (COLUMNS["number"], [str(number)]),
            (COLUMNS["stem"], textwrap.wrap(STEM_TEXT, 24)),
            (COLUMNS["avg"], ["54.2%"]),
            (COLUMNS["result"], [result]),
            (COLUMNS["answer"], [] if result == "Unanswered" else ["D"]),
            (CATEGORY, textwrap.wrap(CATEGORY_TEXT, 18)),
            (TOPIC, textwrap.wrap(topic, 28)),
        ]
        height = max(len(lines) for _, lines in cells) * 9.4
        if y + height > 800:
            page = document.new_page(width=595.28, height=841.89)
            y = headings(50) if repeat_headings else 50
        for x, lines in cells:
            for index, line in enumerate(lines):
                write(x, y + index * 9.4, line)
        y += height + 5
    data: bytes = document.tobytes()
    document.close()
    return data
