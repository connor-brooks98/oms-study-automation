"""Every lecture's OMS-II folder holds the PowerPoint, the PDF and the cleaned transcript.

Owner, Dec 24 2026: "it needs to download the pptx, pdf, and cleaned transcript into each
folder for that lecture", and "make the folders for each lecture for the rest of the semester".
"""

import hashlib

import pytest
from test_combined_lectures import FOLDER, HOUR_ONE, HOUR_TWO, _app, _filed

from oms_hub.config import Settings
from oms_hub.domain import LectureKey
from oms_hub.files.originals import file_original, try_file_original
from oms_hub.ingestion.domain import StagedUpload, UploadKind
from oms_hub.models import StudyRevisionModel
from oms_hub.routing import build_slide_destination, build_transcript_destination, lecture_folder
from oms_hub.study_folder import file_lectures

EPC = LectureKey("EPC", 1, 1, "Introduction")


def _slides(app, lecture_id, key, payload=b"%PDF slides"):
    pdf = build_slide_destination(app.state.settings, key)
    return pdf, _filed(app, lecture_id, UploadKind.SLIDES, pdf, payload)


def test_course_folder_can_differ_from_the_trackers_subject(tmp_path, monkeypatch):
    monkeypatch.setenv("OMS_HUB_COURSE_FOLDERS", '{"EPC":"EPC IV"}')
    settings = Settings(_env_file=None, study_root=tmp_path)

    assert lecture_folder(settings, EPC) == tmp_path / "EPC IV/Exam 1/Lecture 01 - Introduction"
    # As in fall, the transcript's own name keeps the tracker's subject.
    assert build_transcript_destination(settings, EPC).name.startswith("EPC - Lecture 01")


def test_powerpoint_is_filed_beside_the_pdf(tmp_path):
    app, _, (first, _) = _app(tmp_path)
    pdf, _ = _slides(app, first, HOUR_ONE)

    filed = file_original(app.state.database, first)

    assert filed == pdf.with_suffix(".pptx")
    assert filed.read_bytes() == b"source %PDF slides"
    assert file_original(app.state.database, first) == filed


def test_no_powerpoint_without_slides(tmp_path):
    app, _, (first, _) = _app(tmp_path)

    assert file_original(app.state.database, first) is None


def test_a_file_the_hub_did_not_make_is_never_replaced(tmp_path):
    app, _, (first, _) = _app(tmp_path)
    pdf, _ = _slides(app, first, HOUR_ONE)
    mine = pdf.with_suffix(".pptx")
    mine.write_bytes(b"annotated by hand")

    with pytest.raises(FileExistsError):
        file_original(app.state.database, first)
    try_file_original(app.state.database, first)

    assert mine.read_bytes() == b"annotated by hand"


def test_a_revised_powerpoint_replaces_the_hubs_earlier_one(tmp_path):
    app, _, (first, _) = _app(tmp_path)
    pdf, revision_id = _slides(app, first, HOUR_ONE)
    file_original(app.state.database, first)
    repository = app.state.ingestion_repository
    batch = repository.create_batch(UploadKind.SLIDES)
    digest = hashlib.sha256(b"revised").hexdigest()
    newer = tmp_path / "newer.pptx"
    newer.write_bytes(b"revised")
    repository.add_item(
        UploadKind.SLIDES, StagedUpload(batch, "newer", newer, digest, 7, newer.name)
    )
    with app.state.database.session() as session:
        old = session.get(StudyRevisionModel, revision_id)
        old.current, old.state = False, "superseded"
        values = {
            column.name: getattr(old, column.name)
            for column in StudyRevisionModel.__table__.columns
            if column.name != "id"
        }
        values |= {
            "upload_item_id": "newer",
            "source_sha256": digest,
            "immutable_source_path": str(newer),
            "current": True,
            "state": "current",
        }
        session.flush()
        session.add(StudyRevisionModel(**values))

    file_original(app.state.database, first)

    assert pdf.with_suffix(".pptx").read_bytes() == b"revised"


def test_every_lecture_gets_one_folder_and_running_again_changes_nothing(tmp_path):
    app, groups, (first, _, _) = _app(tmp_path, HOUR_ONE, HOUR_TWO, EPC)
    groups.combine_next(first)

    result = file_lectures(app.state.database, app.state.settings)
    again = file_lectures(app.state.database, app.state.settings)

    root = tmp_path / "OMS-II"
    assert (result.folders_made, result.folders_kept, result.problems) == (2, 0, [])
    assert (again.folders_made, again.folders_kept, again.problems) == (0, 2, [])
    assert (root / "Renal/Exam 3" / FOLDER).is_dir()
    assert (root / "EPC/Exam 1/Lecture 01 - Introduction").is_dir()


def test_filed_files_follow_a_new_study_root_and_course_folder(tmp_path):
    app, _, (lecture_id,) = _app(tmp_path, EPC)
    old_pdf, _ = _slides(app, lecture_id, EPC)
    old_transcript = build_transcript_destination(app.state.settings, EPC)
    _filed(app, lecture_id, UploadKind.TRANSCRIPTS, old_transcript, b"words")
    settings = app.state.settings.model_copy(
        update={"study_root": tmp_path / "iCloud", "course_folders": {"EPC": "EPC IV"}}
    )
    # Another tool already filed the same PDF there; identical files are kept.
    pdf = build_slide_destination(settings, EPC)
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(old_pdf.read_bytes())

    result = file_lectures(app.state.database, settings)

    assert result.problems == []
    assert sorted(path.name for path in pdf.parent.iterdir()) == [
        "EPC - Lecture 01 - Introduction - Transcript.txt",
        "Lecture 01 - Introduction.pdf",
        "Lecture 01 - Introduction.pptx",
    ]
    assert not old_pdf.exists() and not old_transcript.exists()


def test_a_different_file_in_the_new_place_is_reported_and_kept(tmp_path):
    app, _, (lecture_id,) = _app(tmp_path, EPC)
    old_pdf, _ = _slides(app, lecture_id, EPC)
    settings = app.state.settings.model_copy(update={"study_root": tmp_path / "iCloud"})
    pdf = build_slide_destination(settings, EPC)
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"other")

    result = file_lectures(app.state.database, settings)

    assert len(result.problems) == 1
    assert pdf.read_bytes() == b"other" and old_pdf.exists()


def test_combining_takes_the_powerpoint_along(tmp_path):
    app, groups, (first, _) = _app(tmp_path)
    pdf, _ = _slides(app, first, HOUR_ONE)
    file_original(app.state.database, first)

    groups.combine_next(first)

    folder = tmp_path / "OMS-II/Renal/Exam 3" / FOLDER
    assert (folder / f"{FOLDER}.pptx").is_file()
    assert not pdf.parent.exists()
