import pytest

from oms_hub.boards.anki_sync import AnkiError, AnkiUnavailable
from oms_hub.domain import LectureKey
from oms_hub.lecture_cards.anki_deck import (
    NOTE_TYPE,
    NewNote,
    Receipt,
    add_deck,
    image_tag,
    note_picture,
    target,
)
from tests.lecture_cards.fake_anki import DeckAnki

GI = target([LectureKey("Gastro", 1, 2, "Pathology: Oral Cavity & Esophagus")])


@pytest.fixture
def anki():
    return DeckAnki()


@pytest.fixture
def notes(tmp_path):
    gif = tmp_path / "lmu_gi_exam1_lec02_abc.gif"
    gif.write_bytes(b"GIF89a")
    return [
        NewNote("<b>A</b> is {{c1::one}}", f"why<br><br>{image_tag(gif.name)}", 1, files=(gif,)),
        NewNote("B has {{c1::x}} and {{c2::y}}", image_tag("it's.png"), 2),
    ]


def _receipt(where=GI):
    return Receipt(deck=where.deck, anking_tag=where.anking_tag)


def test_names_follow_the_owners_decks_and_tags():
    assert GI.deck == "LMU_OMS_II::GI::Exam_1::Lecture_02_Pathology_Oral_Cavity_and_Esophagus"
    assert GI.custom_tags == (
        "AnkiHub_Subdeck::LMU_OMS_II::GI::Exam_1::Lecture_02_Pathology_Oral_Cavity_and_Esophagus",
        "C_GI",
    )
    assert GI.anking_tag == (
        "AnkiHub_Optional::LMU_OMS_II::GI::Exam_1::Lec_02_Pathology_Oral_Cavity_and_Esophagus::Picks"
    )
    opp = target([LectureKey("Opp", 2, 11, "HVLA: Crohn's")])
    assert opp.deck == "LMU_OMS_II::OPP_IV::Exam_2::Lecture_11_HVLA_Crohns"
    assert opp.custom_tags == (
        "AnkiHub_Subdeck::OMS_II_Fall_2026::OPP_IV::Exam_2::Lecture_11_HVLA_Crohns",
        "C_OPP",
    )
    assert target([LectureKey("Epc Iv", 1, 1, "X")]).deck.startswith("LMU_OMS_II::EPC_IV::")
    hours = [LectureKey("Renal", 2, 22, "CKD I"), LectureKey("Renal", 2, 23, "CKD II")]
    assert target(hours).deck == "LMU_OMS_II::Renal::Exam_2::Lecture_22_and_23_CKD_I_and_II"


@pytest.mark.parametrize(
    ("subject", "tag"),
    [
        ("Msk", "C_MSK"),
        ("MSK", "C_MSK"),
        ("Heme/Lymph", "C_heme"),
        ("Hemelymph", "C_heme"),
        ("Cardio", "C_cardio"),
        ("Neuro", "C_neuro"),
        ("Clin Neuro", "C_neuro"),
        ("Epc Iv", "C_EPC"),
        ("EPC", "C_EPC"),
        ("Opp", "C_OPP"),
        ("Gastro", "C_GI"),
        ("Endo", "C_endo"),
        ("Integ", "C_integ"),
        ("Repro", "C_repro"),
        ("Resp", "C_resp"),
        ("Renal", "C_renal"),
        ("Behavioral", "C_BehMed"),
        ("Ethics", "C_Ethics"),
    ],
)
def test_custom_cards_get_one_tag_per_class(subject, tag):
    assert target([LectureKey(subject, 1, 2, "X")]).custom_tags[1] == tag


def test_a_lecture_keeps_the_deck_it_already_has():
    exam = "LMU_OMS_II::GI::Exam_1::"
    key = [LectureKey("Gastro", 1, 2, "Oral")]
    others = [exam + "Lecture_02_and_03_Both", exam + "Lecture_20_X", exam + "Lecture_02_A::Sub"]
    assert target(key, others).deck == exam + "Lecture_02_Oral"
    old = target(key, [*others, exam + "Lecture_2:_Old title"])
    assert old.deck == exam + "Lecture_2:_Old title"
    assert old.custom_tags[0].endswith("::Lecture_2:_Old_title")
    with pytest.raises(AnkiError, match="more than one deck"):
        target(key, [exam + "Lecture_02_A", exam + "Lec_02_B"])


def test_picks_go_below_the_lectures_own_tag():
    exam = "AnkiHub_Optional::LMU_OMS_II::GI::Exam_1::"
    key = [LectureKey("Gastro", 1, 2, "Pathology of the Oral Cavity")]
    names = [exam + "Lec_02_Oral_Path", exam + "Lec_02_Oral_Path::Picks", exam + "Lec_20_X"]
    assert target(key, tags=names).anking_tag == exam + "Lec_02_Oral_Path::Picks"
    with pytest.raises(AnkiError, match="more than one tag"):
        target(key, tags=[*names, exam + "Lec_2_Other"])
    renamed = target(key, (), [*names, exam + "Lec_2_Other"], lambda tag: "Oral" in tag)
    assert renamed.anking_tag == exam + "Lec_02_Oral_Path::Picks"


def test_custom_notes_are_added_and_anking_notes_only_tagged(anki, notes):
    kept = anki.add("AnKing {{c1::z}}", tags=["#AK"])
    receipt = _receipt()
    add_deck(anki.client(), GI, notes, [kept], receipt)
    assert (receipt.done, receipt.tagged, receipt.failed) == (True, 1, [])
    first, second = (anki.notes[note_id] for note_id in receipt.added.values())
    assert first["deck"] == second["deck"] == GI.deck
    assert first["tags"] == list(GI.custom_tags)
    assert first["fields"]["Extra"]["value"].startswith(
        'why<br><br><img src="lmu_gi_exam1_lec02_abc.gif"'
    )
    assert second["fields"]["Extra"]["value"].startswith('<img src="it\'s.png"')
    added = [params["note"] for action, params in anki.calls if action == "addNote"]
    assert {note["modelName"] for note in added} == {NOTE_TYPE}
    assert all(set(note["fields"]) == {"Text", "Extra"} for note in added)
    assert anki.notes[kept]["tags"] == ["#AK", GI.anking_tag]
    assert anki.notes[kept]["deck"] == "AnKing Step Deck"


def test_a_picture_that_anki_renames_is_still_found(anki, notes):
    anki.media[notes[0].files[0].name] = b"another picture"
    receipt = _receipt()
    add_deck(anki.client(), GI, notes, [], receipt)
    back = anki.notes[receipt.added[notes[0].text]]["fields"]["Extra"]["value"]
    assert 'src="renamed-lmu_gi_exam1_lec02_abc.gif"' in back


def test_a_second_try_adds_only_what_is_missing(anki, notes):
    anki.drop_on = ("addNote", 1)
    receipt = _receipt()
    with pytest.raises(AnkiUnavailable):
        add_deck(anki.client(), GI, notes, [], receipt)
    assert (len(receipt.added), receipt.done) == (1, False)
    anki.closed, anki.drop_on = False, None
    # Even when the first answer was lost, the note is recognized by its text.
    again = _receipt()
    add_deck(anki.client(), GI, notes, [], again)
    assert again.done and len(anki.notes) == 2


def test_an_earlier_deck_for_the_lecture_stops_the_import(anki, notes):
    anki.add("older {{c1::card}}", tags=GI.custom_tags, deck=GI.deck)
    anki.add("AnKing", tags=[GI.anking_tag])
    before = dict(anki.notes)
    with pytest.raises(AnkiError, match="1 custom notes and 1 tagged"):
        add_deck(anki.client(), GI, notes, [], _receipt())
    assert anki.notes == before
    assert not {action for action, _ in anki.calls} & {"addNote", "createDeck", "storeMediaFile"}


def test_what_anki_refuses_is_listed(anki, notes):
    anki.add(notes[0].text)
    receipt = _receipt()
    add_deck(anki.client(), GI, notes, [5], receipt)
    assert not receipt.done and len(receipt.added) == 1
    assert "duplicate" in receipt.failed[0] and "note 5" in receipt.failed[1]


def test_a_missing_note_type_stops_before_anything_is_written(anki, notes):
    anki.models = {"Cloze": ["Text", "Back Extra"]}
    with pytest.raises(AnkiError, match="note type"):
        add_deck(anki.client(), GI, notes, [], _receipt())
    assert [action for action, _ in anki.calls] == ["modelNames"]


def test_notes_can_not_be_changed_or_deleted(anki):
    for action in ("deleteNotes", "updateNoteFields", "removeTags", "deleteDecks", "changeDeck"):
        with pytest.raises(ValueError, match="not allowed"):
            anki.client().invoke(action)


def test_the_first_usable_picture_of_a_note_is_taken(anki):
    anki.media = {"a b.png": b"png", "x.svg": b"<svg>"}
    extra = '<img src="http://x/y.png"><img src="x.svg"><IMG class=z src="a%20b.png">'
    note = anki.add("t", extra=extra)
    assert note_picture(anki.client(), note) == ("a b.png", b"png")
    assert note_picture(anki.client(), anki.add("u", extra="none")) is None
    assert note_picture(anki.client(), 5) is None
