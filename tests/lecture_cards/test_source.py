import pymupdf
import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches

from oms_hub.lecture_cards.source import contact_sheets, cue_snippets, quoted_in, read_slides


def _add(slide, *runs):
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    for text, look in runs:
        run = box.text_frame.paragraphs[0].add_run()
        run.text = text
        run.font.bold = True if "bold" in look else None
        run.font.underline = True if "underline" in look else None
        if "red" in look:
            run.font.color.rgb = RGBColor(0xFF, 0, 0)
    return box


@pytest.fixture
def deck(tmp_path):
    show = Presentation()
    first = show.slides.add_slide(show.slide_layouts[6])
    _add(first, ("Digoxin ", ""), ("blocks", "red"), (" ", ""), ("the pump", "red bold"))
    _add(first, ("Plain words that fill the slide. " * 20, ""))
    second = show.slides.add_slide(show.slide_layouts[6])
    table = second.shapes.add_table(1, 1, Inches(1), Inches(1), Inches(3), Inches(1)).table
    table.cell(0, 0).text = "In a table"
    second.notes_slide.notes_text_frame.text = "Say this slowly"
    path = tmp_path / "slides.pptx"
    show.save(str(path))
    return path


def test_slide_text_keeps_its_marks_tables_and_notes(deck):
    slides = read_slides(deck)
    assert "## Slide 1\nDigoxin [RED]blocks [/RED][BOLD+RED]the pump[/BOLD+RED]" in slides.text
    assert "## Slide 2\nIn a table\n(Speaker notes) Say this slowly" in slides.text
    assert slides.marked["RED"] == "blocks | the pump"
    assert not slides.heavy


def test_a_mark_on_much_of_the_text_is_heavy(tmp_path):
    show = Presentation()
    slide = show.slides.add_slide(show.slide_layouts[6])
    _add(slide, ("Mostly bold text here", "bold"), (" and little plain", ""))
    path = tmp_path / "slides.pptx"
    show.save(str(path))
    assert read_slides(path).heavy == {"BOLD"}


def test_a_pdf_keeps_red_and_bold_and_becomes_numbered_sheets(tmp_path):
    path = tmp_path / "slides.pdf"
    with pymupdf.open() as document:
        for number in range(13):
            page = document.new_page(width=720, height=405)
            page.insert_text((50, 50), f"Plain {number}")
            page.insert_text((50, 90), "Stressed", color=(1, 0, 0), fontname="hebo")
        document.save(path)
    slides = read_slides(path)
    assert "[BOLD+RED]Stressed[/BOLD+RED]" in slides.text
    sheets = contact_sheets(path)
    assert len(sheets) == 2
    assert all(sheet.startswith(b"\x89PNG") for sheet in sheets)


def test_cue_snippets_join_when_close_and_leave_the_rest_out():
    filler = "ordinary teaching words " * 40
    raw = f"{filler} I would star this one. Write this down. {filler} FYI only. {filler}"
    snippets = cue_snippets(raw)
    assert len(snippets) == 2
    assert "star this one. Write this down" in snippets[0]
    assert sum(map(len, snippets)) < len(raw) / 2


def test_quotes_match_whatever_the_punctuation_but_only_whole_words():
    assert quoted_in("don't forget THIS", ["So dont forget, this!"])
    assert not quoted_in("star", ["start here"])
    assert not quoted_in(" - ", ["anything"])
