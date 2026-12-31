import os
from collections.abc import Sequence
from pathlib import Path

from oms_hub.config import Settings
from oms_hub.domain import LectureKey
from oms_hub.naming import artifact_names, group_folder_name, sanitize_filename

# Every lecture of a combined (multi-hour) lecture, in lecture order; empty when
# the lecture stands alone.
LectureGroup = Sequence[LectureKey]


def expanded_path(path: Path) -> Path:
    return Path(os.path.expandvars(str(path))).expanduser()


def _folder_name(lecture: LectureKey, group: LectureGroup) -> str:
    return group_folder_name(group) if len(group) > 1 else artifact_names(lecture).folder


def lecture_folder(settings: Settings, lecture: LectureKey, group: LectureGroup = ()) -> Path:
    """``<study root>/<Subject>/Exam N/Lecture NN - Topic``: slides and transcript live here.

    A combined lecture uses one folder, ``Lecture 22 & 23 - Topic I & II``.
    """
    study_root = expanded_path(settings.study_root)
    folder = (
        study_root
        / sanitize_filename(settings.course_folders.get(lecture.subject, lecture.subject))
        / f"Exam {lecture.exam_number}"
        / _folder_name(lecture, group)
    )
    _require_within(folder, study_root)
    return folder


def labs_folder(settings: Settings, subject: str) -> Path:
    """``<study root>/<Subject>/Labs``: one folder per lab, apart from the lectures."""
    study_root = expanded_path(settings.study_root)
    folder = (
        study_root / sanitize_filename(settings.course_folders.get(subject, subject)) / "Labs"
    )
    _require_within(folder, study_root)
    return folder


def build_slide_destination(
    settings: Settings, lecture: LectureKey, group: LectureGroup = ()
) -> Path:
    """The OMS-II copy of the cleaned slide PDF. The original upload stays in the Hub's store."""
    destination = lecture_folder(settings, lecture, group) / f"{_folder_name(lecture, group)}.pdf"
    _require_within(destination, expanded_path(settings.study_root))
    return destination


def build_transcript_destination(
    settings: Settings, lecture: LectureKey, group: LectureGroup = ()
) -> Path:
    """Each hour of a combined lecture keeps its own transcript name."""
    destination = lecture_folder(settings, lecture, group) / artifact_names(lecture).transcript
    _require_within(destination, expanded_path(settings.study_root))
    return destination


def _require_within(path: Path, root: Path) -> None:
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("artifact destination escapes its configured root")
