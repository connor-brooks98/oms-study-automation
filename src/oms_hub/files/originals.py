"""The uploaded PowerPoint, filed beside its PDF in the OMS-II lecture folder."""

import logging
from pathlib import Path

from sqlalchemy import select

from oms_hub.db import Database
from oms_hub.files.atomic import sha256_file, verified_atomic_copy
from oms_hub.ingestion.domain import UploadKind
from oms_hub.models import StudyRevisionModel

logger = logging.getLogger(__name__)


_POWERPOINT_SUFFIXES = {".pptx", ".ppt", ".ppsx", ".pps"}


def is_powerpoint(path: Path) -> bool:
    return path.suffix.casefold() in _POWERPOINT_SUFFIXES


def file_original(database: Database, lecture_id: int) -> Path | None:
    """Put the lecture's current PowerPoint beside its filed PDF.

    Returns its path, or None when there is no PowerPoint to file. A file there that the Hub
    did not put there is never replaced; that raises ``FileExistsError``.
    """
    with database.session() as session:
        revisions = session.scalars(
            select(StudyRevisionModel).where(
                StudyRevisionModel.lecture_id == lecture_id,
                StudyRevisionModel.kind == UploadKind.SLIDES.value,
            )
        ).all()
        current = next((row for row in revisions if row.current), None)
        if current is None or not current.canonical_derived_path:
            return None
        source, sha256 = Path(current.immutable_source_path), current.source_sha256
        filed_pdf = Path(current.canonical_derived_path)
        ours = {row.source_sha256 for row in revisions}
    if not is_powerpoint(source):
        return None
    destination = filed_pdf.with_suffix(source.suffix.casefold())
    if destination.exists():
        found = sha256_file(destination)
        if found == sha256:
            return destination
        if found not in ours:
            raise FileExistsError(f"{destination} is not the Hub's file, so it was left alone.")
    verified_atomic_copy(source, destination)
    return destination


def try_file_original(database: Database, lecture_id: int) -> None:
    """``file_original`` for the pipelines: the lecture is already filed, so only log trouble."""
    try:
        file_original(database, lecture_id)
    except OSError:
        logger.warning("The original of lecture %s was not filed", lecture_id, exc_info=True)
