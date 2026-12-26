"""The plain text of an uploaded syllabus, with each table row on its own line."""

from collections.abc import Iterable
from io import BytesIO
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

import pymupdf
from lxml import etree  # type: ignore[import-untyped]

SYLLABUS_SUFFIXES = (".docx", ".pdf")
MAX_SYLLABUS_BYTES = 20 * 1024 * 1024
_MAX_XML_BYTES = 50 * 1024 * 1024
_LEAST_TEXT = 200
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


class SyllabusUnreadable(ValueError):
    """The file cannot be used; the message is for the owner."""


def syllabus_text(filename: str, content: bytes) -> str:
    suffix = PurePath(filename).suffix.casefold()
    if suffix not in SYLLABUS_SUFFIXES:
        raise SyllabusUnreadable("Upload the syllabus as a Word (.docx) or PDF file.")
    try:
        text = _docx_text(content) if suffix == ".docx" else _pdf_text(content)
    except (BadZipFile, KeyError, etree.XMLSyntaxError, RuntimeError, ValueError) as error:
        raise SyllabusUnreadable("That file could not be opened. Download it again.") from error
    if len(text) < _LEAST_TEXT:
        raise SyllabusUnreadable("That file has no readable text. It may be a scan.")
    return text


def _pdf_text(content: bytes) -> str:
    with pymupdf.open(stream=content, filetype="pdf") as document:  # type: ignore[no-untyped-call]
        pages = [page.get_text(sort=True) for page in document]
    return _tidy(line for page in pages for line in page.splitlines())


def _docx_text(content: bytes) -> str:
    with ZipFile(BytesIO(content)) as archive:
        if archive.getinfo("word/document.xml").file_size > _MAX_XML_BYTES:
            raise ValueError("the document is too large")
        xml = archive.read("word/document.xml")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(xml, parser)
    # Word repeats each text box here for old versions of itself.
    etree.strip_elements(root, _FALLBACK, with_tail=False)
    return _tidy(_block_lines(root))


def _block_lines(parent: etree._Element) -> list[str]:
    lines = []
    for child in parent:
        if child.tag == f"{_WORD}p":
            lines.append(_paragraph(child))
        elif child.tag == f"{_WORD}tbl":
            for row in child.iterchildren(f"{_WORD}tr"):
                cells = [
                    " ".join(filter(None, _block_lines(cell)))
                    for cell in row.iter(f"{_WORD}tc")
                ]
                lines.append(" | ".join(cells))
        elif isinstance(child.tag, str):
            lines.extend(_block_lines(child))
    return lines


def _paragraph(paragraph: etree._Element) -> str:
    text = []
    for node in paragraph.iter(f"{_WORD}t", f"{_WORD}tab", f"{_WORD}br", f"{_WORD}p"):
        text.append(node.text or "" if node.tag == f"{_WORD}t" else " ")
    return "".join(text)


def _tidy(lines: Iterable[str]) -> str:
    return "\n".join(filter(None, (" ".join(line.split()) for line in lines)))
