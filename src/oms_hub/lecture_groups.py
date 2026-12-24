"""Combine the hours of a multi-hour lecture into one Hub lecture.

Owner, Dec 7 2026: some lectures ran two hours with two transcripts but one set
of slides; "we need to combine these into one lecture in the hub as well." Each
hour keeps its tracker row (so re-importing the tracker changes nothing); later
hours point at the first hour, which owns the slides and the exam tracker. All
of the lecture's OMS-II files live in one folder, ``Lecture 22 & 23 - Topic``.
"""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from oms_hub.artifact_writes import ArtifactWriteCoordinator
from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.domain import LectureKey
from oms_hub.files.atomic import sha256_file, verified_atomic_copy
from oms_hub.files.originals import is_powerpoint
from oms_hub.ingestion.domain import UploadKind
from oms_hub.lecture_materials import LectureMaterials, MaterialConflict
from oms_hub.models import LectureModel, StudyRevisionModel
from oms_hub.repositories import CatalogRepository
from oms_hub.routing import (
    build_slide_destination,
    build_transcript_destination,
    expanded_path,
)

_IN_FLIGHT = ("proposed", "promoting", "cleaning")
# Finder leaves this behind; a folder holding only it is still empty.
_FINDER_METADATA = ".DS_Store"


class GroupConflict(ValueError):
    """The lectures cannot be combined or separated as asked."""


@dataclass(frozen=True)
class _Move:
    revision_id: int
    stored: Path
    sha256: str
    old: Path
    destination: Path
    copy: bool
    # The uploaded PowerPoint, filed beside a slide PDF.
    original: Path | None
    original_sha256: str


def lecture_key(lecture: LectureModel) -> LectureKey:
    return LectureKey(lecture.subject, lecture.exam_number, lecture.lecture_number, lecture.topic)


class LectureGroups:
    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings
        self.catalog = CatalogRepository(database)

    def members(self, lecture_id: int) -> list[LectureModel]:
        return self.catalog.lecture_group(lecture_id)

    def combine_next(self, lecture_id: int) -> int:
        """Add the lecture after this one's last hour; return the combined lecture's id."""
        members = self.members(lecture_id)
        primary, last = members[0], members[-1]
        with self.database.session() as session:
            following = session.scalar(
                select(LectureModel).where(
                    LectureModel.subject == last.subject,
                    LectureModel.exam_number == last.exam_number,
                    LectureModel.lecture_number == last.lecture_number + 1,
                )
            )
            if following is None:
                raise GroupConflict(
                    f"There is no next lecture after Lecture {last.lecture_number} in "
                    f"{last.subject} Exam {last.exam_number}."
                )
            label = f"Lecture {following.lecture_number}"
            joined = session.scalar(
                select(LectureModel.id).where(LectureModel.combined_into_id == following.id)
            )
            if following.combined_into_id is not None or joined is not None:
                raise GroupConflict(f"{label} is already part of a combined lecture.")
            if self._current(session, following.id, UploadKind.SLIDES) is not None:
                raise GroupConflict(
                    f"{label} has its own slides. Remove them first; the combined lecture "
                    "uses the first hour's slides."
                )
            following_id = following.id
        involved = [member.id for member in members] + [following_id]
        self._regroup(involved, lambda session: self._link(session, following_id, primary.id))
        return primary.id

    def separate_last(self, lecture_id: int) -> int:
        """Give the last hour back its own lecture; return the remaining lecture's id."""
        members = self.members(lecture_id)
        if len(members) < 2:
            raise GroupConflict("This lecture is not combined.")
        last_id = members[-1].id
        self._regroup(
            [member.id for member in members], lambda session: self._link(session, last_id, None)
        )
        return members[0].id

    def refile(self, lecture_id: int) -> None:
        """Move the lecture's OMS-II copies to where the settings and its title now put them."""
        hours = [member.id for member in self.members(lecture_id)]
        if self._plan_moves(hours):
            self._regroup(hours, lambda session: None)

    @staticmethod
    def _link(session: Session, lecture_id: int, primary_id: int | None) -> None:
        lecture = session.get(LectureModel, lecture_id)
        if lecture is None:
            raise KeyError(lecture_id)
        lecture.combined_into_id = primary_id

    def _regroup(self, lecture_ids: list[int], change: Callable[[Session], None]) -> None:
        """Change the grouping and refile its OMS-II copies, or change nothing.

        Every move is checked before any file is copied. If a check or a copy fails,
        the copies made so far are removed and the previous grouping is restored, so
        a refused combine or separate can simply be retried.
        """
        coordinator = ArtifactWriteCoordinator(self.database, self.settings)
        with ExitStack() as stack:
            claims = [
                stack.enter_context(coordinator.claim(lecture_id, "lecture-group"))
                for lecture_id in sorted(lecture_ids)
            ]
            with self.database.session() as session:
                for lecture_id in lecture_ids:
                    self._require_settled(session, lecture_id)
                previous = {
                    lecture.id: lecture.combined_into_id
                    for lecture in session.scalars(
                        select(LectureModel).where(LectureModel.id.in_(lecture_ids))
                    )
                }
                change(session)
            created: list[tuple[Path, str]] = []
            try:
                for claim in claims:
                    claim.assert_owned()
                moves = self._plan_moves(lecture_ids)
                for move in moves:
                    if move.copy and not move.destination.exists():
                        created.append((move.destination, move.sha256))
                    if move.copy:
                        move.destination.parent.mkdir(parents=True, exist_ok=True)
                        verified_atomic_copy(move.stored, move.destination)
                with self.database.session() as session:
                    for move in moves:
                        revision = session.get(StudyRevisionModel, move.revision_id)
                        if revision is not None:
                            revision.canonical_derived_path = str(move.destination)
            except BaseException:
                for path, sha256 in reversed(created):
                    self._remove_hub_copy(path, sha256)
                with self.database.session() as session:
                    for lecture_id, primary_id in previous.items():
                        self._link(session, lecture_id, primary_id)
                raise
            for move in moves:
                if move.copy:
                    if move.original is not None:
                        self._move_original(move, move.original)
                    self._remove_hub_copy(move.old, move.sha256)

    def _move_original(self, move: _Move, original: Path) -> None:
        """Take the PowerPoint along when the Hub had filed it beside the old PDF."""
        old = move.old.with_suffix(original.suffix.casefold())
        new = move.destination.with_suffix(original.suffix.casefold())
        try:
            if not old.is_file() or sha256_file(old) != move.original_sha256:
                return
            if not new.exists():
                verified_atomic_copy(original, new)
            if sha256_file(new) != move.original_sha256:
                return
        except OSError:
            return
        self._remove_hub_copy(old, move.original_sha256)

    def _require_settled(self, session: Session, lecture_id: int) -> None:
        try:
            LectureMaterials._require_idle(session, lecture_id)
        except MaterialConflict as error:
            raise GroupConflict(str(error)) from error
        busy = session.scalar(
            select(StudyRevisionModel.id).where(
                StudyRevisionModel.lecture_id == lecture_id,
                StudyRevisionModel.state.in_(_IN_FLIGHT),
            )
        )
        if busy is not None:
            raise GroupConflict(
                "A file for this lecture is still processing or awaiting review. Finish it first."
            )

    @staticmethod
    def _current(session: Session, lecture_id: int, kind: UploadKind) -> int | None:
        return session.scalar(
            select(StudyRevisionModel.id).where(
                StudyRevisionModel.lecture_id == lecture_id,
                StudyRevisionModel.kind == kind.value,
                StudyRevisionModel.current.is_(True),
            )
        )

    def _plan_moves(self, lecture_ids: list[int]) -> list[_Move]:
        """Where each lecture's OMS-II copies go under the new grouping, checked first."""
        moves: list[_Move] = []
        for lecture_id in lecture_ids:
            lecture = next(item for item in self.members(lecture_id) if item.id == lecture_id)
            keys = self.catalog.group_keys(lecture_id)
            key = lecture_key(lecture)
            with self.database.session() as session:
                revisions = session.scalars(
                    select(StudyRevisionModel).where(
                        StudyRevisionModel.lecture_id == lecture_id,
                        StudyRevisionModel.canonical_derived_path.is_not(None),
                    )
                ).all()
                for revision in revisions:
                    destination = (
                        build_slide_destination(self.settings, key, keys)
                        if revision.kind == UploadKind.SLIDES.value
                        else build_transcript_destination(self.settings, key, keys)
                    )
                    old = Path(str(revision.canonical_derived_path))
                    if old == destination:
                        continue
                    # A removed file is not moved; restoring it files it at the new path.
                    if revision.current:
                        self._check_move(revision, old, destination)
                    original = Path(revision.immutable_source_path)
                    moves.append(
                        _Move(
                            revision_id=revision.id,
                            stored=Path(str(revision.immutable_derived_path)),
                            sha256=str(revision.derived_sha256 or ""),
                            old=old,
                            destination=destination,
                            copy=bool(revision.current),
                            original=original
                            if revision.kind == UploadKind.SLIDES.value
                            and is_powerpoint(original)
                            else None,
                            original_sha256=revision.source_sha256,
                        )
                    )
        return moves

    @staticmethod
    def _check_move(revision: StudyRevisionModel, old: Path, destination: Path) -> None:
        stored = Path(str(revision.immutable_derived_path))
        if (
            not revision.derived_sha256
            or not stored.is_file()
            or sha256_file(stored) != revision.derived_sha256
        ):
            raise GroupConflict(f"The Hub's copy of {old.name} is missing or changed.")
        if destination.exists() and sha256_file(destination) != revision.derived_sha256:
            raise GroupConflict(f"{destination.name} already exists in OMS-II with other content.")

    def _remove_hub_copy(self, old: Path, sha256: str) -> None:
        """Delete the old OMS-II copy only if it is still exactly the Hub's file."""
        try:
            if old.is_file() and sha256_file(old) == sha256:
                old.unlink()
        except OSError:
            return
        folder = old.parent
        study_root = expanded_path(self.settings.study_root)
        # Only a lecture folder (<root>/<Subject>/Exam N/<Lecture>) is ever removed.
        if folder.resolve().parent.parent.parent != study_root.resolve():
            return
        try:
            remaining = {entry.name for entry in folder.iterdir()}
            if remaining == {_FINDER_METADATA}:
                (folder / _FINDER_METADATA).unlink()
            folder.rmdir()
        except OSError:
            return
