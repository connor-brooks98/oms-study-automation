"""Lecture files land in one folder per lecture, matching the owner's OMS-II layout.

Owner, Dec 7 2026: new folders for each subject/lecture are "where each new
cleaned lecture slide and transcript will go". The existing OMS-II folders look
like ``Renal/Exam 1/Lecture 01 - The Urinalysis.../`` holding
``Lecture 01 - ....pptx`` and ``Renal - Lecture 01 - ... - Transcript.txt``.
"""

import pytest

from oms_hub.config import Settings
from oms_hub.domain import LectureKey
from oms_hub.routing import (
    build_slide_destinations,
    build_transcript_destination,
    lecture_folder,
)

TOPIC = "The Urinalysis and Renal Function Testing"
LECTURE = LectureKey("Renal", 1, 1, TOPIC)


def _settings(tmp_path):
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        study_root=tmp_path / "OMS-II",
        icloud_staging_root=tmp_path / "icloud",
    )


def test_lecture_folder_is_subject_exam_and_lecture(tmp_path):
    folder = lecture_folder(_settings(tmp_path), LECTURE)

    assert folder == tmp_path / "OMS-II" / "Renal" / "Exam 1" / f"Lecture 01 - {TOPIC}"


def test_slides_and_transcript_share_the_lecture_folder(tmp_path):
    settings = _settings(tmp_path)
    folder = lecture_folder(settings, LECTURE)

    slides = build_slide_destinations(settings, LECTURE, ".pptx")
    transcript = build_transcript_destination(settings, LECTURE)

    assert slides.source == folder / f"Lecture 01 - {TOPIC}.pptx"
    assert slides.pdf == folder / f"Lecture 01 - {TOPIC}.pdf"
    assert transcript == folder / f"Renal - Lecture 01 - {TOPIC} - Transcript.txt"


def test_a_pdf_upload_keeps_its_original_beside_the_clean_pdf(tmp_path):
    slides = build_slide_destinations(_settings(tmp_path), LECTURE, ".PDF")

    assert slides.source.name == f"Lecture 01 - {TOPIC} - Source.pdf"
    assert slides.source.parent == slides.pdf.parent


def test_subject_with_a_slash_stays_one_folder(tmp_path):
    lecture = LectureKey("Heme/Lymph", 2, 14, "Venous Thromboembolism (VTE)")

    transcript = build_transcript_destination(_settings(tmp_path), lecture)

    assert transcript.relative_to(tmp_path / "OMS-II").parts == (
        "Heme-Lymph",
        "Exam 2",
        "Lecture 14 - Venous Thromboembolism (VTE)",
        "Heme-Lymph - Lecture 14 - Venous Thromboembolism (VTE) - Transcript.txt",
    )


@pytest.mark.parametrize("topic", ["..", "../../escape"])
def test_a_topic_cannot_leave_the_study_root(tmp_path, topic):
    folder = lecture_folder(_settings(tmp_path), LectureKey("Renal", 1, 3, topic))

    assert folder.resolve().is_relative_to((tmp_path / "OMS-II").resolve())
