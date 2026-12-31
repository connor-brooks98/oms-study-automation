"""Stand-ins for the slide fonts LibreOffice doesn't have.

LibreOffice on the Mac sees only the fonts it ships with. It draws a missing sans-serif
font such as Aptos or Gill Sans MT in a wider serif, so text runs under pictures or off
the slide. These settings go into the throwaway profile of one conversion; nothing is
installed, and LibreOffice's own settings stay as they are.
"""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

# Carlito, Caladea and Liberation Sans Narrow come with LibreOffice.
_REPLACEMENTS = (
    ("Calibri", "Carlito"),
    ("Calibri (Body)", "Carlito"),
    ("Calibri Light", "Carlito"),
    ("Cambria", "Caladea"),
    ("Aptos", "Carlito"),
    ("Aptos Display", "Carlito"),
    ("Tw Cen MT", "Carlito"),
    ("Gill Sans MT", "Carlito"),
    ("Century Gothic", "Carlito"),
)
_CONDENSED = "Tw Cen MT Condensed"
_CONDENSED_FALLBACK = "Liberation Sans Narrow"
_MAC_CONDENSED = "DIN Condensed"
MAC_CONDENSED_FILE = Path("/System/Library/Fonts/Supplemental/DIN Condensed Bold.ttf")

_PAIRS = "/org.openoffice.Office.Common/Font/Substitution"


def write_slide_font_settings(profile: Path, scratch: Path) -> dict[str, str]:
    """Write the replacements into a new profile; return the extra environment it needs."""
    has_condensed = MAC_CONDENSED_FILE.is_file()
    # A list of fallbacks in one entry doesn't work: LibreOffice then uses the serif.
    condensed = _MAC_CONDENSED if has_condensed else _CONDENSED_FALLBACK
    user = profile / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(
        _registry((*_REPLACEMENTS, (_CONDENSED, condensed))), encoding="utf-8"
    )
    if not has_condensed:
        return {}
    config = scratch / "fonts.conf"
    config.write_text(_fontconfig(MAC_CONDENSED_FILE, scratch / "fccache"), encoding="utf-8")
    return {"FONTCONFIG_FILE": str(config)}


def _registry(pairs: tuple[tuple[str, str], ...]) -> str:
    items = "".join(
        f'<item oor:path="{_PAIRS}/FontPairs"><node oor:name="_{index}" oor:op="replace">'
        + _prop("ReplaceFont", missing)
        + _prop("SubstituteFont", substitute)
        + _prop("Always", "true")
        + _prop("OnScreenOnly", "false")
        + "</node></item>\n"
        for index, (missing, substitute) in enumerate(pairs)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry"'
        ' xmlns:xs="http://www.w3.org/2001/XMLSchema"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
        f'<item oor:path="{_PAIRS}">{_prop("Replacement", "true")}</item>\n'
        f"{items}</oor:items>\n"
    )


def _prop(name: str, value: str) -> str:
    return f'<prop oor:name="{name}" oor:op="fuse"><value>{escape(value)}</value></prop>'


def _fontconfig(font: Path, cache: Path) -> str:
    """Show LibreOffice one font of the Mac's; showing all of them made other pages worse.

    The reject patterns name font files, because rejecting the whole folder also hides
    the accepted font.
    """
    folder = escape(str(font.parent))
    rejected = "".join(f"<glob>{folder}/*.{suffix}</glob>" for suffix in ("tt?", "ot?", "dfont"))
    return (
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n<fontconfig>\n'
        f"<dir>{folder}</dir>\n<cachedir>{escape(str(cache))}</cachedir>\n"
        f"<selectfont><rejectfont>{rejected}</rejectfont>"
        f"<acceptfont><glob>{escape(str(font))}</glob></acceptfont></selectfont>\n"
        "</fontconfig>\n"
    )
