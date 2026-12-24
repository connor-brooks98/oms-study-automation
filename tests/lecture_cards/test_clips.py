import re
import subprocess

import pymupdf
import pytest

from oms_hub.lecture_cards import clips
from oms_hub.lecture_cards.clips import ClipError, Moment, Moments, make_clips

NAME = "lmu_opp_exam3_lec11"


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """Forty seconds, black and then white from second 20."""
    if clips.shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    path = tmp_path_factory.mktemp("video") / "prelab.mp4"
    parts = [f"color={shade}:s=320x180:r=10:d=20" for shade in ("black", "white")]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", parts[0], "-f", "lavfi", "-i", parts[1]]
        + ["-filter_complex", "[0][1]concat=n=2:v=1", str(path)],
        check=True,
    )
    return path


class Watcher:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def ask(self, model, system, prompt, answer, pictures=()):
        self.asked.append((prompt, pictures))
        return Moments(moments=self.answers.pop(0))


def moment(text, start, end):
    return Moment(clip=text, start=start, end=end, reason="seen")


def test_a_clip_is_found_then_cut_to_a_short_loop(video, tmp_path):
    claude = Watcher(
        [moment("Lumbar HVLA, side-lying", 20, 30), moment("Rib raising", None, None)],
        [moment("Lumbar HVLA, side-lying", 21, 39)],
    )
    wanted = ["Lumbar HVLA, side-lying", "Rib raising", "Lumbar HVLA, side-lying"]
    made = make_clips(video, wanted, claude, tmp_path / "out", NAME, captions="now thrust")
    assert [(clip.start, clip.end) for clip in made] == [(21, 33), (None, None)]
    assert re.fullmatch(rf"{NAME}_lumbar_hvla_side_lying_[0-9a-f]{{8}}\.gif", made[0].file)
    assert [path.name for path in (tmp_path / "out").iterdir()] == [made[0].file]
    assert "now thrust" in claude.asked[0][0]
    with pymupdf.open(tmp_path / "out" / made[0].file) as gif:
        picture = gif[0].get_pixmap()
    assert picture.width > picture.height
    assert min(picture.pixel(100, 60)) > 240


def test_two_movements_never_share_one_moment(video, tmp_path):
    names = ["Shear", "Rotation", "Rib raising"]
    rough = [moment(name, 5, 15) for name in names]
    exact = [[moment(name, start, start + 6)] for name, start in zip(names, (5, 5, 9), strict=True)]
    made = make_clips(video, names, Watcher(rough, *exact), tmp_path / "out", NAME)
    assert [clip.file is None for clip in made] == [True, True, False]
    assert "two movements" in made[0].reason


def test_each_frame_shows_its_own_second(video, tmp_path):
    frames = clips._frames(video, 12, 28, 1, tmp_path / "frames")
    shades = {frame.second: pymupdf.Pixmap(str(frame.picture)).pixel(9, 9)[0] for frame in frames}
    assert sorted(shades) == list(range(12, 28))
    assert shades[19] < 40 and shades[20] > 215

    coarse = clips._frames(video, 0, 40, 5, tmp_path / "coarse")
    shades = {frame.second: pymupdf.Pixmap(str(frame.picture)).pixel(9, 9)[0] for frame in coarse}
    assert sorted(shades) == list(range(0, 40, 5))
    assert shades[15] < 40 and shades[25] > 215


def test_a_moment_that_is_too_short_or_past_the_end_makes_no_clip(video, tmp_path):
    for start, end in ((10, 11), (39, 60), (90, 99)):
        claude = Watcher([moment("a", 5, 10)], [moment("a", start, end)])
        assert make_clips(video, ["a"], claude, tmp_path, NAME)[0].file is None
    assert list(tmp_path.glob("*.gif")) == []


def test_a_file_that_is_not_a_video_gets_a_plain_error(tmp_path, video):
    path = tmp_path / "notes.mp4"
    path.write_text("words")
    with pytest.raises(ClipError, match="could not"):
        make_clips(path, ["a"], Watcher(), tmp_path / "out", NAME)
    assert make_clips(path, [], Watcher(), tmp_path / "out", NAME) == []
