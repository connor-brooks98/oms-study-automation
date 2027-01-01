"""Two running lists: whose slides and whose transcript are filed in the OMS-II folder.

Owner, December 31, 2026: a lecture is checked off only once its cleaned file is in the
OMS-II iCloud folder, slides and transcripts each on their own list. So every filed file
is looked for again, by name and size only: opening it would make iCloud download it.
"""

from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import select

from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.domain import V2StepName
from oms_hub.ingestion.domain import UploadKind
from oms_hub.lecture_groups import lecture_key
from oms_hub.models import LectureModel, StudyRevisionModel
from oms_hub.naming import group_display_title
from oms_hub.routing import expanded_path


class Filed(StrEnum):
    FILED = "filed"
    MISSING = "missing"
    # Study Hub filed it, and it is no longer there. Never fetched again by itself:
    # the owner may have moved or renamed it on purpose.
    GONE = "gone"
    CHANGED = "changed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class FiledRow:
    lecture_id: int
    subject: str
    exam_number: int
    lecture_number: int
    title: str
    state: Filed


def file_state(filed: Path, stored: Path | None, study_root: Path) -> Filed:
    """Whether a filed copy is still in place, told without opening it."""
    try:
        # An unreadable or absent folder says nothing about the file.
        next(study_root.iterdir(), None)
        try:
            size = filed.stat().st_size
        except FileNotFoundError:
            # Older macOS keeps a file that is only in iCloud as ".name.icloud".
            waiting = filed.with_name(f".{filed.name}.icloud")
            return Filed.FILED if waiting.exists() else Filed.GONE
        if stored is not None and stored.is_file() and stored.stat().st_size != size:
            return Filed.CHANGED
    except OSError:
        return Filed.UNKNOWN
    return Filed.FILED


def filed_lists(database: Database, settings: Settings) -> dict[UploadKind, list[FiledRow]]:
    """Every lecture on each list. A combined lecture has one set of slides, and one
    transcript for each of its hours."""
    study_root = expanded_path(settings.study_root)
    with database.session() as session:
        lectures = session.scalars(
            select(LectureModel).order_by(
                LectureModel.subject, LectureModel.exam_number, LectureModel.lecture_number
            )
        ).all()
        current = {
            (row.lecture_id, row.kind): row
            for row in session.scalars(
                select(StudyRevisionModel).where(StudyRevisionModel.current.is_(True))
            )
        }
        hours: dict[int, list[LectureModel]] = {}
        for lecture in lectures:
            hours.setdefault(lecture.combined_into_id or lecture.id, []).append(lecture)

        def row(lecture: LectureModel, kind: UploadKind, title: str) -> FiledRow:
            revision = current.get((lecture.id, kind.value))
            if revision is None or not revision.canonical_derived_path:
                state = Filed.MISSING
            else:
                stored = revision.immutable_derived_path
                state = file_state(
                    Path(revision.canonical_derived_path),
                    Path(stored) if stored else None,
                    study_root,
                )
            return FiledRow(
                lecture.id,
                lecture.subject,
                lecture.exam_number,
                lecture.lecture_number,
                title,
                state,
            )

        return {
            UploadKind.SLIDES: [
                row(
                    lecture,
                    UploadKind.SLIDES,
                    group_display_title([lecture_key(hour) for hour in hours[lecture.id]]),
                )
                for lecture in lectures
                if lecture.combined_into_id is None
            ],
            UploadKind.TRANSCRIPTS: [
                row(lecture, UploadKind.TRANSCRIPTS, lecture.topic) for lecture in lectures
            ],
        }


def filed_steps(database: Database) -> set[tuple[int, str]]:
    """The filing steps that are done because a filed copy is in use, whatever a newer
    upload for the same lecture is waiting for."""
    steps = {
        UploadKind.SLIDES.value: V2StepName.SLIDES_FILED.value,
        UploadKind.TRANSCRIPTS.value: V2StepName.TRANSCRIPT_FILED.value,
    }
    with database.session() as session:
        return {
            (lecture_id, steps[kind])
            for lecture_id, kind in session.execute(
                select(StudyRevisionModel.lecture_id, StudyRevisionModel.kind).where(
                    StudyRevisionModel.current.is_(True),
                    StudyRevisionModel.canonical_derived_path.is_not(None),
                )
            )
        }


def by_course(rows: Iterable[FiledRow]) -> list[dict[str, Any]]:
    courses: OrderedDict[str, list[FiledRow]] = OrderedDict()
    for row in rows:
        courses.setdefault(row.subject, []).append(row)
    return [
        {
            "name": name,
            "rows": found,
            "filed": sum(row.state is Filed.FILED for row in found),
            "look": sum(row.state not in (Filed.FILED, Filed.MISSING) for row in found),
        }
        for name, found in courses.items()
    ]
