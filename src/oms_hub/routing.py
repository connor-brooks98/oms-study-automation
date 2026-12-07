import os
from dataclasses import dataclass
from pathlib import Path

from oms_hub.config import Settings
from oms_hub.domain import LectureKey
from oms_hub.naming import artifact_names, sanitize_filename


@dataclass(frozen=True, slots=True)
class SlideDestinations:
    source: Path
    pdf: Path
    icloud_pdf: Path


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


def build_slide_destinations(
    settings: Settings,
    lecture: LectureKey,
    source_suffix: str = ".pptx",
) -> SlideDestinations:
    from oms_hub.document_processing.lecture_intake import SLIDE_UPLOAD_SUFFIXES

    source_suffix = source_suffix.casefold()
    if source_suffix not in SLIDE_UPLOAD_SUFFIXES:
        raise ValueError("unsupported lecture material source extension")
    if settings.icloud_staging_root is None:
        raise ValueError("iCloud staging root has not been configured")
    names = artifact_names(lecture)
    folder = lecture_folder(settings, lecture)
    cloud_root = expanded_path(settings.icloud_staging_root) / "OMS II Goodnotes Inbox"
    cloud_dir = cloud_root / sanitize_filename(lecture.subject) / f"Exam {lecture.exam_number}"
    destinations = SlideDestinations(
        source=folder
        / (Path(names.pptx).stem + (" - Source.pdf" if source_suffix == ".pdf" else source_suffix)),
        pdf=folder / names.pdf,
        icloud_pdf=cloud_dir / names.pdf,
    )
    study_root = expanded_path(settings.study_root)
    _require_within(destinations.source, study_root)
    _require_within(destinations.pdf, study_root)
    _require_within(destinations.icloud_pdf, cloud_root)
    return destinations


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
