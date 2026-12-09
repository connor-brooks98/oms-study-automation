"""Packaging contracts: Python range, document-processing extras, one package."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_release_metadata_pins_document_processors_and_keeps_python_312_range() -> None:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]

    assert project["requires-python"] == ">=3.12,<3.14"
    extras = project["optional-dependencies"]
    assert extras["document-processing"] == ["firecrawl-anydoc==0.1.3"]
    assert extras["pdf-inspection"] == [
        "pdf-inspector @ git+https://github.com/firecrawl/pdf-inspector.git@ae6246ba0c39008931b67f9cee1a898ee405d023"
    ]
    assert project["optional-dependencies"]["dev"]
    assert tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"][
        "build"
    ]["targets"]["wheel"]["packages"] == ["src/oms_hub"]
    assert "oms-anki-agent" not in project.get("scripts", {})
