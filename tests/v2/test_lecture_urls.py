"""Lecture pages have readable addresses, and the ones with an ID lead to them."""

import pytest
from fastapi.testclient import TestClient

from oms_hub.models import LectureModel
from oms_hub.web.lecture_urls import course_slug
from tests.v2.test_combined_lectures import _app


@pytest.fixture
def hub(tmp_path):
    app, groups, ids = _app(tmp_path)
    with app.state.database.session() as session:
        for lecture_id in ids:
            session.get(LectureModel, lecture_id).subject = "Endo"
    return TestClient(app), app, groups, ids


def _leads_to(client, url):
    answer = client.get(url, follow_redirects=False)
    return answer.headers["location"] if answer.status_code == 303 else answer.status_code


def test_course_names_are_spelled_out():
    names = ["Endo", "Heme/Lymph", "Epc Iv", "OPP", "Behavioral", "!"]
    assert [course_slug(name) for name in names] == [
        "endocrine",
        "heme-lymph",
        "epc-iv",
        "opp",
        "behavioral",
        "course",
    ]


def test_old_and_short_addresses_lead_to_the_readable_one(hub):
    client, _, _, (first, _) = hub
    assert _leads_to(client, f"/lectures/{first}") == "/lectures/endocrine/22"
    assert _leads_to(client, f"/lectures/{first}/cards") == "/lectures/endocrine/22/anki"
    assert _leads_to(client, "/lectures/Endo/22") == "/lectures/endocrine/22"
    assert _leads_to(client, "/lectures/endo/22/anki") == "/lectures/endocrine/22/anki"
    assert "Chronic Kidney Disease I" in client.get("/lectures/endocrine/22").text
    assert "Anki deck" in client.get("/lectures/endocrine/22/anki").text
    for missing in ("/lectures/endocrine/99", "/lectures/other/22/anki", "/lectures/999"):
        assert _leads_to(client, missing) == 404


def test_every_hour_of_a_combined_lecture_leads_to_its_first(hub):
    client, _, groups, (first, second) = hub
    groups.combine_next(first)
    assert _leads_to(client, f"/lectures/{second}") == "/lectures/endocrine/22"
    assert _leads_to(client, "/lectures/endocrine/23") == "/lectures/endocrine/22"
    assert _leads_to(client, "/lectures/endocrine/23/anki") == "/lectures/endocrine/22/anki"


def test_a_number_used_by_two_exams_needs_the_exam(hub):
    client, app, _, (first, second) = hub
    with app.state.database.session() as session:
        other = session.get(LectureModel, second)
        other.exam_number, other.lecture_number = 7, 22
    assert _leads_to(client, f"/lectures/{second}") == "/lectures/endocrine/22?exam=7"
    assert _leads_to(client, f"/lectures/{second}/cards") == "/lectures/endocrine/22/anki?exam=7"
    assert "Chronic Kidney Disease II" in client.get("/lectures/endocrine/22?exam=7").text
    assert client.get("/lectures/endocrine/22/anki?exam=7").status_code == 200
    # Without the exam there is no telling which one is meant.
    assert _leads_to(client, "/lectures/endocrine/22") == "/lectures"
