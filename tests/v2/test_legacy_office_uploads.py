"""Legacy Office slide uploads (.ppt, .pps, .ppsx, .doc, .odt) are converted to PDF."""

import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from oms_hub.artifacts import ArtifactRole, ArtifactService
from oms_hub.document_processing.lecture_intake import (
    CONVERTED_LECTURE_SUFFIXES,
    SLIDE_UPLOAD_SUFFIXES,
    SUPPORTED_LECTURE_SUFFIXES,
    parse_lecture_source,
    validate_lecture_source,
)
from oms_hub.ingestion.domain import UploadKind
from oms_hub.ingestion.staging import UploadRejected
from oms_hub.slides.pipeline import SlidePipeline
from tests.v2.test_lecture_intake_formats import _environment, _stage

OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")


def legacy_file(root: Path, suffix: str) -> Path:
    path = root / f"Blue ring lecture{suffix}"
    if suffix in {".ppt", ".pps", ".doc"}:
        path.write_bytes(OLE2 + b"\x00" * 504 + b"legacy compound document body")
    elif suffix == ".ppsx":
        from pptx import Presentation

        deck = Presentation()
        deck.slides.add_slide(deck.slide_layouts[1]).shapes.title.text = "Blue ring"
        deck.save(str(path))
    elif suffix == ".odt":
        with ZipFile(path, "w") as archive:
            archive.writestr("mimetype", "application/vnd.oasis.opendocument.text", ZIP_STORED)
            archive.writestr(
                "content.xml",
                '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:'
                'xmlns:office:1.0"/>',
                ZIP_DEFLATED,
            )
    else:
        raise AssertionError(suffix)
    return path


class _AnyOfficeConverter:
    def __init__(self) -> None:
        self.calls: list[Path] = []

    def convert(self, source: Path, destination: Path) -> None:
        self.calls.append(source)
        canvas = Canvas(str(destination))
        canvas.drawString(40, 750, "Converted legacy fixture.")
        canvas.save()


def test_suffix_sets_are_disjoint_and_slides_accept_both():
    assert CONVERTED_LECTURE_SUFFIXES == (".ppt", ".pps", ".ppsx", ".doc", ".odt")
    assert not set(CONVERTED_LECTURE_SUFFIXES) & set(SUPPORTED_LECTURE_SUFFIXES)
    assert SLIDE_UPLOAD_SUFFIXES == SUPPORTED_LECTURE_SUFFIXES + CONVERTED_LECTURE_SUFFIXES


@pytest.mark.parametrize("suffix", CONVERTED_LECTURE_SUFFIXES)
def test_valid_legacy_files_pass_content_validation(tmp_path, suffix):
    validate_lecture_source(legacy_file(tmp_path, suffix), suffix)


@pytest.mark.parametrize(
    ("suffix", "payload", "message"),
    [
        (".ppt", b"PK\x03\x04 not compound", "not a valid legacy Office document"),
        (".doc", b"plain text pretending", "not a valid legacy Office document"),
        (".pps", b"", "empty"),
        (".ppsx", b"not a zip", "not a valid PowerPoint presentation"),
        (".odt", b"not a zip", "not a valid OpenDocument text file"),
    ],
)
def test_malformed_legacy_files_are_rejected(tmp_path, suffix, payload, message):
    path = tmp_path / f"bad{suffix}"
    path.write_bytes(payload)
    with pytest.raises(ValueError, match=message):
        validate_lecture_source(path, suffix)


def test_odt_with_wrong_mimetype_is_rejected(tmp_path):
    path = tmp_path / "sheet.odt"
    with ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        archive.writestr("content.xml", "<x/>")
    with pytest.raises(ValueError, match="not a valid OpenDocument text file"):
        validate_lecture_source(path, ".odt")


def test_legacy_files_are_never_parsed_directly(tmp_path):
    with pytest.raises(ValueError, match="converted to PDF"):
        parse_lecture_source(legacy_file(tmp_path, ".ppt"), tmp_path / "assets")


@pytest.mark.parametrize("suffix", CONVERTED_LECTURE_SUFFIXES)
def test_legacy_slides_convert_to_pdf_and_keep_the_original(tmp_path, suffix):
    database, settings, repository, staging, service, lecture = _environment(tmp_path)
    source = legacy_file(tmp_path, suffix)
    original = source.read_bytes()
    item = _stage(repository, staging, source, UploadKind.SLIDES, lecture)
    # Matching evidence degrades to the filename instead of failing the upload.
    evidence = service._evidence(repository.require_item(item.item_id))
    assert evidence.filename == source.name
    converter = _AnyOfficeConverter()

    revision = SlidePipeline(database, settings, converter).process(item.item_id)

    assert [path.suffix for path in converter.calls] == [suffix]
    assert revision.current
    # A PowerPoint is filed beside its PDF (owner, Dec 24); other originals stay in the Hub.
    filed = revision.canonical_derived_path
    expected = {filed.name}
    if suffix in {".ppt", ".pps", ".ppsx"}:
        expected.add(filed.with_suffix(suffix).name)
    assert {p.name for p in filed.parent.iterdir()} == expected
    assert revision.immutable_source_path.suffix == suffix
    assert len(PdfReader(revision.canonical_derived_path).pages) == 1
    resolved = ArtifactService(database, settings).resolve(revision.id, ArtifactRole.ORIGINAL)
    assert resolved.path.read_bytes() == original


@pytest.mark.parametrize("suffix", CONVERTED_LECTURE_SUFFIXES)
def test_legacy_formats_are_refused_as_transcripts(tmp_path, suffix):
    _, _, _, staging, _, _ = _environment(tmp_path)
    batch = staging.begin_batch(UploadKind.TRANSCRIPTS)
    with pytest.raises(UploadRejected, match="slides only"):
        staging.stage_file(batch, f"t{suffix}", BytesIO(b"x"))


def test_unknown_format_is_rejected_for_slides(tmp_path):
    _, _, _, staging, _, _ = _environment(tmp_path)
    batch = staging.begin_batch(UploadKind.SLIDES)
    with pytest.raises(UploadRejected, match=r"supported lecture formats: .*\.ppt"):
        staging.stage_file(batch, "deck.key", BytesIO(b"x"))


def _real_soffice() -> str | None:
    app = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    return str(app) if app.exists() else shutil.which("soffice")


@pytest.mark.mac_converter
@pytest.mark.skipif(_real_soffice() is None, reason="LibreOffice is not installed")
def test_real_legacy_ppt_round_trip(tmp_path):
    from pptx import Presentation

    from oms_hub.files.cli_converter import convert_with_cli

    deck = Presentation()
    for title in ("Cardiac cycle", "Pressure-volume loops", "Murmurs"):
        deck.slides.add_slide(deck.slide_layouts[1]).shapes.title.text = title
    pptx = tmp_path / "make" / "Lecture.pptx"
    pptx.parent.mkdir()
    deck.save(str(pptx))
    soffice = _real_soffice()
    assert soffice is not None
    subprocess.run(
        [
            soffice,
            "--headless",
            f"-env:UserInstallation={(tmp_path / 'p').as_uri()}",
            "--convert-to",
            "ppt",
            "--outdir",
            str(tmp_path),
            str(pptx),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    legacy = tmp_path / "Lecture.ppt"
    validate_lecture_source(legacy, ".ppt")
    destination = tmp_path / "Lecture.pdf"

    convert_with_cli(
        legacy,
        destination,
        lambda _pid: None,
        backend="soffice",
        soffice=Path(soffice),
        office2pdf=None,
    )

    assert len(PdfReader(str(destination)).pages) == 3
