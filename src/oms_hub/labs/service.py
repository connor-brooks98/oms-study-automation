"""Lab PowerPoints get what lecture slides get: a PDF, a tidy name and a place in OMS-II.

Files are filed as ``<Course>/Labs/Lab 09 - Clinical Prep 1/``. The Hub keeps its own copy
of the upload and the PDF; a file in OMS-II that is not the Hub's is never replaced or removed.
"""

import logging
import shutil
from collections.abc import Callable
from pathlib import Path, PurePath
from threading import Lock
from typing import BinaryIO, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from oms_hub.config import Settings
from oms_hub.db import Database
from oms_hub.document_processing.lecture_intake import validate_lecture_source
from oms_hub.files.atomic import sha256_file, verified_atomic_copy
from oms_hub.files.office import OfficeConverter
from oms_hub.files.pdf import validate_pdf
from oms_hub.labs.models import LabDeckModel
from oms_hub.labs.names import lab_name, read_lab_name
from oms_hub.routing import expanded_path, labs_folder

logger = logging.getLogger(__name__)

LAB_SUBJECTS = ("EPC", "OPP")
LAB_SUFFIXES = (".pptx", ".ppt", ".ppsx", ".pps", ".pdf")


class LabNotFound(LookupError):
    pass


class LabInvalid(ValueError):
    pass


class LabConflict(ValueError):
    pass


class LabDeckOut(BaseModel):
    id: str
    number: int | None
    title: str
    name: str
    filename: str
    state: str
    error: str | None
    created_at: str


class LabCourseOut(BaseModel):
    subject: str
    name: str
    decks: list[LabDeckOut]


class LabsOut(BaseModel):
    courses: list[LabCourseOut]


class LabNameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int | None = Field(ge=1, le=99)
    title: str = Field(max_length=200)


class LabService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        converter: OfficeConverter,
        submit: Callable[[Callable[[], None]], object],
    ) -> None:
        self._database = database
        self._settings = settings
        self._converter = converter
        self._submit = submit
        self._store = settings.data_dir / "artifacts" / "v2" / "labs"
        # Uploads, renames, filing and deletes change the same folders, so one runs at a time.
        self._lock = Lock()

    def overview(self) -> LabsOut:
        with self._database.session() as session:
            rows = session.scalars(select(LabDeckModel)).all()
            return LabsOut(
                courses=[
                    LabCourseOut(
                        subject=subject,
                        name=self._settings.course_folders.get(subject, subject),
                        decks=[
                            _out(row)
                            for row in sorted(rows, key=_order)
                            if row.subject == subject
                        ],
                    )
                    for subject in LAB_SUBJECTS
                ]
            )

    def upload(self, subject: str, filename: str, stream: BinaryIO) -> LabDeckOut:
        if subject not in LAB_SUBJECTS:
            raise LabNotFound("Lab slides are only kept for EPC and OPP.")
        path = PurePath(filename.replace("\\", "/"))
        suffix = path.suffix.casefold()
        if suffix not in LAB_SUFFIXES:
            raise LabInvalid("Choose a PowerPoint or PDF file.")
        deck_id = str(uuid4())
        source = self._source(deck_id, suffix)
        source.parent.mkdir(parents=True)
        try:
            self._receive(stream, source)
            try:
                validate_lecture_source(source, suffix)
            except ValueError as error:
                raise LabInvalid(f"{path.name}: {error}") from error
            number, title = read_lab_name(path.name)
            if not lab_name(number, title):
                title = "Untitled lab"
            row = LabDeckModel(
                id=deck_id,
                subject=subject,
                number=number,
                title=title,
                filename=path.stem[:290] + path.suffix,
                source_sha256=sha256_file(source),
                state="converting",
            )
            with self._lock, self._database.session() as session:
                same = session.scalar(
                    select(LabDeckModel).where(
                        LabDeckModel.subject == subject,
                        LabDeckModel.source_sha256 == row.source_sha256,
                    )
                )
                if same is not None:
                    raise LabConflict(f"{_name(same)} already has this exact file.")
                self._require_free(session, row)
                session.add(row)
                session.flush()
                found = _out(row)
        except BaseException:
            shutil.rmtree(source.parent, ignore_errors=True)
            raise
        self._start(deck_id)
        return found

    def rename(self, deck_id: str, body: LabNameIn) -> LabDeckOut:
        title = " ".join(body.title.split())
        if not lab_name(body.number, title):
            raise LabInvalid("Give the lab a number or a title.")
        with self._lock, self._database.session() as session:
            row = _find(session, deck_id)
            _require_settled(row)
            old = self._filed(row)
            row.number, row.title = body.number, title
            self._require_free(session, row)
            if old:
                folder = labs_folder(self._settings, row.subject) / _name(row)
                if Path(row.filed_folder or "") != folder:
                    self._file(row)
                    session.commit()
                    # On the Mac, a change of capitals only is still the same file.
                    kept = self._filed(row)
                    _remove_filed([path for path in old if not any(map(path.samefile, kept))])
            return _out(row)

    def retry(self, deck_id: str) -> LabDeckOut:
        with self._lock, self._database.session() as session:
            row = _find(session, deck_id)
            if row.state != "failed":
                raise LabConflict("Only a lab whose PDF failed can be tried again.")
            row.state, row.error = "converting", None
            found = _out(row)
        self._start(deck_id)
        return found

    def delete(self, deck_id: str) -> None:
        with self._lock:
            with self._database.session() as session:
                row = _find(session, deck_id)
                _require_settled(row)
                filed = self._filed(row)
                session.delete(row)
            _remove_filed(filed)
            shutil.rmtree(self._store / deck_id, ignore_errors=True)

    def file(self, deck_id: str, kind: Literal["pdf", "original"]) -> tuple[Path, str]:
        """The Hub's own copy, and the name to download it under."""
        with self._database.session() as session:
            row = _find(session, deck_id)
            if kind == "pdf" and row.state != "ready":
                raise LabConflict("This lab's PDF is not ready.")
            path = self._pdf(row.id) if kind == "pdf" else self._source(row.id, _suffix(row))
            name = _name(row) + path.suffix
        if not path.is_file():
            raise LabNotFound("The file is missing from Study Hub's store.")
        return path, name

    def resume(self) -> None:
        """Go on with the PDFs that a restart interrupted."""
        with self._database.session() as session:
            waiting = session.scalars(
                select(LabDeckModel.id)
                .where(LabDeckModel.state == "converting")
                .order_by(LabDeckModel.created_at)
            ).all()
        for deck_id in waiting:
            self._start(deck_id)

    def _start(self, deck_id: str) -> None:
        self._submit(lambda: self._convert(deck_id))

    def _convert(self, deck_id: str) -> None:
        try:
            with self._database.session() as session:
                source = self._source(deck_id, _suffix(_find(session, deck_id)))
            pdf = self._pdf(deck_id)
            if source.suffix == ".pdf":
                verified_atomic_copy(source, pdf)
            else:
                self._converter.convert(source, pdf)
            validate_pdf(pdf)
            with self._lock, self._database.session() as session:
                row = _find(session, deck_id)
                row.pdf_sha256 = sha256_file(pdf)
                self._file(row)
                row.state, row.error = "ready", None
        except Exception as error:  # noqa: BLE001 - shown on the page, with a way to try again
            logger.warning("Lab deck %s was not filed", deck_id, exc_info=True)
            with self._database.session() as session:
                failed = session.get(LabDeckModel, deck_id)
                if failed is not None:
                    failed.state, failed.error = "failed", str(error)[:500]

    def _receive(self, stream: BinaryIO, destination: Path) -> None:
        limit, size = self._settings.max_upload_file_bytes, 0
        with destination.open("xb") as output:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise LabInvalid(f"That file is larger than {limit // (1024 * 1024)} MB.")
                output.write(chunk)

    def _source(self, deck_id: str, suffix: str) -> Path:
        # Never named "slides.pdf": a PDF upload must not share the made PDF's path.
        return expanded_path(self._store) / deck_id / f"original{suffix}"

    def _pdf(self, deck_id: str) -> Path:
        return expanded_path(self._store) / deck_id / "slides.pdf"

    def _file(self, row: LabDeckModel) -> None:
        """Copy the PDF, and a PowerPoint beside it, into the lab's OMS-II folder."""
        folder = labs_folder(self._settings, row.subject) / _name(row)
        copies = [(self._pdf(row.id), folder / f"{folder.name}.pdf", row.pdf_sha256)]
        if _suffix(row) != ".pdf":
            source = self._source(row.id, _suffix(row))
            copies.append((source, folder / f"{folder.name}{source.suffix}", row.source_sha256))
        for source, destination, _ in copies:
            # A retried conversion may find the PDF an earlier try filed.
            ours = destination in self._filed(row) or (
                destination.is_file() and sha256_file(destination) == sha256_file(source)
            )
            if destination.exists() and not ours:
                raise LabConflict(
                    f"{destination.name} is already in {folder} and is not Study Hub's file."
                )
        for source, destination, sha256 in copies:
            if not destination.is_file() or sha256_file(destination) != sha256:
                verified_atomic_copy(source, destination)
        row.filed_folder = str(folder)

    @staticmethod
    def _filed(row: LabDeckModel) -> list[Path]:
        """The files in OMS-II that are still exactly the Hub's."""
        if row.filed_folder is None:
            return []
        folder = Path(row.filed_folder)
        return [
            path
            for path, sha256 in (
                (folder / f"{folder.name}{_suffix(row)}", row.source_sha256),
                (folder / f"{folder.name}.pdf", row.pdf_sha256),
            )
            if path.is_file() and sha256_file(path) == sha256
        ]

    @staticmethod
    def _require_free(session: Session, row: LabDeckModel) -> None:
        wanted = _name(row).casefold()
        with session.no_autoflush:
            others = session.scalars(
                select(LabDeckModel).where(
                    LabDeckModel.subject == row.subject, LabDeckModel.id != row.id
                )
            ).all()
        if any(_name(other).casefold() == wanted for other in others):
            raise LabConflict(
                f"{_name(row)} is already here. Delete or rename that one first."
            )


def _remove_filed(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
    for folder in {path.parent for path in paths}:
        try:
            folder.rmdir()
        except OSError:
            # The owner keeps other files there.
            continue


def _suffix(row: LabDeckModel) -> str:
    return PurePath(row.filename).suffix.casefold()


def _name(row: LabDeckModel) -> str:
    return lab_name(row.number, row.title)


def _order(row: LabDeckModel) -> tuple[bool, int, str]:
    return row.number is None, row.number or 0, row.title.casefold()


def _find(session: Session, deck_id: str) -> LabDeckModel:
    row = session.get(LabDeckModel, deck_id)
    if row is None:
        raise LabNotFound("Lab not found.")
    return row


def _require_settled(row: LabDeckModel) -> None:
    if row.state == "converting":
        raise LabConflict("Study Hub is still making this lab's PDF. Try again in a moment.")


def _out(row: LabDeckModel) -> LabDeckOut:
    return LabDeckOut(
        id=row.id,
        number=row.number,
        title=row.title,
        name=_name(row),
        filename=row.filename,
        state=row.state,
        error=row.error,
        created_at=row.created_at,
    )
