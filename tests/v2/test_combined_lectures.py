"""A lecture delivered over two hours is one lecture in the Hub.

Owner, Dec 7 2026: "There were a few lectures last year that were delivered over
the course of two hours, so they had two transcripts but only one set of powerpoint
slides. I typically would combine these into one folder, but we need to combine
these into one lecture in the hub as well." Last year's folder:
``Renal/Exam 3/Lecture 22 & 23 - Chronic Kidney Disease I & II/`` holding both
transcripts under their own lecture numbers.
"""

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.domain import LectureKey
from oms_hub.ingestion.domain import StagedUpload, UploadKind
from oms_hub.lecture_groups import GroupConflict, LectureGroups
from oms_hub.models import LectureModel, StudyRevisionModel
from oms_hub.naming import combined_topic, group_folder_name
from oms_hub.repositories import LectureInput
from oms_hub.routing import build_slide_destination, build_transcript_destination

HOUR_ONE = LectureKey("Renal", 3, 22, "Chronic Kidney Disease I")
HOUR_TWO = LectureKey("Renal", 3, 23, "Chronic Kidney Disease II")
FOLDER = "Lecture 22 & 23 - Chronic Kidney Disease I & II"


@pytest.mark.parametrize(
    ("topics", "expected"),
    [
        (
            ["Chronic Kidney Disease I", "Chronic Kidney Disease II"],
            "Chronic Kidney Disease I & II",
        ),
        (
            ["Renal Systemic Disease I", "Renal Systemic Disease II"],
            "Renal Systemic Disease I & II",
        ),
        (["Shock", "Sepsis"], "Shock & Sepsis"),
        (["Anemia", "Anemia"], "Anemia"),
        (["Acid-Base I", "Acid-Base II", "Acid-Base III"], "Acid-Base I, II & III"),
    ],
)
def test_combined_topic_shares_the_common_words(topics, expected):
    assert combined_topic(topics) == expected


def test_group_folder_matches_last_years_combined_folder():
    assert group_folder_name((HOUR_ONE, HOUR_TWO)) == FOLDER


def test_group_files_share_one_folder_and_keep_each_hours_transcript_name(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", study_root=tmp_path / "OMS-II")
    group = (HOUR_ONE, HOUR_TWO)
    folder = tmp_path / "OMS-II" / "Renal" / "Exam 3" / FOLDER

    assert build_slide_destination(settings, HOUR_ONE, group) == folder / f"{FOLDER}.pdf"
    assert build_transcript_destination(settings, HOUR_ONE, group) == (
        folder / "Renal - Lecture 22 - Chronic Kidney Disease I - Transcript.txt"
    )
    assert build_transcript_destination(settings, HOUR_TWO, group) == (
        folder / "Renal - Lecture 23 - Chronic Kidney Disease II - Transcript.txt"
    )


def _app(tmp_path, *lectures):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        study_root=tmp_path / "OMS-II",
    )
    app = create_app(settings)
    ids = [
        app.state.catalog_repository.upsert_lecture(
            LectureInput(key.subject, key.exam_number, key.lecture_number, key.topic, "", None)
        )
        for key in lectures or (HOUR_ONE, HOUR_TWO)
    ]
    return app, LectureGroups(app.state.database, settings), ids


def _filed(app, lecture_id, kind, destination, payload):
    """A current revision whose Hub copy is under the data dir and OMS-II copy at destination."""
    settings = app.state.settings
    store = settings.data_dir / "artifacts" / "v2" / kind.value / f"{lecture_id}-{kind.value}"
    store.mkdir(parents=True)
    source = store / ("original.pptx" if kind is UploadKind.SLIDES else "raw.txt")
    source.write_bytes(b"source " + payload)
    derived = store / ("converted.pdf" if kind is UploadKind.SLIDES else "cleaned.txt")
    derived.write_bytes(payload)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(payload)
    repository = app.state.ingestion_repository
    batch = repository.create_batch(kind)
    item_id = f"{lecture_id}-{kind.value}"
    repository.add_item(
        kind,
        StagedUpload(
            batch,
            item_id,
            source,
            hashlib.sha256(source.read_bytes()).hexdigest(),
            source.stat().st_size,
            source.name,
        ),
    )
    with app.state.database.session() as session:
        row = StudyRevisionModel(
            upload_item_id=item_id,
            lecture_id=lecture_id,
            kind=kind.value,
            source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            immutable_source_path=str(source),
            immutable_derived_path=str(derived),
            canonical_derived_path=str(destination),
            derived_sha256=hashlib.sha256(payload).hexdigest(),
            state="current",
            current=True,
        )
        session.add(row)
        session.flush()
        return row.id


def _combined_into(app, lecture_id):
    with app.state.database.session() as session:
        return session.get(LectureModel, lecture_id).combined_into_id


def test_combining_links_the_next_lecture_to_the_first(tmp_path):
    app, groups, (first, second) = _app(tmp_path)

    assert groups.combine_next(first) == first

    assert _combined_into(app, second) == first
    assert _combined_into(app, first) is None
    assert [lecture.id for lecture in groups.members(second)] == [first, second]


def test_a_third_hour_joins_the_same_lecture(tmp_path):
    third = LectureKey("Renal", 3, 24, "Chronic Kidney Disease III")
    app, groups, (first, second, last) = _app(tmp_path, HOUR_ONE, HOUR_TWO, third)

    groups.combine_next(first)
    groups.combine_next(second)

    assert _combined_into(app, last) == first
    assert [lecture.id for lecture in groups.members(first)] == [first, second, last]


@pytest.mark.parametrize(
    "other",
    [
        LectureKey("Renal", 3, 25, "Not the next lecture"),
        LectureKey("Renal", 4, 23, "Next number, different exam"),
        LectureKey("Cardio", 3, 23, "Next number, different subject"),
    ],
)
def test_only_the_next_lecture_of_the_same_exam_can_join(tmp_path, other):
    _, groups, (first, _) = _app(tmp_path, HOUR_ONE, other)

    with pytest.raises(GroupConflict, match="no next lecture"):
        groups.combine_next(first)


def test_a_second_hour_with_its_own_slides_is_refused(tmp_path):
    app, groups, (first, second) = _app(tmp_path)
    own = (
        tmp_path
        / "OMS-II"
        / "Renal"
        / "Exam 3"
        / "Lecture 23 - Chronic Kidney Disease II"
        / "x.pdf"
    )
    _filed(app, second, UploadKind.SLIDES, own, b"%PDF second hour")

    with pytest.raises(GroupConflict, match="Lecture 23 has its own slides"):
        groups.combine_next(first)

    assert _combined_into(app, second) is None


def test_combining_moves_filed_copies_into_the_combined_folder(tmp_path):
    app, groups, (first, second) = _app(tmp_path)
    settings = app.state.settings
    old_slides = build_slide_destination(settings, HOUR_ONE)
    old_transcript = build_transcript_destination(settings, HOUR_TWO)
    slides = _filed(app, first, UploadKind.SLIDES, old_slides, b"%PDF hour one slides")
    transcript = _filed(app, second, UploadKind.TRANSCRIPTS, old_transcript, b"hour two words")

    groups.combine_next(first)

    folder = tmp_path / "OMS-II" / "Renal" / "Exam 3" / FOLDER
    repository = app.state.ingestion_repository
    moved_slides = repository.get_study_revision(slides).canonical_derived_path
    moved_transcript = repository.get_study_revision(transcript).canonical_derived_path
    assert moved_slides == folder / f"{FOLDER}.pdf"
    assert moved_slides.read_bytes() == b"%PDF hour one slides"
    assert moved_transcript == folder / old_transcript.name
    assert moved_transcript.read_bytes() == b"hour two words"
    # The old single-lecture folders held only Hub copies, so they are gone.
    assert not old_slides.parent.exists()
    assert not old_transcript.parent.exists()


def test_an_edited_old_copy_is_left_in_place(tmp_path):
    app, groups, (first, _) = _app(tmp_path)
    old_slides = build_slide_destination(app.state.settings, HOUR_ONE)
    _filed(app, first, UploadKind.SLIDES, old_slides, b"%PDF hour one slides")
    old_slides.write_bytes(b"%PDF annotated by the owner")

    groups.combine_next(first)

    assert old_slides.read_bytes() == b"%PDF annotated by the owner"


@pytest.mark.parametrize("fault", ["destination_differs", "hub_copy_missing"])
def test_a_refused_refile_changes_neither_grouping_nor_files(tmp_path, fault):
    app, groups, (first, second) = _app(tmp_path)
    settings = app.state.settings
    old_slides = build_slide_destination(settings, HOUR_ONE)
    old_transcript = build_transcript_destination(settings, HOUR_TWO)
    slides = _filed(app, first, UploadKind.SLIDES, old_slides, b"%PDF hour one slides")
    transcript = _filed(app, second, UploadKind.TRANSCRIPTS, old_transcript, b"hour two words")
    combined = build_transcript_destination(settings, HOUR_TWO, (HOUR_ONE, HOUR_TWO))
    if fault == "destination_differs":
        combined.parent.mkdir(parents=True)
        combined.write_bytes(b"the owner's own notes")
    else:
        repository = app.state.ingestion_repository
        Path(str(repository.get_study_revision(transcript).immutable_derived_path)).unlink()

    with pytest.raises(GroupConflict):
        groups.combine_next(first)

    repository = app.state.ingestion_repository
    assert _combined_into(app, second) is None
    assert repository.get_study_revision(slides).canonical_derived_path == old_slides
    assert repository.get_study_revision(transcript).canonical_derived_path == old_transcript
    assert old_slides.read_bytes() == b"%PDF hour one slides"
    assert old_transcript.read_bytes() == b"hour two words"
    assert not build_slide_destination(settings, HOUR_ONE, (HOUR_ONE, HOUR_TWO)).exists()
    if fault == "destination_differs":
        assert combined.read_bytes() == b"the owner's own notes"


def test_separating_returns_the_last_hour_to_its_own_folder(tmp_path):
    app, groups, (first, second) = _app(tmp_path)
    settings = app.state.settings
    groups.combine_next(first)
    group = (HOUR_ONE, HOUR_TWO)
    transcript = _filed(
        app,
        second,
        UploadKind.TRANSCRIPTS,
        build_transcript_destination(settings, HOUR_TWO, group),
        b"hour two words",
    )

    groups.separate_last(first)

    assert _combined_into(app, second) is None
    filed = app.state.ingestion_repository.get_study_revision(transcript).canonical_derived_path
    assert filed == build_transcript_destination(settings, HOUR_TWO)
    assert filed.read_bytes() == b"hour two words"


def test_slides_sent_to_the_second_hour_belong_to_the_combined_lecture(tmp_path):
    app, groups, (first, second) = _app(tmp_path)
    groups.combine_next(first)
    repository = app.state.ingestion_repository
    source = tmp_path / "slides.pptx"
    source.write_bytes(b"slides")
    batch = "late-slides-batch"
    staged = StagedUpload(batch, "late-slides", source, "a" * 64, 6, source.name)

    repository.finalize_batch(UploadKind.SLIDES, batch, [staged], lecture_id=second, decisions={})

    assert repository.require_item("late-slides").lecture_id == first


def test_lecture_pages_show_one_lecture_with_a_transcript_per_hour(tmp_path):
    app, groups, (first, second) = _app(tmp_path)
    groups.combine_next(first)
    client = TestClient(app)

    redirect = client.get(f"/lectures/{second}", follow_redirects=False)
    page = client.get(f"/lectures/{first}").text
    library = client.get("/lectures").text

    assert redirect.status_code == 303 and redirect.headers["location"] == f"/lectures/{first}"
    assert "Lectures 22 &amp; 23: Chronic Kidney Disease I &amp; II" in page
    assert page.count('data-kind="slides"') == 1
    assert page.count('data-kind="transcripts"') == 2
    assert f'data-lecture-id="{second}"' in page
    assert "Lecture 23: Chronic Kidney Disease II" in page
    assert f'href="/lectures/{second}"' not in library


def test_combine_and_separate_from_the_lecture_page(tmp_path):
    app, _, (first, second) = _app(tmp_path)
    client = TestClient(app)
    page = client.get(f"/lectures/{first}").text
    assert "Combine with Lecture 23" in page
    token = client.cookies["study_hub_csrf"]

    combined = client.post(
        f"/lectures/{first}/combine-next", data={"csrf_token": token}, follow_redirects=False
    )
    assert combined.status_code == 303
    assert _combined_into(app, second) == first
    assert "Separate Lecture 23" in client.get(f"/lectures/{first}").text

    separated = client.post(
        f"/lectures/{first}/separate-last", data={"csrf_token": token}, follow_redirects=False
    )
    assert separated.status_code == 303
    assert _combined_into(app, second) is None


def test_combining_requires_the_form_token(tmp_path):
    app, _, (first, second) = _app(tmp_path)

    response = TestClient(app).post(f"/lectures/{first}/combine-next", data={})

    assert response.status_code == 403
    assert _combined_into(app, second) is None
