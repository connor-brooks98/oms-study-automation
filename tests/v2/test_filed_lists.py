"""The running lists: a lecture is checked off only while its file is in the OMS-II folder."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oms_hub.filed_lists import Filed, file_state, filed_lists
from oms_hub.ingestion.domain import UploadKind
from tests.v2.test_combined_lectures import _app, _filed

SLIDES, TRANSCRIPTS = UploadKind.SLIDES, UploadKind.TRANSCRIPTS


def _states(app, kind):
    rows = filed_lists(app.state.database, app.state.settings)[kind]
    return {row.lecture_id: row.state for row in rows}


def test_slides_and_transcripts_are_checked_off_separately(tmp_path):
    app, _, (first, second) = _app(tmp_path)
    _filed(app, first, SLIDES, tmp_path / "OMS-II" / "a.pdf", b"slides")

    assert _states(app, SLIDES) == {first: Filed.FILED, second: Filed.MISSING}
    assert _states(app, TRANSCRIPTS) == {first: Filed.MISSING, second: Filed.MISSING}


def test_a_file_that_leaves_the_folder_is_no_longer_checked_off(tmp_path):
    app, _, (first, _) = _app(tmp_path)
    filed = tmp_path / "OMS-II" / "a.pdf"
    _filed(app, first, SLIDES, filed, b"slides")

    filed.write_bytes(b"cut")
    assert _states(app, SLIDES)[first] is Filed.CHANGED
    filed.unlink()
    assert _states(app, SLIDES)[first] is Filed.GONE


def test_a_combined_lecture_has_one_slides_row_and_a_transcript_row_per_hour(tmp_path):
    app, groups, (first, second) = _app(tmp_path)
    groups.combine_next(first)

    assert set(_states(app, SLIDES)) == {first}
    assert set(_states(app, TRANSCRIPTS)) == {first, second}


def test_a_file_waiting_in_icloud_counts_as_filed(tmp_path):
    (tmp_path / ".a.pdf.icloud").write_bytes(b"placeholder")
    assert file_state(tmp_path / "a.pdf", None, tmp_path) is Filed.FILED


def test_a_folder_that_cannot_be_read_is_not_a_missing_file(tmp_path, monkeypatch):
    gone = tmp_path / "gone"
    assert file_state(gone / "a.pdf", None, gone) is Filed.UNKNOWN

    def refused(_self):
        raise PermissionError

    monkeypatch.setattr(Path, "iterdir", refused)
    assert file_state(tmp_path / "a.pdf", None, tmp_path) is Filed.UNKNOWN


@pytest.fixture
def page(tmp_path):
    app, _, (first, second) = _app(tmp_path)
    _filed(app, first, SLIDES, tmp_path / "OMS-II" / "a.pdf", b"slides")
    lost = tmp_path / "OMS-II" / "b.txt"
    _filed(app, second, TRANSCRIPTS, lost, b"words")
    lost.unlink()
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        yield client


def test_page_shows_both_lists_and_what_to_look_at(page):
    answer = page.get("/lectures/filed")

    assert answer.status_code == 200
    assert re.findall(r'data-state="(\w+)"', answer.text) == ["filed", "missing", "missing", "gone"]
    assert "1 of 2 filed" in answer.text
    assert "1 file that Study Hub filed is no longer as it left it" in answer.text


def test_lecture_library_links_to_the_lists(page):
    assert 'href="/lectures/filed"' in page.get("/lectures").text


def test_a_lost_file_stays_filed_for_school_scout(page):
    """Nothing is fetched again by itself, so the steps School Scout reads don't change."""
    before = page.get("/api/lectures").json()
    page.get("/lectures/filed")
    assert page.get("/api/lectures").json() == before
