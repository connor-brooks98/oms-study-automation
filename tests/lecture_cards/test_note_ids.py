import pytest

from oms_hub.lecture_cards.note_ids import add_to_list, list_file, with_note_ids

FALL = "Lecture 40:\nnid:1,2\n\nLecture 42:\nnid:5\n\nmy own words\n"


def test_a_new_lecture_goes_in_its_place_and_nothing_else_changes():
    assert with_note_ids("", [40], [1, 2]) == "Lecture 40:\nnid:1,2\n\n"
    assert with_note_ids(FALL, [41], [3, 4]) == FALL.replace(
        "Lecture 42:", "Lecture 41:\nnid:3,4\n\nLecture 42:"
    )
    assert with_note_ids(FALL, [43], [6]) == FALL + "\nLecture 43:\nnid:6\n\n"
    assert with_note_ids("Lecture 1:\nnid:1", [2], [3]) == (
        "Lecture 1:\nnid:1\n\nLecture 2:\nnid:3\n\n"
    )


def test_ids_are_only_added_to_a_lecture_that_is_listed():
    assert with_note_ids(FALL, [40], [2, 3]) == FALL.replace("nid:1,2", "nid:1,2,3")
    assert with_note_ids(FALL, [40], [1]) == FALL
    assert with_note_ids("Lecture 04:\r\n\r\nnid:1\r\n", [4], [2]) == (
        "Lecture 04:\r\n\r\nnid:1,2\r\n"
    )


@pytest.mark.parametrize("heading", ["Lecture 22 & 23:", "## Lectures 22 and 23", "Lecture 22, 23"])
def test_a_heading_without_ids_and_a_combined_lecture(heading):
    text = f"{heading}\nLecture 24:\nnid:9\n"
    assert with_note_ids(text, [22, 23], [1]) == f"{heading}\nnid:1\nLecture 24:\nnid:9\n"
    assert with_note_ids(text, [22], [1]).startswith(
        f"{heading}\n\nLecture 22:\nnid:1\n\nLecture 24"
    )


def test_the_owners_own_file_is_found_whatever_its_name(tmp_path):
    assert list_file(tmp_path, ["Gastro", "GI"], 2) == (
        tmp_path / "GI" / "Exam 2" / "GI Exam 2 Anki Smart Search.md"
    )
    odd = tmp_path / "Cardio" / "Exam 1" / "Cardio Exam 1 Anking Smart Search NID's.md"
    odd.parent.mkdir(parents=True)
    odd.write_text(FALL)
    (odd.parent / "Notes.md").write_text("x")
    assert list_file(tmp_path, ["Cardio", "Cardio"], 1) == odd
    add_to_list(odd, [40], [7])
    assert odd.read_text() == FALL.replace("nid:1,2", "nid:1,2,7")
    assert sorted(path.name for path in odd.parent.iterdir()) == [odd.name, "Notes.md"]
