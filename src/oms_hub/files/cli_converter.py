"""Office → PDF conversion through command-line converters (used off Windows).

LibreOffice headless (``soffice``) handles every accepted Office format, including
legacy ``.ppt``/``.doc``. The optional pure-Rust ``office2pdf`` CLI handles the
OOXML formats it supports; anything else falls back to ``soffice`` when it exists.

The function runs inside ``SerialOfficeConverter``'s spawned child. It reports the
converter's PID, which leads its own process group, so a timeout can stop the
converter and everything it started.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from oms_hub.files.office import (
    OfficeConversionError,
    OfficeProcessReporter,
    OfficeUnavailableError,
    OfficeWorker,
)
from oms_hub.files.slide_fonts import write_slide_font_settings

if TYPE_CHECKING:
    from oms_hub.config import Settings

ConverterBackend = Literal["soffice", "office2pdf"]

OFFICE2PDF_SUFFIXES = frozenset({".pptx", ".docx"})
STDERR_TAIL_BYTES = 2048
_MAC_SOFFICE = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
_UNAVAILABLE = "No document converter is installed: install LibreOffice or office2pdf"


def resolve_soffice(configured: Path | None) -> Path | None:
    if configured is not None:
        return configured
    if _MAC_SOFFICE.exists():
        return _MAC_SOFFICE
    found = shutil.which("soffice")
    return Path(found) if found else None


def resolve_office2pdf(configured: Path | None) -> Path | None:
    if configured is not None:
        return configured
    found = shutil.which("office2pdf")
    return Path(found) if found else None


def office_worker_for(settings: Settings) -> OfficeWorker:
    """Windows keeps desktop Office automation; every other platform uses a CLI."""
    if sys.platform == "win32":
        from oms_hub.files.office_worker import convert_office_file

        return convert_office_file
    return partial(
        convert_with_cli,
        backend=settings.converter_backend,
        soffice=resolve_soffice(settings.soffice_path),
        office2pdf=resolve_office2pdf(settings.office2pdf_path),
    )


def convert_with_cli(
    source: Path,
    destination: Path,
    report_pid: OfficeProcessReporter,
    *,
    backend: ConverterBackend,
    soffice: Path | None,
    office2pdf: Path | None,
) -> None:
    suffix = source.suffix.casefold()
    use_office2pdf = (
        backend == "office2pdf" and office2pdf is not None and suffix in OFFICE2PDF_SUFFIXES
    )
    if not use_office2pdf and soffice is None:
        raise OfficeUnavailableError(_UNAVAILABLE)

    with tempfile.TemporaryDirectory(prefix="oms-convert-") as scratch_name:
        scratch = Path(scratch_name)
        out_dir = scratch / "out"
        out_dir.mkdir()
        environment = _converter_environment(scratch)
        if use_office2pdf:
            assert office2pdf is not None
            produced = out_dir / "converted.pdf"
            argv = [str(office2pdf), str(source), "-o", str(produced)]
        else:
            assert soffice is not None
            produced = out_dir / f"{source.stem}.pdf"
            profile = scratch / "profile"
            environment |= write_slide_font_settings(profile, scratch)
            argv = [
                str(soffice),
                "--headless",
                "--norestore",
                "--nologo",
                "--nodefault",
                "--nolockcheck",
                f"-env:UserInstallation={profile.as_uri()}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(source),
            ]

        stderr_path = scratch / "stderr.log"
        with stderr_path.open("wb") as stderr:
            try:
                process = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr,
                    cwd=scratch,
                    env=environment,
                    start_new_session=True,
                )
            except OSError as error:
                raise OfficeUnavailableError(f"{_UNAVAILABLE} ({error.strerror})") from error
            report_pid(process.pid)
            exit_code = process.wait()

        problem = _output_problem(exit_code, produced)
        if problem is not None:
            tail = _tail(stderr_path)
            raise OfficeConversionError(
                f"The document converter could not export the PDF ({problem})"
                + (f": {tail}" if tail else "")
            )

        destination.parent.mkdir(parents=True, exist_ok=True)
        staged = destination.with_name(f".{destination.name}.converting")
        shutil.copyfile(produced, staged)
        os.replace(staged, destination)


def _converter_environment(scratch: Path) -> dict[str, str]:
    """A minimal environment: no inherited credentials, a private HOME and TMPDIR."""
    environment = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
    }
    # Test-only hook used by the fake converter scripts; absent in production.
    if "ARGV_LOG" in os.environ:
        environment["ARGV_LOG"] = os.environ["ARGV_LOG"]
    return environment


def _output_problem(exit_code: int, produced: Path) -> str | None:
    if exit_code != 0:
        return f"exit code {exit_code}"
    if not produced.is_file():
        return "no PDF was written"
    with produced.open("rb") as handle:
        head = handle.read(5)
    if not head:
        return "the PDF is empty"
    if head != b"%PDF-":
        return "the output is not a PDF"
    return None


def _tail(path: Path) -> str:
    data = path.read_bytes()[-STDERR_TAIL_BYTES:]
    return data.decode("utf-8", errors="replace").strip()
