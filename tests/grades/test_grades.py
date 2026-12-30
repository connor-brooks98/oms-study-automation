"""Class grades: set up from the tracker, stored scores, and what the API refuses."""

import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.repositories import LectureInput


@pytest.fixture
def hub(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            study_root=tmp_path / "OMS-II",
        )
    )
    for subject, exam, lecture, date in (
        ("Endo", 1, 1, "2027-01-25"),
        ("Endo", 2, 9, "2027-02-22"),
        ("Endo", 2, 10, "2027-02-23"),
        ("Repro", 1, 1, None),
    ):
        app.state.catalog_repository.upsert_lecture(
            LectureInput(subject, exam, lecture, f"Topic {lecture}", "", date)
        )
    with TestClient(app) as client:
        yield client
    app.state.database.close()


def _class(hub, **body):
    response = hub.post("/api/grades/courses", json={"name": "Endo", **body})
    assert response.status_code == 201, response.text
    return response.json()


def _items(hub, course, **body):
    response = hub.post(f"/api/grades/courses/{course['id']}/items", json=body)
    assert response.status_code == 201, response.text
    return response.json()["items"]


def test_tracker_classes_come_with_their_exams_once(hub):
    assert hub.get("/api/grades").json() == {"courses": [], "new_subjects": ["Endo", "Repro"]}

    added = hub.post("/api/grades/tracker-courses").json()
    endo, repro = added["courses"]

    assert added["new_subjects"] == []
    assert (endo["name"], endo["overall_gate"], endo["exam_gate"]) == ("Endo", 70, 70)
    # Exam 2's lectures disagree on its date, so it shows none.
    assert [(item["name"], item["date"], item["points"]) for item in endo["items"]] == [
        ("Exam 1", "2027-01-25", None),
        ("Exam 2", None, None),
    ]
    assert [item["name"] for item in repro["items"]] == ["Exam 1"]
    assert hub.post("/api/grades/tracker-courses").json() == added


def test_scores_are_saved_and_can_be_cleared(hub):
    (exam,) = _items(hub, _class(hub), category="exam", name="Exam", points=40)
    url = f"/api/grades/items/{exam['id']}"

    assert hub.patch(url, json={"earned": 33.5}).json()["items"][0]["earned"] == 33.5
    assert hub.get("/api/grades").json()["courses"][0]["items"][0]["earned"] == 33.5
    assert hub.patch(url, json={"earned": None}).json()["items"][0]["earned"] is None


def test_a_score_needs_its_points(hub):
    (exam,) = _items(hub, _class(hub), category="exam", name="Exam")
    url = f"/api/grades/items/{exam['id']}"

    assert hub.patch(url, json={"earned": 30}).status_code == 409
    assert hub.patch(url, json={"earned": 30, "points": 40}).status_code == 200
    assert hub.patch(url, json={"points": None}).status_code == 409
    assert hub.get("/api/grades").json()["courses"][0]["items"][0]["points"] == 40


def test_dropped_questions_are_kept_beside_the_syllabus_points(hub):
    (exam,) = _items(hub, _class(hub), category="exam", name="Exam", points=40)
    url = f"/api/grades/items/{exam['id']}"

    refused = hub.patch(url, json={"dropped_right": 1})
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Only 0 dropped, so 1 of them can't be right."

    report = {"counted_points": 38, "earned": 30, "dropped_right": 2}
    saved = hub.patch(url, json=report).json()["items"][0]
    assert {key: saved[key] for key in report} == report
    assert saved["points"] == 40
    assert hub.patch(url, json={"dropped_right": 3}).status_code == 409
    assert hub.patch(url, json={"counted_points": 39}).status_code == 409


@pytest.mark.parametrize("body", [{"earned": -1}, {"points": 0}, {"name": " "}, {"grade": 1}])
def test_bad_scores_are_refused(hub, body):
    (exam,) = _items(hub, _class(hub), category="exam", name="Exam", points=40)
    assert hub.patch(f"/api/grades/items/{exam['id']}", json=body).status_code == 422


def test_several_assignments_are_numbered_on_from_the_last(hub):
    course = _class(hub)
    _items(hub, course, category="quiz", name="Lab Quiz", count=2, points=2)
    items = _items(hub, course, category="quiz", name="Lab Quiz", count=2, points=2)
    assert [item["name"] for item in items] == [f"Lab Quiz {number}" for number in range(1, 5)]


def test_exams_added_by_hand_take_their_date_from_the_tracker(hub):
    items = _items(hub, _class(hub, subject="Endo"), category="exam", name="Written Exam", count=2)
    assert [item["date"] for item in items] == ["2027-01-25", None]


def test_rules_change_and_a_name_is_used_once(hub):
    course = _class(hub)
    url = f"/api/grades/courses/{course['id']}"
    changed = hub.patch(url, json={"quizzes_dropped": 2, "exam_gate": None}).json()
    assert (changed["name"], changed["quizzes_dropped"], changed["exam_gate"]) == ("Endo", 2, None)
    assert changed["overall_gate"] == 70

    assert hub.post("/api/grades/courses", json={"name": "ENDO"}).status_code == 409
    other = _class(hub, name="Repro")
    renamed = hub.patch(f"/api/grades/courses/{other['id']}", json={"name": "endo"})
    assert renamed.status_code == 409


def test_deleting_a_class_deletes_its_scores(hub):
    course = _class(hub)
    (exam,) = _items(hub, course, category="exam", name="Exam", points=40)
    assert hub.delete(f"/api/grades/courses/{course['id']}").status_code == 204
    assert hub.delete(f"/api/grades/items/{exam['id']}").status_code == 404
    assert hub.get("/api/grades").json()["courses"] == []


def test_pages_open_by_class_name(hub):
    _class(hub, name="EPC IV")
    assert "Grades" in hub.get("/grades").text
    assert "EPC IV" in hub.get("/grades/epc-iv").text
    assert hub.get("/grades/nothing").status_code == 404
    assert hub.get("/api/grades").headers["Cache-Control"] == "private, no-store"
