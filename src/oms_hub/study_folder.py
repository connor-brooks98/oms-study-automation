"""The owner's OMS-II folder: one folder per lecture, with its slides and transcript.

Owner, December 24, 2026: every spring lecture gets its folder up front, and each holds the
PowerPoint, the PDF and the cleaned transcript. The pipelines file new uploads by themselves.
"""

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select

from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.files.originals import file_original
from oms_hub.lecture_groups import GroupConflict, LectureGroups, lecture_key
from oms_hub.models import LectureModel
from oms_hub.routing import lecture_folder


@dataclass
class FilingResult:
    folders_made: int = 0
    folders_kept: int = 0
    originals: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def file_lectures(database: Database, settings: Settings) -> FilingResult:
    """Make every lecture's folder, and bring files filed elsewhere into it.

    Safe to run again. Files move after a change of study root, course folder or title; a
    copy at the old place is removed only when it is exactly the Hub's.
    """
    groups, result = LectureGroups(database, settings), FilingResult()
    with database.session() as session:
        primaries = session.scalars(
            select(LectureModel.id).where(LectureModel.combined_into_id.is_(None))
        ).all()
    for lecture_id in primaries:
        hours = groups.members(lecture_id)
        keys = [lecture_key(hour) for hour in hours]
        folder = lecture_folder(settings, keys[0], keys)
        try:
            if folder.is_dir():
                result.folders_kept += 1
            else:
                folder.mkdir(parents=True)
                result.folders_made += 1
            groups.refile(lecture_id)
            original = file_original(database, lecture_id)
        except (GroupConflict, OSError) as error:
            result.problems.append(f"{folder.name}: {error}")
            continue
        if original is not None:
            result.originals.append(original)
    return result
