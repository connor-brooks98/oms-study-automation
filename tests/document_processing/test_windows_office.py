"""Native Office smoke coverage for controlled Windows release validation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.util import Inches
from pypdf import PdfReader

from oms_hub.document_processing.presentation_render import PresentationRenderer
from oms_hub.files.office import SerialOfficeConverter
from oms_hub.files.pdf import validate_pdf
from tests.document_processing.pptx_factory import SlideFixture, build_pptx


@pytest.mark.windows_office
@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows desktop Microsoft Office")
def test_windows_powerpoint_converts_and_renders_images(tmp_path: Path) -> None:
    source = build_pptx(
        tmp_path / "office-smoke.pptx",
        slides=(
            SlideFixture(
                "Embedded image", "A red rectangle appears below this synthetic text.", image=True
            ),
            SlideFixture("Text slide", "This second synthetic slide has distinct visible text."),
        ),
    )
    presentation = Presentation(source)
    picture = next(
        shape
        for shape in presentation.slides[0].shapes
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE
    )
    picture.width, picture.height = Inches(2), Inches(1.5)
    oval = presentation.slides[1].shapes.add_shape(
        MSO_SHAPE.OVAL, Inches(1), Inches(3.5), Inches(2), Inches(1.5)
    )
    oval.fill.solid()
    oval.fill.fore_color.rgb = RGBColor(20, 20, 200)
    presentation.save(source)
    destination = tmp_path / "office-smoke.pdf"

    converter = SerialOfficeConverter(timeout_seconds=120, admission_timeout_seconds=10)
    converter.convert(source, destination)

    assert destination.is_file()
    assert validate_pdf(destination).page_count == 2
    pages = PdfReader(destination).pages
    assert "Embedded image" in pages[0].extract_text()
    assert "Text slide" in pages[1].extract_text()
    # Reuse the retained native PDF so acceptance opens Office exactly once.
    rendered = PresentationRenderer(converter)._rasterize(
        destination, tmp_path / "slides", max_pages=2, max_pixels=4_000_000
    )
    assert not rendered.warnings and len(rendered.assets) == 2
    assert len({asset.sha256 for asset in rendered.assets}) == 2
