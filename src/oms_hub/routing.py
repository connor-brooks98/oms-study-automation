import os
from pathlib import Path

from oms_hub.config import Settings
from oms_hub.domain import LectureKey
from oms_hub.naming import artifact_names, sanitize_filename


def expanded_path(path: Path) -> Path:
    return Path(os.path.expandvars(str(path))).expanduser()


def lecture_folder(settings: Settings, lecture: LectureKey) -> Path:
    """``<study root>/<Subject>/Exam N/Lecture NN - Topic``: slides and transcript live here."""
    study_root = expanded_path(settings.study_root)
    folder = (
        study_root
        / sanitize_filename(lecture.subject)
        / f"Exam {lecture.exam_number}"
        / artifact_names(lecture).folder
    )
    _require_within(folder, study_root)
    return folder


def build_slide_destination(settings: Settings, lecture: LectureKey) -> Path:
    """The OMS-II copy of the cleaned slide PDF. The original upload stays in the Hub's store."""
    destination = lecture_folder(settings, lecture) / artifact_names(lecture).pdf
    _require_within(destination, expanded_path(settings.study_root))
    return destination


def build_transcript_destination(
    settings: Settings,
    lecture: LectureKey,
) -> Path:
    destination = lecture_folder(settings, lecture) / artifact_names(lecture).transcript
    _require_within(destination, expanded_path(settings.study_root))
    return destination


def _require_within(path: Path, root: Path) -> None:
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("artifact destination escapes its configured root")
