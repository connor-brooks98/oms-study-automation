import pytest

from oms_hub.boards.truelearn_report import (
    ReportUnreadable,
    is_broad,
    parse_report,
    search_text,
)
from tests.boards.truelearn_pdf import report_pdf

PERICARDITIS = (
    "Peri-infarction Pericarditis / Pleuritic Chest Pain After Myocardial Infarction / Diagnose"
)
ROWS = [
    ("Correct", "Atherosclerosis / Initial Step In Process Of Atheroma Formation / Other"),
    ("Incorrect", PERICARDITIS),
    ("Unanswered", "Atherosclerosis / Coronary Collateral Circulation / Other"),
]


def test_reads_every_topic_and_which_were_missed():
    report = parse_report(report_pdf(ROWS))

    assert report.title == "Cardio path quiz"
    assert report.completed_on == "2026-09-23"
    assert [(q.number, q.result, q.topic) for q in report.questions] == [
        (index, result.casefold(), topic) for index, (result, topic) in enumerate(ROWS, start=1)
    ]
    assert [(q.number, q.national_average) for q in report.missed] == [(2, 54.2)]


@pytest.mark.parametrize("repeat_headings", [True, False])
def test_reads_a_long_report_across_pages(repeat_headings):
    rows = [
        ("Correct" if number % 4 else "Incorrect", f"Subject {number} / Detail {number} / Other")
        for number in range(1, 181)
    ]
    report = parse_report(report_pdf(rows, repeat_headings=repeat_headings))

    assert [q.topic for q in report.questions] == [topic for _, topic in rows]
    assert len(report.missed) == 45


def test_no_stem_text_is_returned():
    assert "SECRET" not in repr(parse_report(report_pdf(ROWS)))


def test_the_same_test_downloaded_twice_has_one_fingerprint():
    first = parse_report(report_pdf(ROWS))
    later = parse_report(report_pdf(ROWS, generated="Jan 2, 2027, 8:00 AM"))
    other = parse_report(report_pdf(ROWS[:2]))
    assert first.fingerprint == later.fingerprint != other.fingerprint


def test_a_partial_read_is_refused():
    with pytest.raises(ReportUnreadable, match="lists 9 questions, but only 3"):
        parse_report(report_pdf(ROWS, total=9))


@pytest.mark.parametrize("data", [b"", b"hello", b"%PDF-1.7 broken"])
def test_other_files_are_refused(data):
    with pytest.raises(ReportUnreadable):
        parse_report(data)


def test_a_pdf_without_the_question_table_is_refused():
    with pytest.raises(ReportUnreadable):
        parse_report(report_pdf([]))


@pytest.mark.parametrize(
    ("topic", "query", "broad"),
    [
        (PERICARDITIS, PERICARDITIS.removesuffix(" / Diagnose"), False),
        ("Atherosclerosis / Other", "Atherosclerosis", True),
        ("Atherosclerosis", "Atherosclerosis", True),
        ("Acute Tubular Necrosis / Muddy Brown Casts", None, False),
    ],
)
def test_search_text_drops_only_the_question_type(topic, query, broad):
    assert search_text(topic) == (query or topic)
    assert is_broad(search_text(topic)) is broad
