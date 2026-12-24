"""Short looping GIFs of treatments, cut from a prelab video for the backs of cards.

Claude never sees the video itself. It looks at frames taken every few seconds to find
each movement, then at frames one second apart to choose where the loop starts and ends.
"""

import hashlib
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from pydantic import BaseModel

from oms_hub.lecture_cards.claude_cli import Claude
from oms_hub.lecture_cards.facts import Answer
from oms_hub.lecture_cards.prompts import CLIP_SYSTEM, FIND_CLIPS_SYSTEM, REVIEW_MODEL

COARSE_SECONDS = 5
# Longer videos are looked at less often, so that one message can hold all the frames.
MOST_FRAMES = 480
FINE_PADDING = 12
MOST_FINE_SECONDS = 72
SHORTEST, LONGEST = 3, 12
GIF_WIDTH, GIF_RATE, GIF_COLORS = 400, 8, 96
_COLUMNS, _ROWS, _FRAME_WIDTH = 6, 5, 300


class ClipError(RuntimeError):
    """No clips could be made; the message is safe to show."""


class Moment(Answer):
    """Where a wanted movement is shown; both times are null when it is not."""

    clip: str
    start: int | None
    end: int | None
    reason: str


class Moments(Answer):
    moments: list[Moment]


class Clip(BaseModel):
    clip: str
    file: str | None
    start: int | None
    end: int | None
    reason: str


@dataclass(frozen=True)
class Frame:
    second: int
    picture: Path


def make_clips(
    video: Path,
    wanted: Sequence[str],
    claude: Claude,
    folder: Path,
    name: str,
    captions: str = "",
) -> list[Clip]:
    """One GIF in ``folder`` for each of ``wanted`` that the video really shows.

    ``name`` starts every file name, such as ``lmu_opp_exam3_lec11``.
    """
    wanted = list(dict.fromkeys(wanted))
    if not wanted:
        return []
    length = _length(video)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oms-clips-") as scratch:
        work = Path(scratch)
        step = max(COARSE_SECONDS, -(-length // MOST_FRAMES))
        frames = _frames(video, 0, length, step, work / "coarse")
        listed = "\n".join(f"- {text}" for text in wanted)
        found = claude.ask(
            REVIEW_MODEL,
            FIND_CLIPS_SYSTEM,
            f"The video lasts {length} seconds.\n\n<wanted>\n{listed}\n</wanted>\n\n"
            f"<captions>\n{captions or 'none'}\n</captions>",
            Moments,
            _sheets(frames),
        )
        rough = {moment.clip: moment for moment in found.moments}
        clips = []
        for number, text in enumerate(wanted):
            moment = rough.get(text)
            if moment is not None and moment.start is not None and moment.end is not None:
                start = max(0, moment.start - FINE_PADDING)
                end = min(length, moment.end + FINE_PADDING, start + MOST_FINE_SECONDS)
                if start < end:
                    fine = _frames(video, start, end, 1, work / f"fine-{number}")
                    moment = _exact(claude, text, fine)
            clips.append(_cut(video, length, text, moment, folder, name))
    times = Counter((clip.start, clip.end) for clip in clips if clip.file)
    # One moment cannot show two movements, and nothing here can tell which one is right.
    twice = "The same moment was picked for two movements"
    return [
        clip.model_copy(update={"file": None, "start": None, "end": None, "reason": twice})
        if times[(clip.start, clip.end)] > 1
        else clip
        for clip in clips
    ]


def _exact(claude: Claude, text: str, frames: Sequence[Frame]) -> Moment | None:
    answer = claude.ask(
        REVIEW_MODEL, CLIP_SYSTEM, f"<wanted>{text}</wanted>", Moments, _sheets(frames)
    )
    return answer.moments[0] if answer.moments else None


def _cut(
    video: Path, length: int, text: str, moment: Moment | None, folder: Path, name: str
) -> Clip:
    missing = Clip(
        clip=text,
        file=None,
        start=None,
        end=None,
        reason=moment.reason if moment else "Not found in the video",
    )
    if moment is None or moment.start is None or moment.end is None:
        return missing
    start = min(max(0, moment.start), length)
    end = min(moment.end, start + LONGEST, length)
    if end - start < SHORTEST:
        return missing
    slug = "_".join(re.findall(r"[a-z0-9]+", text.casefold())[:8])
    made = folder / "new.gif"
    _run(
        *("-ss", str(start), "-t", str(end - start), "-i", str(video), "-an"),
        "-vf",
        f"fps={GIF_RATE},scale={GIF_WIDTH}:-2:flags=lanczos,split[a][b];"
        f"[a]palettegen=max_colors={GIF_COLORS}[p];[b][p]paletteuse=dither=bayer",
        *("-loop", "0", str(made)),
    )
    # Anki keeps every picture in one folder, so a different cut needs a different name.
    file = f"{name}_{slug}_{hashlib.sha256(made.read_bytes()).hexdigest()[:8]}.gif"
    made.replace(folder / file)
    return Clip(clip=text, file=file, start=start, end=end, reason=moment.reason)


def _frames(video: Path, start: int, end: int, step: int, folder: Path) -> list[Frame]:
    folder.mkdir()
    # Rounding up, a frame shows its own second and never a later one.
    _run(
        *("-ss", str(start), "-t", str(end - start), "-i", str(video), "-an"),
        *("-vf", f"fps=1/{step}:round=up:start_time=0,scale={_FRAME_WIDTH}:-2"),
        *("-q:v", "5", str(folder / "%05d.jpg")),
    )
    pictures = sorted(folder.glob("*.jpg"))
    if not pictures:
        raise ClipError("No pictures could be read from the video.")
    return [
        Frame(start + number * step, picture)
        for number, picture in enumerate(pictures)
        if start + number * step < end
    ]


def _sheets(frames: Sequence[Frame]) -> list[bytes]:
    """The frames in order, thirty to a PNG, each with its second above it."""
    first = pymupdf.Pixmap(str(frames[0].picture))  # type: ignore[no-untyped-call]
    height = _FRAME_WIDTH * first.height / first.width + 24
    sheets = []
    for begin in range(0, len(frames), _COLUMNS * _ROWS):
        with pymupdf.open() as document:  # type: ignore[no-untyped-call]
            page = document.new_page(width=_COLUMNS * _FRAME_WIDTH, height=_ROWS * height)
            for place, frame in enumerate(frames[begin : begin + _COLUMNS * _ROWS]):
                left = place % _COLUMNS * _FRAME_WIDTH
                top = place // _COLUMNS * height
                page.insert_text((left + 6, top + 18), f"{frame.second} s", fontsize=17)
                page.insert_image(
                    (left, top + 24, left + _FRAME_WIDTH - 4, top + height),
                    filename=str(frame.picture),
                )
            sheets.append(page.get_pixmap().tobytes("png"))
    return sheets


def _length(video: Path) -> int:
    done = _command(
        "ffprobe",
        *("-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)),
    )
    try:
        return int(float(done.strip()))
    except ValueError as error:
        raise ClipError("The video could not be read.") from error


def _run(*arguments: str) -> None:
    _command("ffmpeg", "-nostdin", "-v", "error", "-y", *arguments)


def _command(tool: str, *arguments: str) -> str:
    # Homebrew's folder is not on the PATH of a background service on a Mac.
    path = shutil.which(tool) or shutil.which(tool, path="/opt/homebrew/bin:/usr/local/bin")
    if path is None:
        raise ClipError(f"{tool} is not installed on this computer.")
    done = subprocess.run([path, *arguments], capture_output=True, text=True, check=False)
    if done.returncode:
        raise ClipError(f"{tool} could not read or cut the video.")
    return done.stdout
