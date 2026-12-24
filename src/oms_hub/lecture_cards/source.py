"""A lecture's slides and transcript as Claude reads them, with the slides' emphasis tagged.

Formatting becomes tags such as ``[RED]...[/RED]``. When one kind covers much of a deck it
says little about any single fact, so ``heavy`` names the kinds that need more than the mark.
Contact sheets show Claude what text extraction misses: stamps, and text inside pictures.
"""

import colorsys
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import Any

import pymupdf
from lxml import etree  # type: ignore[import-untyped]
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn

HEAVY_SHARE = 0.10
CUE_CONTEXT_CHARS = 160
SHEET_COLUMNS, SHEET_ROWS = 3, 4
SHEET_SLIDE_WIDTH = 620
CARD_SLIDE_WIDTH = 1400
_BOLD_FLAG = 16
_DIAGRAM_IDS = ".//{http://schemas.openxmlformats.org/drawingml/2006/diagram}relIds"
_CUES = re.compile(
    r"\bstar (?:this|that|it)|write (?:this|that|it|these) down"
    r"|\bknow (?:this|that|these|the|your|how|what)\b|(?:need|have) to know|should know"
    r"|make sure|I(?:'d| would) (?:star|know|write|ask)"
    r"|I (?:might|could|may|will|can|love to|like to) (?:ask|test)"
    r"|on (?:the|your|an|this) (?:exam|test|board)|\bexams?\b|\bboards?\b|step 1|comlex"
    r"|\bpracticals?\b"
    r"|test question|question (?:on|about)|remember|don.t forget|important|high.?yield"
    r"|key (?:point|thing)|take.?home|classic|buzz|underline|highlight|pay attention"
    r"|(?:don.t|do not) (?:need|have) to|(?:won.t|not (?:going to|gonna)) (?:ask|test|be)"
    r"|\bFYI\b|for your (?:information|reference)|don.t (?:worry|memori[sz]e)|skip"
    r"|beyond (?:the )?scope",
    re.I,
)


@dataclass(frozen=True)
class Words:
    text: str
    marks: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Slides:
    text: str
    # The marked words of each kind, joined, to check what Claude quotes.
    marked: dict[str, str]
    heavy: frozenset[str]


Lines = dict[int, list[list[Words]]]


def read_slides(path: Path) -> Slides:
    """``path`` is the uploaded PowerPoint, or a PDF when that is what was uploaded."""
    lines = _pptx_lines(path) if path.suffix.casefold() == ".pptx" else _pdf_lines(path)
    parts = []
    share: Counter[str] = Counter()
    marked: dict[str, list[str]] = {}
    total = 0
    for number, paragraphs in sorted(lines.items()):
        parts.append(f"## Slide {number}\n" + "\n".join(_tagged(line) for line in paragraphs))
        for words in (words for line in paragraphs for words in line):
            total += len(words.text)
            for kind in words.marks:
                share[kind] += len(words.text)
                marked.setdefault(kind, []).append(words.text.strip())
    return Slides(
        text="\n\n".join(parts),
        marked={kind: " | ".join(found) for kind, found in marked.items()},
        heavy=frozenset(kind for kind, size in share.items() if size > total * HEAVY_SHARE),
    )


def contact_sheets(pdf: Path) -> list[bytes]:
    """Every slide as a picture, twelve to a PNG, each with its number above it."""
    per_sheet = SHEET_COLUMNS * SHEET_ROWS
    sheets = []
    with pymupdf.open(pdf) as document:  # type: ignore[no-untyped-call]
        for start in range(0, len(document), per_sheet):
            numbers = range(start, min(start + per_sheet, len(document)))
            height = max(
                SHEET_SLIDE_WIDTH * document[n].rect.height / document[n].rect.width
                for n in numbers
            )
            with pymupdf.open() as sheet:  # type: ignore[no-untyped-call]
                page = sheet.new_page(
                    width=SHEET_COLUMNS * SHEET_SLIDE_WIDTH, height=SHEET_ROWS * (height + 28)
                )
                for place, number in enumerate(numbers):
                    left = place % SHEET_COLUMNS * SHEET_SLIDE_WIDTH
                    top = place // SHEET_COLUMNS * (height + 28)
                    page.insert_text((left + 6, top + 21), f"Slide {number + 1}", fontsize=20)
                    spot = pymupdf.Rect(  # type: ignore[no-untyped-call]
                        left, top + 28, left + SHEET_SLIDE_WIDTH - 6, top + 28 + height - 6
                    )
                    page.show_pdf_page(spot, document, number)
                sheets.append(page.get_pixmap().tobytes("png"))
    return sheets


def slide_picture(pdf: Path, number: int) -> bytes | None:
    """One whole slide as a JPEG for the back of a card, or None if there is no such slide."""
    with pymupdf.open(pdf) as document:  # type: ignore[no-untyped-call]
        if not 1 <= number <= len(document):
            return None
        page = document[number - 1]
        zoom = CARD_SLIDE_WIDTH / page.rect.width
        picture = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))  # type: ignore[no-untyped-call]
        return bytes(picture.tobytes("jpeg", jpg_quality=85))


def cue_snippets(raw: str) -> list[str]:
    """The words around each possible cue in the recording, before the transcript was cleaned."""
    text = " ".join(raw.split())
    snippets: list[tuple[int, int]] = []
    for match in _CUES.finditer(text):
        start = max(0, match.start() - CUE_CONTEXT_CHARS)
        end = min(len(text), match.end() + CUE_CONTEXT_CHARS)
        if snippets and start <= snippets[-1][1]:
            snippets[-1] = (snippets[-1][0], end)
        else:
            snippets.append((start, end))
    return [text[start:end] for start, end in snippets]


def quoted_in(quote: str, texts: Iterable[str]) -> bool:
    """Whether the words of ``quote`` really appear, whatever the punctuation and case."""
    wanted = _plain(quote)
    return bool(wanted) and any(f" {wanted} " in f" {_plain(text)} " for text in texts)


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", re.sub(r"['’]", "", text.casefold())))


def _tagged(line: Sequence[Words]) -> str:
    out = []
    for words in line:
        name = "+".join(sorted(words.marks))
        out.append(f"[{name}]{words.text}[/{name}]" if name else words.text)
    return "".join(out).strip()


def _joined(runs: Iterable[Words]) -> list[Words]:
    """One entry for neighbouring runs with the same look, as PowerPoint splits words freely."""
    kept: list[Words] = []
    for run in runs:
        # A space takes the look of the words before it.
        marks = run.marks if run.text.strip() or not kept else kept[-1].marks
        kept.append(Words(run.text, marks))
    return [
        Words("".join(words.text for words in group), marks)
        for marks, group in groupby(kept, key=lambda words: words.marks)
    ]


def _pptx_lines(path: Path) -> Lines:
    presentation = Presentation(str(path))
    lines: Lines = {}
    for number, slide in enumerate(presentation.slides, start=1):
        colors = _theme_colors(slide.part)
        rows = [
            line
            for shape in _shapes(slide.shapes)
            for element in _paragraphs(shape, slide.part)
            if (line := _paragraph(element, colors))
        ]
        if slide.has_notes_slide and (frame := slide.notes_slide.notes_text_frame) is not None:
            notes = " ".join(frame.text.split())
            if notes:
                rows.append([Words(f"(Speaker notes) {notes}")])
        if rows:
            lines[number] = rows
    return lines


def _shapes(shapes: Any) -> Iterator[Any]:
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _shapes(shape.shapes)
        else:
            yield shape


def _paragraphs(shape: Any, part: Any) -> Iterator[Any]:
    """The shape's paragraphs, with a SmartArt drawing's read from its own file."""
    element = shape._element
    diagram = element.find(_DIAGRAM_IDS)
    if diagram is not None:
        element = etree.fromstring(part.related_part(diagram.get(qn("r:dm"))).blob)
    yield from element.iter(qn("a:p"))


def _paragraph(paragraph: Any, colors: dict[str, str]) -> list[Words]:
    runs = []
    for run in paragraph.iter(qn("a:r"), qn("a:br"), qn("a:fld")):
        text = " " if run.tag == qn("a:br") else run.findtext(qn("a:t")) or ""
        marks = set()
        look = run.find(qn("a:rPr"))
        if look is not None:
            fill = look.find(qn("a:solidFill"))
            if fill is not None and len(fill):
                value = str(fill[0].get("val") or "")
                if _is_red(colors.get(value, value)):
                    marks.add("RED")
            if look.get("b") in {"1", "true"}:
                marks.add("BOLD")
            if look.get("u") not in {None, "none"}:
                marks.add("UNDERLINE")
            if look.find(qn("a:highlight")) is not None:
                marks.add("HIGHLIGHT")
        runs.append(Words(text, frozenset(marks)))
    line = _joined(runs)
    return line if any(words.text.strip() for words in line) else []


def _theme_colors(slide_part: Any) -> dict[str, str]:
    master = slide_part.slide_layout.slide_master.part
    theme = next(
        (link.target_part for link in master.rels.values() if link.reltype.endswith("/theme")),
        None,
    )
    if theme is None:
        return {}
    scheme = etree.fromstring(theme.blob).find(f".//{qn('a:clrScheme')}")
    return {
        etree.QName(entry).localname: str(entry[0].get("val") or "")
        for entry in (scheme if scheme is not None else ())
        if len(entry) and entry[0].tag == qn("a:srgbClr")
    }


def _pdf_lines(path: Path) -> Lines:
    lines: Lines = {}
    with pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        for number, page in enumerate(document, start=1):
            for block in page.get_text("dict")["blocks"]:
                for row in block.get("lines", []):
                    line = _joined(Words(span["text"], _pdf_marks(span)) for span in row["spans"])
                    if any(words.text.strip() for words in line):
                        lines.setdefault(number, []).append(line)
    return lines


def _pdf_marks(span: dict[str, Any]) -> frozenset[str]:
    marks = {"RED"} if _is_red(f"{span['color']:06X}") else set()
    if span["flags"] & _BOLD_FLAG:
        marks.add("BOLD")
    return frozenset(marks)


def _is_red(rgb: str) -> bool:
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", rgb):
        return False
    red, green, blue = (int(rgb[place : place + 2], 16) / 255 for place in (0, 2, 4))
    hue, saturation, value = colorsys.rgb_to_hsv(red, green, blue)
    return (hue <= 0.035 or hue >= 0.95) and saturation > 0.6 and value > 0.55
