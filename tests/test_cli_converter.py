"""Command-line Office conversion used off Windows (LibreOffice headless / office2pdf)."""

import json
import os
import shutil
import stat
import sys
import time
from functools import partial
from pathlib import Path
from xml.etree import ElementTree

import pytest

from oms_hub.files import slide_fonts
from oms_hub.files.cli_converter import convert_with_cli, office_worker_for
from oms_hub.files.office import (
    OfficeConversionError,
    OfficeTimeoutError,
    OfficeUnavailableError,
    SerialOfficeConverter,
)

PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _fake(tmp_path: Path, name: str, body: str) -> Path:
    """Write an executable Python script that stands in for a converter binary."""
    path = tmp_path / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\nimport json, os, sys, time, subprocess\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


FAKE_SOFFICE_OK = """
args = sys.argv[1:]
open(os.environ["ARGV_LOG"], "w").write(json.dumps(args))
outdir = args[args.index("--outdir") + 1]
stem = os.path.splitext(os.path.basename(args[-1]))[0]
open(os.path.join(outdir, stem + ".pdf"), "wb").write(PDF)
""".replace("PDF", repr(PDF))


def _source(tmp_path: Path, name: str = "Lecture 04.pptx") -> Path:
    source = tmp_path / "in" / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"PK\x03\x04 fake office archive")
    return source


def _pids(_pid: int) -> None:
    return None


def test_soffice_command_line_and_isolated_profile(tmp_path, monkeypatch):
    log = tmp_path / "argv.json"
    monkeypatch.setenv("ARGV_LOG", str(log))
    soffice = _fake(tmp_path, "soffice", FAKE_SOFFICE_OK)
    source = _source(tmp_path)
    destination = tmp_path / "out" / "Lecture 04.pdf"

    convert_with_cli(
        source, destination, _pids, backend="soffice", soffice=soffice, office2pdf=None
    )

    argv = json.loads(log.read_text())
    for flag in ("--headless", "--norestore", "--nologo", "--nodefault", "--nolockcheck"):
        assert flag in argv
    assert argv[argv.index("--convert-to") + 1] == "pdf"
    assert argv[-1] == str(source)
    profile = next(a for a in argv if a.startswith("-env:UserInstallation=file://"))
    profile_path = Path(profile.split("file://", 1)[1])
    assert not profile_path.exists(), "per-run profile is removed after conversion"
    assert profile_path != Path.home()


def test_output_is_moved_to_destination_and_validated(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.json"))
    soffice = _fake(tmp_path, "soffice", FAKE_SOFFICE_OK)
    destination = tmp_path / "out" / "deck.pdf"

    convert_with_cli(
        _source(tmp_path), destination, _pids, backend="soffice", soffice=soffice, office2pdf=None
    )

    assert destination.read_bytes() == PDF


def test_reported_pid_is_the_converter_process(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.json"))
    soffice = _fake(tmp_path, "soffice", FAKE_SOFFICE_OK)
    reported: list[int] = []

    convert_with_cli(
        _source(tmp_path),
        tmp_path / "out.pdf",
        reported.append,
        backend="soffice",
        soffice=soffice,
        office2pdf=None,
    )

    assert len(reported) == 1 and reported[0] > 0


def test_non_pdf_or_empty_output_is_conversion_error_with_stderr_tail(tmp_path):
    soffice = _fake(
        tmp_path,
        "soffice",
        """
args = sys.argv[1:]
outdir = args[args.index("--outdir") + 1]
stem = os.path.splitext(os.path.basename(args[-1]))[0]
open(os.path.join(outdir, stem + ".pdf"), "w").write("hello")
sys.stderr.write("x" * 5000 + "TAIL-MARKER")
""",
    )
    destination = tmp_path / "out.pdf"

    with pytest.raises(OfficeConversionError) as caught:
        convert_with_cli(
            _source(tmp_path),
            destination,
            _pids,
            backend="soffice",
            soffice=soffice,
            office2pdf=None,
        )

    message = str(caught.value)
    assert message.endswith("TAIL-MARKER")
    assert len(message) <= 2300
    assert not destination.exists()


def test_missing_output_is_conversion_error(tmp_path):
    soffice = _fake(tmp_path, "soffice", "sys.exit(0)")
    with pytest.raises(OfficeConversionError):
        convert_with_cli(
            _source(tmp_path),
            tmp_path / "o.pdf",
            _pids,
            backend="soffice",
            soffice=soffice,
            office2pdf=None,
        )


def test_missing_binary_is_unavailable(tmp_path):
    with pytest.raises(OfficeUnavailableError, match="install LibreOffice or office2pdf"):
        convert_with_cli(
            _source(tmp_path),
            tmp_path / "o.pdf",
            _pids,
            backend="soffice",
            soffice=None,
            office2pdf=None,
        )


def test_office2pdf_handles_pptx_and_falls_back_to_soffice_for_ppt(tmp_path, monkeypatch):
    log = tmp_path / "argv.json"
    monkeypatch.setenv("ARGV_LOG", str(log))
    o2p_log = tmp_path / "o2p.json"
    office2pdf = _fake(
        tmp_path,
        "office2pdf",
        f"""
args = sys.argv[1:]
open({str(o2p_log)!r}, "w").write(json.dumps(args))
open(args[args.index("-o") + 1], "wb").write({PDF!r})
""",
    )
    soffice = _fake(tmp_path, "soffice", FAKE_SOFFICE_OK)
    convert = partial(
        convert_with_cli, backend="office2pdf", soffice=soffice, office2pdf=office2pdf
    )

    pptx = _source(tmp_path, "a.pptx")
    convert(pptx, tmp_path / "a.pdf", _pids)
    assert json.loads(o2p_log.read_text())[0] == str(pptx)
    assert not log.exists(), "pptx must not touch soffice"

    convert(_source(tmp_path, "b.ppt"), tmp_path / "b.pdf", _pids)
    assert log.exists(), "legacy .ppt falls back to soffice"
    assert (tmp_path / "b.pdf").read_bytes() == PDF


def test_office2pdf_without_soffice_rejects_legacy_formats(tmp_path):
    office2pdf = _fake(tmp_path, "office2pdf", "sys.exit(0)")
    with pytest.raises(OfficeUnavailableError):
        convert_with_cli(
            _source(tmp_path, "old.doc"),
            tmp_path / "o.pdf",
            _pids,
            backend="office2pdf",
            soffice=None,
            office2pdf=office2pdf,
        )


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
def test_timeout_kills_the_converter_process_group(tmp_path):
    pid_file = tmp_path / "pids.json"
    soffice = _fake(
        tmp_path,
        "soffice",
        f"""
child = subprocess.Popen(["sleep", "60"])
open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))
time.sleep(60)
""",
    )
    converter = SerialOfficeConverter(
        timeout_seconds=2,
        worker=partial(convert_with_cli, backend="soffice", soffice=soffice, office2pdf=None),
    )

    with pytest.raises(OfficeTimeoutError):
        converter.convert(_source(tmp_path), tmp_path / "out.pdf")

    pids = json.loads(pid_file.read_text())
    deadline = time.monotonic() + 5
    while any(_alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not any(_alive(pid) for pid in pids)
    assert not (tmp_path / "out.pdf").exists()


def test_office_worker_for_uses_cli_off_windows(tmp_path, monkeypatch):
    from oms_hub.config import Settings

    monkeypatch.setattr(sys, "platform", "darwin")
    soffice = _fake(tmp_path, "soffice", FAKE_SOFFICE_OK)
    settings = Settings(data_dir=tmp_path / "data", soffice_path=soffice)

    worker = office_worker_for(settings)

    assert isinstance(worker, partial)
    assert worker.func is convert_with_cli
    assert worker.keywords["backend"] == "soffice"
    assert worker.keywords["soffice"] == soffice


def test_serial_converter_accepts_every_office_suffix(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.json"))
    soffice = _fake(tmp_path, "soffice", FAKE_SOFFICE_OK)
    converter = SerialOfficeConverter(
        timeout_seconds=30,
        worker=partial(convert_with_cli, backend="soffice", soffice=soffice, office2pdf=None),
    )
    for suffix in (".ppt", ".pptx", ".pps", ".ppsx", ".doc", ".docx", ".odt", ".rtf"):
        destination = tmp_path / f"out{suffix}.pdf"
        converter.convert(_source(tmp_path, "deck" + suffix), destination)
        assert destination.read_bytes() == PDF
    with pytest.raises(OfficeConversionError):
        converter.convert(_source(tmp_path, "deck.key"), tmp_path / "k.pdf")


FAKE_SOFFICE_KEEPS_FONT_SETTINGS = (
    FAKE_SOFFICE_OK
    + """
import shutil
log = os.path.dirname(os.environ["ARGV_LOG"])
profile = next(a for a in args if a.startswith("-env:")).split("file://", 1)[1]
shutil.copy(os.path.join(profile, "user", "registrymodifications.xcu"), log)
if "FONTCONFIG_FILE" in os.environ:
    shutil.copy(os.environ["FONTCONFIG_FILE"], log)
"""
)


def _font_pairs(registry: Path) -> dict[str, str]:
    name = "{http://openoffice.org/2001/registry}name"
    pairs = {}
    for node in ElementTree.parse(registry).iter("node"):
        values = {prop.get(name): prop.findtext("value") for prop in node.iter("prop")}
        assert (values["Always"], values["OnScreenOnly"]) == ("true", "false")
        pairs[values["ReplaceFont"]] = values["SubstituteFont"]
    return pairs


@pytest.mark.parametrize("on_a_mac", [True, False])
def test_missing_slide_fonts_get_stand_ins(tmp_path, monkeypatch, on_a_mac):
    font = tmp_path / "Fonts" / "DIN Condensed Bold.ttf"
    if on_a_mac:
        font.parent.mkdir()
        font.write_bytes(b"font")
    monkeypatch.setattr(slide_fonts, "MAC_CONDENSED_FILE", font)
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.json"))

    convert_with_cli(
        _source(tmp_path),
        tmp_path / "out.pdf",
        _pids,
        backend="soffice",
        soffice=_fake(tmp_path, "soffice", FAKE_SOFFICE_KEEPS_FONT_SETTINGS),
        office2pdf=None,
    )

    pairs = _font_pairs(tmp_path / "registrymodifications.xcu")
    assert pairs["Gill Sans MT"] == pairs["Aptos"] == "Carlito"
    condensed = "DIN Condensed" if on_a_mac else "Liberation Sans Narrow"
    assert pairs["Tw Cen MT Condensed"] == condensed
    fontconfig = tmp_path / "fonts.conf"
    assert fontconfig.exists() is on_a_mac
    if on_a_mac:
        assert ElementTree.parse(fontconfig).findtext(".//acceptfont/glob") == str(font)


def _real_soffice() -> Path | None:
    for candidate in (
        Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
        Path(shutil.which("soffice") or "/nonexistent"),
    ):
        if candidate.exists():
            return candidate
    return None


@pytest.mark.mac_converter
@pytest.mark.skipif(_real_soffice() is None, reason="LibreOffice is not installed")
def test_real_soffice_converts_a_generated_pptx(tmp_path):
    from pptx import Presentation
    from pypdf import PdfReader

    deck = Presentation()
    for title in ("Cardiac cycle", "Pressure-volume loops"):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
    source = tmp_path / "Lecture 01.pptx"
    deck.save(str(source))
    destination = tmp_path / "Lecture 01.pdf"

    convert_with_cli(
        source, destination, _pids, backend="soffice", soffice=_real_soffice(), office2pdf=None
    )

    assert len(PdfReader(str(destination)).pages) == 2
