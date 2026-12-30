"""Uploading a class syllabus, and what School Scout's reading of it may change."""

from datetime import UTC, datetime
from io import BytesIO
from zipfile import ZipFile

import anyio
import pymupdf
import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp.exceptions import ToolError

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.grades.syllabus_text import SyllabusUnreadable, syllabus_text
from oms_hub.hub_mcp import HubClient, build_server
from oms_hub.repositories import LectureInput
from oms_hub.syllabi_due import due, report

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
FILLER = "Students attend every session. " * 20
RULES = {"overall_gate": 70, "exam_gate": None, "practical_gate": 80, "quizzes_dropped": 2}


def _p(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def docx(*blocks):
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{WORD}"><w:body>{"".join(blocks)}{_p(FILLER)}'
            "</w:body></w:document>",
        )
    return file.getvalue()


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
    for exam in (1, 2):
        app.state.catalog_repository.upsert_lecture(LectureInput("Endo", exam, exam, "T", "", None))
    with TestClient(app) as client:
        client.post("/api/grades/tracker-courses")
        yield client
    app.state.database.close()


def _upload(hub, content=None, name="Endo Syllabus.docx"):
    response = hub.post(
        "/api/grades/courses/1/syllabus", files={"file": (name, content or docx())}
    )
    assert response.status_code == 201, response.text
    return response.json()["syllabus"]


def _read(hub, syllabus, items=(), rules=None, to_check=()):
    response = hub.post(
        f"/api/grades/syllabi/{syllabus['id']}/reading",
        json={"items": list(items), "rules": rules, "to_check": list(to_check)},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _exam(name, points=40):
    return {"category": "exam", "name": name, "points": points}


def _class(hub):
    return hub.get("/api/grades").json()["courses"][0]


def test_word_tables_keep_each_row_on_one_line():
    row = f"<w:tr><w:tc>{_p('Quizzes')}</w:tc><w:tc>{_p('~9')}{_p('each')}</w:tc></w:tr>"
    text = syllabus_text("s.DOCX", docx(_p("Grading"), f"<w:tbl>{row}</w:tbl>"))
    assert text.splitlines()[:2] == ["Grading", "Quizzes | ~9 each"]


def test_reads_a_pdf():
    with pymupdf.open() as document:
        document.new_page().insert_textbox((50, 50, 500, 700), "Exam 1 is 40 points. " * 20)
        assert "Exam 1 is 40 points." in syllabus_text("s.pdf", document.tobytes())


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("s.doc", b"x", "Word"),
        ("s.docx", b"not a zip", "could not be opened"),
        ("s.pdf", b"not a pdf", "could not be opened"),
    ],
)
def test_refuses_unusable_files(name, content, reason):
    with pytest.raises(SyllabusUnreadable, match=reason):
        syllabus_text(name, content)


def test_refuses_a_scan(hub):
    with pymupdf.open() as document:
        document.new_page()
        files = {"file": ("scan.pdf", document.tobytes())}
    response = hub.post("/api/grades/courses/1/syllabus", files=files)
    assert (response.status_code, "no readable text" in response.json()["detail"]) == (422, True)


def test_upload_waits_downloads_and_can_be_removed(hub):
    content = docx()
    syllabus = _upload(hub, content)
    assert (syllabus["filename"], syllabus["read_at"]) == ("Endo Syllabus.docx", None)
    (task,) = hub.get("/api/grades/syllabi").json()
    assert (task["class_name"], task["exams_in_study_hub"]) == ("Endo", ["Exam 1", "Exam 2"])

    file = hub.get("/api/grades/courses/1/syllabus/file")
    assert file.content == content
    assert file.headers["content-disposition"].startswith("attachment;")

    assert hub.delete("/api/grades/courses/1/syllabus").json()["syllabus"] is None
    assert hub.get("/api/grades/syllabi").json() == []
    assert hub.get("/api/grades/courses/1/syllabus/file").status_code == 404


def test_reading_fills_in_a_new_class(hub):
    done = _read(
        hub,
        _upload(hub),
        [
            _exam("Written Exam 1"),
            _exam("Written Exam 2", 38),
            {"category": "quiz", "name": "Quiz", "count": 9, "points": 2},
            {"category": "practical", "name": "OSCE", "counts": False},
        ],
        RULES,
        ["About 9\nquizzes."],
    )
    assert {rule: done[rule] for rule in RULES} == RULES
    assert [(i["name"], i["points"]) for i in done["items"][:3]] == [
        ("Exam 1", 40),
        ("Exam 2", 38),
        ("OSCE", None),
    ]
    assert len(done["items"]) == 12
    assert "Added 9 quizzes, 2 points each" in done["syllabus"]["filled"]
    assert done["syllabus"]["to_check"] == ["About 9 quizzes."]
    assert hub.get("/api/grades/syllabi").json() == []


def test_exams_with_other_names_pair_in_order(hub):
    done = _read(hub, _upload(hub), [_exam("Module 5 Exam", 48), _exam("Module 6 Exam", 50)])
    assert [(i["name"], i["points"]) for i in done["items"]] == [
        ("Module 5 Exam", 48),
        ("Module 6 Exam", 50),
    ]
    assert done["overall_gate"] == 70


def test_exams_that_cannot_be_matched_are_left_for_the_owner(hub):
    done = _read(hub, _upload(hub), [_exam("Midterm")])
    assert [(i["name"], i["points"]) for i in done["items"]] == [("Exam 1", None), ("Exam 2", None)]
    assert "Midterm" in done["syllabus"]["to_check"][0]


def test_an_exam_the_tracker_lacks_is_added(hub):
    done = _read(hub, _upload(hub), [_exam("Exam 1"), _exam("Exam 2"), _exam("Exam 3")])
    assert [i["name"] for i in done["items"]] == ["Exam 1", "Exam 2", "Exam 3"]


def test_a_new_syllabus_never_changes_scores_points_or_rules(hub):
    quiz = {"category": "quiz", "name": "Quiz", "count": 3, "points": 2}
    _read(hub, _upload(hub), [_exam("Exam 1"), quiz], RULES)
    exam = _class(hub)["items"][0]["id"]
    hub.patch(f"/api/grades/items/{exam}", json={"earned": 31, "counted_points": 38})
    hub.patch("/api/grades/courses/1", json={"quizzes_dropped": 3})
    before = _class(hub)

    after = _read(hub, _upload(hub), [_exam("Exam 1", 45), {**quiz, "count": 4}], RULES)

    assert {**after, "syllabus": None} == {**before, "syllabus": None}
    assert after["syllabus"]["filled"] == []
    notes = "\n".join(after["syllabus"]["to_check"])
    for part in ("says 45 points", "says 2, and this class has 3", "not added: Quiz 4", "Exam 2"):
        assert part in notes


def test_a_reading_is_saved_once_and_only_for_the_current_file(hub):
    old = _upload(hub)
    new = _upload(hub)
    body = {"items": [], "rules": None, "to_check": []}
    assert hub.post(f"/api/grades/syllabi/{old['id']}/reading", json=body).status_code == 404
    _read(hub, new)
    assert hub.post(f"/api/grades/syllabi/{new['id']}/reading", json=body).status_code == 409


def test_school_scout_reads_and_saves_through_its_tools(hub):
    server = build_server(HubClient("http://testserver", TestClient(hub.app)))

    def call(tool, **arguments):
        _, structured = anyio.run(server.call_tool, tool, arguments)
        return structured.get("result", structured)

    lines = [f"Line {number} " + "x" * 90 for number in range(300)]
    _upload(hub, docx(*map(_p, lines)))
    (task,) = call("waiting_syllabi")
    parts = [
        call("read_syllabus", syllabus_id=task["syllabus_id"], part=part + 1)["text"]
        for part in range(task["parts"])
    ]
    assert len(parts) == 3
    assert "".join(parts).splitlines()[:300] == lines

    saved = call(
        "save_syllabus",
        syllabus_id=task["syllabus_id"],
        items=[_exam("Exam 1"), _exam("Exam 2")],
        rules=RULES,
        to_check=[],
    )
    assert saved["class_name"] == "Endo"
    assert "Exam 1: 40 points" in saved["filled"]
    assert call("waiting_syllabi") == []
    with pytest.raises(ToolError, match="already read"):
        call("save_syllabus", syllabus_id=task["syllabus_id"], items=[], rules=None, to_check=[])
    with pytest.raises(ToolError, match="not a syllabus_id"):
        call("read_syllabus", syllabus_id="../courses")


def test_the_check_wakes_school_scout_only_for_recent_uploads():
    row = {"syllabus_id": "a", "uploaded_at": "2027-01-04T12:00:00+00:00"}
    assert due([row], datetime(2027, 1, 4, 13, tzinfo=UTC)) == [row]
    assert report(due([row], datetime(2027, 1, 5, 13, tzinfo=UTC))) == '{"wakeAgent": false}'
    assert report([row]).splitlines()[0] == "Syllabi to read now:"
