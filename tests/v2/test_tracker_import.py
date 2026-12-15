from datetime import datetime

from openpyxl import Workbook

from oms_hub.tracker_import import parse_tracker


def _workbook(tmp_path, rows_by_sheet, exam_dates=()):
    workbook = Workbook()
    dates = workbook.active
    dates.title = "EXAM DATES"
    dates.append(["DATE:", "BLOCK EXAM:"])
    for row in exam_dates:
        dates.append(list(row))
    for title, rows in rows_by_sheet.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(list(row))
    path = tmp_path / "tracker.xlsx"
    workbook.save(path)
    return path


def test_2027_layout_splits_lecturer_and_accepts_decimal_numbers(tmp_path):
    path = _workbook(
        tmp_path,
        {
            "repro 1  endo 1": [
                ("REPRO 1",),
                ("#", "Lecture Title / Lecturer", "Watched?", "Second Pass "),
                (1.0, "Review of Reproductive Anatomy | Jennifer Hotzman, PhD", "YES"),
                (2.0, "Scrotal Conditions | TBD"),
                (3.0, "Repro/GU: Pharmacology of BPH | Kali Weaver, PharmD"),
                ("Behavioral Health 1",),
                ("#", "Lecture Title", "Watched?"),
                (4, " Stress | Drs. Sayed and Ranson", "Yes"),
                ("FMHC 1",),
                ("#", "Lecture Title", "Watched?"),
                ("5", "Untitled lecturer"),
            ]
        },
        exam_dates=[
            (datetime(2027, 1, 20), "repro 1 / behavioral 1 / fmhc 1"),
        ],
    )

    parsed = parse_tracker(path)

    assert parsed.issues == ()
    assert [
        (
            lecture.subject,
            lecture.exam_number,
            lecture.lecture_number,
            lecture.topic,
            lecture.lecturer,
            lecture.exam_date,
        )
        for lecture in parsed.lectures
    ] == [
        ("Repro", 1, 1, "Review of Reproductive Anatomy", "Jennifer Hotzman, PhD", "2027-01-20"),
        ("Repro", 1, 2, "Scrotal Conditions", "", "2027-01-20"),
        ("Repro", 1, 3, "Repro/GU: Pharmacology of BPH", "Kali Weaver, PharmD", "2027-01-20"),
        ("Behavioral", 1, 4, "Stress", "Drs. Sayed and Ranson", "2027-01-20"),
        ("FMHC", 1, 5, "Untitled lecturer", "", "2027-01-20"),
    ]


def test_layout_with_lecturer_column_reads_it_and_keeps_pipes(tmp_path):
    path = _workbook(
        tmp_path,
        {
            "neuro 1": [
                ("NEURO - Exam 1",),
                ("#", "Lecture Title", "Lecturer", "Watched?"),
                (1, "Motor Control | Part A", "Stan Kunigelis", "Yes"),
                (2.5, "Half lecture", "Ben Pisarz"),
            ]
        },
    )

    parsed = parse_tracker(path)

    assert [
        (lecture.subject, lecture.lecture_number, lecture.topic, lecture.lecturer)
        for lecture in parsed.lectures
    ] == [("Neuro", 1, "Motor Control | Part A", "Stan Kunigelis")]
    assert [issue.message for issue in parsed.issues] == ["ambiguous lecture number"]


def test_layout_without_header_row_defaults_to_lecturer_in_column_c(tmp_path):
    path = _workbook(
        tmp_path,
        {"cardio 2": [("CARDIO 2",), (7, "Heart Failure", "Jane Doe")]},
    )

    parsed = parse_tracker(path)

    assert [(lecture.topic, lecture.lecturer) for lecture in parsed.lectures] == [
        ("Heart Failure", "Jane Doe")
    ]
