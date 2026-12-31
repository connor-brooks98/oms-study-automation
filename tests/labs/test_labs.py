"""Lab slides for EPC and OPP: naming, the PDF, filing, renaming and deleting."""

from io import BytesIO

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pptx import Presentation

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.labs.names import lab_name, read_lab_name

NAME = "Lab 09 - Clinical Prep 1"


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("LAB 9_ Clinical Prep 1.pptx", (9, "Clinical Prep 1")),
        (
            "LAB 9: Clinical Prep 1 (Head and Neck)- Lab.pptx",
            (9, "Clinical Prep 1 (Head and Neck)"),
        ),
        (
            "LAB 10_ Clinical Prep 2 (Extremities)- Lab 2.pptx",
            (10, "Clinical Prep 2 (Extremities)"),
        ),
        ("lab 12:Clinical Prep 4.PPTX", (12, "Clinical Prep 4")),
        ("LAB9 -  Clinical  Prep 1.pptx", (9, "Clinical Prep 1")),
        ("Lab 1 Upper Cross F26.pptx", (1, "Upper Cross")),
        ("Lab 3- The Scoliotic Curve - F26 (2).pptx", (3, "The Scoliotic Curve")),
        ("Lab 12 - HVLA of the Cervical Spine & UE.pptx", (12, "HVLA of the Cervical Spine & UE")),
        ("Lec 8, CIS 5, Lab 4.pptx", (4, "Lec 8, CIS 5")),
        ("LAB_7.pptx", (7, "")),
        ("Abdominal Exam Lab.pptx", (None, "Abdominal Exam Lab")),
        ("Labor and Delivery Skills S27.pptx", (None, "Labor and Delivery Skills")),
    ],
)
def test_the_file_name_says_which_lab(filename, expected):
    assert read_lab_name(filename) == expected


def test_lab_names_match_the_lecture_folder_style():
    assert lab_name(9, "Clinical Prep 1") == NAME
    assert lab_name(7, "") == "Lab 07"
    assert lab_name(None, "Abdominal Exam") == "Abdominal Exam"
    assert "/" not in lab_name(3, "../../Neck/Back")


def pdf_bytes(text="lab"):
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), text)
        return document.tobytes()


def pptx_bytes(title="Clinical Prep"):
    file, deck = BytesIO(), Presentation()
    deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = title
    deck.save(file)
    return file.getvalue()


class Converter:
    """Stands in for LibreOffice."""

    fail = False

    def convert(self, source, destination):
        if self.fail:
            raise RuntimeError("LibreOffice stopped")
        destination.write_bytes(pdf_bytes())


@pytest.fixture
def hub(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            study_root=tmp_path / "OMS-II",
            course_folders={"OPP": "OPP IV"},
        )
    )
    app.state.labs._converter = Converter()
    app.state.jobs = []
    app.state.labs._submit = app.state.jobs.append
    with TestClient(app) as client:
        yield client
    app.state.database.close()


def _upload(hub, content=None, name="LAB 9_ Clinical Prep 1.pptx", subject="OPP"):
    return hub.post(f"/api/labs/{subject}", files={"file": (name, content or pptx_bytes())})


def _run(hub):
    jobs = hub.app.state.jobs
    while jobs:
        jobs.pop(0)()


def _ready(hub, **options):
    response = _upload(hub, **options)
    assert response.status_code == 202, response.text
    _run(hub)
    return response.json()["id"]


def _decks(hub, subject="OPP"):
    courses = {row["subject"]: row for row in hub.get("/api/labs").json()["courses"]}
    return courses[subject]["decks"]


def _files(root):
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def test_a_lab_gets_its_pdf_and_is_filed_in_the_course_folder(hub, tmp_path):
    response = _upload(hub)
    assert response.json()["state"] == "converting"
    _run(hub)

    (deck,) = _decks(hub)
    assert (deck["state"], deck["number"], deck["name"]) == ("ready", 9, NAME)
    assert _decks(hub, "EPC") == []
    folder = f"OPP IV/Labs/{NAME}"
    assert _files(tmp_path / "OMS-II") == [f"{folder}/{NAME}.pdf", f"{folder}/{NAME}.pptx"]
    # It is not a lecture, so it appears nowhere among them.
    assert hub.get("/api/lectures").json() == []

    pdf = hub.get(f"/labs/decks/{deck['id']}/pdf")
    assert pdf.content.startswith(b"%PDF-")
    assert pdf.headers["content-disposition"].startswith("inline")
    original = hub.get(f"/labs/decks/{deck['id']}/original")
    assert original.headers["content-disposition"].startswith("attachment")


def test_a_pdf_upload_is_filed_without_conversion(hub, tmp_path):
    hub.app.state.labs._converter.fail = True
    _ready(hub, content=pdf_bytes(), name="Lab 2 Neck.pdf", subject="EPC")
    assert _decks(hub, "EPC")[0]["state"] == "ready"
    name = "Lab 02 - Neck"
    assert _files(tmp_path / "OMS-II") == [f"EPC/Labs/{name}/{name}.pdf"]


@pytest.mark.parametrize(
    ("options", "status"),
    [
        ({"subject": "Cardio"}, 404),
        ({"name": "LAB 9.docx"}, 422),
        ({"content": b"not a PowerPoint"}, 422),
    ],
)
def test_wrong_uploads_are_refused_and_leave_nothing(hub, tmp_path, options, status):
    assert _upload(hub, **options).status_code == status
    assert _decks(hub) == []
    assert _files(tmp_path / "data" / "artifacts") == []


def test_the_size_limit_applies(hub):
    hub.app.state.settings.max_upload_file_bytes = 1000
    assert _upload(hub).status_code == 422


def test_the_same_file_or_the_same_lab_is_not_added_twice(hub):
    content = pptx_bytes()
    _ready(hub, content=content)
    same_file = _upload(hub, content=content, name="LAB 10 Other.pptx")
    assert (same_file.status_code, same_file.json()["detail"]) == (
        409,
        f"{NAME} already has this exact file.",
    )
    same_lab = _upload(hub, content=pptx_bytes("Revised"), name="lab 9 clinical prep 1.pptx")
    assert same_lab.status_code == 409
    assert len(_decks(hub)) == 1


def test_a_failed_pdf_can_be_tried_again(hub):
    converter = hub.app.state.labs._converter
    converter.fail = True
    deck_id = _ready(hub)
    (deck,) = _decks(hub)
    assert (deck["state"], deck["error"]) == ("failed", "LibreOffice stopped")
    assert hub.get(f"/labs/decks/{deck_id}/pdf").status_code == 409

    converter.fail = False
    assert hub.post(f"/api/labs/decks/{deck_id}/retry").status_code == 202
    _run(hub)
    assert _decks(hub)[0]["state"] == "ready"
    assert hub.post(f"/api/labs/decks/{deck_id}/retry").status_code == 409


def test_a_restart_goes_on_with_unfinished_labs(hub):
    _upload(hub)
    hub.app.state.jobs.clear()
    hub.app.state.labs.resume()
    _run(hub)
    assert _decks(hub)[0]["state"] == "ready"


def test_renaming_moves_only_the_hubs_files(hub, tmp_path):
    deck_id = _ready(hub)
    labs = tmp_path / "OMS-II" / "OPP IV" / "Labs"
    (labs / NAME / "my notes.txt").write_text("mine")

    body = {"number": 10, "title": "Clinical Prep 2"}
    assert hub.patch(f"/api/labs/decks/{deck_id}", json=body).json()["name"] == (
        "Lab 10 - Clinical Prep 2"
    )
    new = "Lab 10 - Clinical Prep 2"
    assert _files(labs) == [f"{NAME}/my notes.txt", f"{new}/{new}.pdf", f"{new}/{new}.pptx"]
    empty = hub.patch(f"/api/labs/decks/{deck_id}", json={"number": None, "title": " "})
    assert empty.status_code == 422


def test_deleting_keeps_files_that_are_not_the_hubs(hub, tmp_path):
    deck_id = _ready(hub)
    folder = tmp_path / "OMS-II" / "OPP IV" / "Labs" / NAME
    # The owner annotated the PDF.
    (folder / f"{NAME}.pdf").write_bytes(b"annotated")
    assert hub.delete(f"/api/labs/decks/{deck_id}").status_code == 204
    assert _decks(hub) == []
    assert _files(folder) == [f"{NAME}.pdf"]
    assert _files(tmp_path / "data" / "artifacts") == []


def test_a_file_already_in_oms_ii_is_never_replaced(hub, tmp_path):
    folder = tmp_path / "OMS-II" / "OPP IV" / "Labs" / NAME
    folder.mkdir(parents=True)
    (folder / f"{NAME}.pdf").write_bytes(b"mine")
    _ready(hub)
    (deck,) = _decks(hub)
    assert deck["state"] == "failed"
    assert "is not Study Hub's file" in deck["error"]
    assert (folder / f"{NAME}.pdf").read_bytes() == b"mine"
    assert _files(folder) == [f"{NAME}.pdf"]


def test_nothing_changes_while_the_pdf_is_being_made(hub):
    deck_id = _upload(hub).json()["id"]
    assert hub.delete(f"/api/labs/decks/{deck_id}").status_code == 409
    body = {"number": 1, "title": "x"}
    assert hub.patch(f"/api/labs/decks/{deck_id}", json=body).status_code == 409


def test_the_page_has_a_section_for_each_course(hub):
    page = hub.get("/labs").text
    assert "EPC labs" in page
    assert "OPP IV labs" in page
